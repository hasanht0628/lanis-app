"""Workflow definitions in `workflow_definitions`, authored in workflow_definitions/*.yaml.

`sync_workflow_definitions` validates every file (against the firm rules in force) and makes the
table match: a changed definition becomes a NEW version (approved, in force from now) and the
previous one is retired with an end date; a definition removed from the files is retired.
Nothing is edited in place, and a case keeps the exact version it started on (its plan stores it).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import PROJECT_ROOT
from app.core.errors import ConfigurationError, NotFoundError
from app.db.models import CaseHold, Client, WorkflowDefinition
from app.lifecycle.definition import WorkflowSpec, validate_definition
from app.rules.repository import load_rule_set

DEFINITIONS_DIR = PROJECT_ROOT / "workflow_definitions"
DEFAULT_WORKFLOW_KEY = "collections_lifecycle"
# clients.config key naming the workflow a client's cases run (default: DEFAULT_WORKFLOW_KEY).
CLIENT_WORKFLOW_SETTING = "lifecycle_workflow"


class InvalidDefinitionError(ValueError):
    def __init__(self, source: str, problems: list[str]) -> None:
        super().__init__(f"{source}: invalid workflow definition:\n  - " + "\n  - ".join(problems))
        self.problems = problems


def read_definition_files(directory: Path = DEFINITIONS_DIR) -> list[tuple[str, WorkflowSpec]]:
    """(file name, parsed spec) for every *.yaml file. Structure errors raise immediately."""
    found: list[tuple[str, WorkflowSpec]] = []
    for path in sorted(directory.glob("*.yaml")):
        data = yaml.safe_load(path.read_text())
        try:
            spec = WorkflowSpec.model_validate(data)
        except ValueError as exc:
            raise InvalidDefinitionError(path.name, [str(exc)]) from None
        found.append((path.name, spec))
    keys = [spec.workflow_key for _, spec in found]
    if len(keys) != len(set(keys)):
        raise ConfigurationError(f"{directory}: the same workflow_key is in more than one file")
    return found


def definition_sha256(spec: WorkflowSpec) -> str:
    canonical = json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass
class WorkflowSyncReport:
    created: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    retired: list[str] = field(default_factory=list)


async def sync_workflow_definitions(
    session: AsyncSession, files: list[tuple[str, WorkflowSpec]]
) -> WorkflowSyncReport:
    """Validate, then create new versions for changed definitions. Caller commits."""
    # Validating configuration, not deciding a case: unconfirmed rules may be read here.
    rules = await load_rule_set(session, enforce_confirmation=False)
    rule_keys = set(rules.rules)
    required_holds = {rule.hold for rule in rules.rules.values() if rule.hold}
    for source, spec in files:
        problems = validate_definition(
            spec, rule_keys=rule_keys, required_holds=required_holds, rules=rules.rules
        )
        if problems:
            raise InvalidDefinitionError(source, problems)

    report = WorkflowSyncReport()
    current = {
        row.workflow_key: row
        for row in (
            await session.scalars(
                select(WorkflowDefinition).where(
                    WorkflowDefinition.status == "approved",
                    WorkflowDefinition.effective_until.is_(None),
                )
            )
        ).all()
    }
    wanted = {spec.workflow_key: spec for _, spec in files}
    for key, spec in wanted.items():
        digest = definition_sha256(spec)
        existing = current.get(key)
        if existing is not None and existing.definition_sha256 == digest:
            report.unchanged.append(f"{key}@v{existing.version}")
            continue
        client_id = None
        if spec.client_code:
            client_id = await session.scalar(
                select(Client.id).where(Client.external_client_code == spec.client_code)
            )
            if client_id is None:
                raise InvalidDefinitionError(key, [f"unknown client_code {spec.client_code!r}"])
        latest = await session.scalar(
            select(func.max(WorkflowDefinition.version)).where(
                WorkflowDefinition.workflow_key == key
            )
        )
        if existing is not None:
            await _retire(session, existing)
            report.retired.append(f"{key}@v{existing.version}")
        version = (latest or 0) + 1
        session.add(
            WorkflowDefinition(
                workflow_key=key,
                version=version,
                title=spec.title,
                description=spec.description,
                definition=spec.model_dump(mode="json"),
                definition_sha256=digest,
                client_id=client_id,
                status="approved",
                effective_from=func.now(),
            )
        )
        report.created.append(f"{key}@v{version}")
    for key, existing in current.items():
        if key not in wanted:
            await _retire(session, existing)
            report.retired.append(f"{key}@v{existing.version}")
    for _, spec in files:
        await align_open_hold_restrictions(session, spec)
    await session.flush()
    return report


async def align_open_hold_restrictions(session: AsyncSession, spec: WorkflowSpec) -> None:
    """Active holds keep the restriction list copied when they opened. Append any capability
    the current definition now restricts, so a hold opened before that change still blocks it.
    """
    for hold_type, hold in spec.holds.items():
        rows = (
            await session.scalars(
                select(CaseHold).where(CaseHold.hold_type == hold_type, CaseHold.status == "active")
            )
        ).all()
        for row in rows:
            current = list(row.restricted_capabilities or [])
            missing = [cap for cap in hold.restricts if cap not in current]
            if missing:
                row.restricted_capabilities = [*current, *missing]


async def _retire(session: AsyncSession, row: WorkflowDefinition) -> None:
    await session.execute(
        update(WorkflowDefinition)
        .where(WorkflowDefinition.id == row.id)
        .values(status="retired", effective_until=func.now())
    )


async def definition_in_force(
    session: AsyncSession, workflow_key: str, client_id: UUID
) -> WorkflowDefinition:
    """The approved version of `workflow_key` in force now, usable by this client."""
    row = await session.scalar(
        select(WorkflowDefinition)
        .where(
            WorkflowDefinition.workflow_key == workflow_key,
            WorkflowDefinition.status == "approved",
            or_(
                WorkflowDefinition.effective_from.is_(None),
                WorkflowDefinition.effective_from <= func.now(),
            ),
            or_(
                WorkflowDefinition.effective_until.is_(None),
                WorkflowDefinition.effective_until > func.now(),
            ),
        )
        .order_by(WorkflowDefinition.version.desc())
        .limit(1)
    )
    if row is None:
        raise ConfigurationError(
            f"No workflow definition {workflow_key!r} in force - run `make load-workflows`"
        )
    if row.client_id is not None and row.client_id != client_id:
        raise ConfigurationError(f"Workflow {workflow_key!r} belongs to another client")
    return row


def workflow_key_for(client: Client, requested: str | None) -> str:
    if requested:
        return requested
    configured: Any = (client.config or {}).get(CLIENT_WORKFLOW_SETTING)
    return str(configured) if configured else DEFAULT_WORKFLOW_KEY


async def definition_by_id(session: AsyncSession, definition_id: UUID) -> WorkflowDefinition:
    row = await session.get(WorkflowDefinition, definition_id)
    if row is None:
        raise NotFoundError(f"Workflow definition {definition_id} not found")
    return row

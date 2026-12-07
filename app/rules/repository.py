"""Reading and writing rules in `policy_rules`.

* `load_rule_set` returns the rules in force (approved, within their effective dates).
* `sync_rules` makes the table match rules/*.yaml: a changed rule gets a NEW version and the
  previous version is retired with an end date; unchanged rules are left alone. History is
  never edited in place.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConfigurationError
from app.db.models import PolicyRule

ENFORCEMENT_FOR_OUTCOME = {
    "REJECT": "deny",
    "ROUTE": "require_approval",
    "HOLD": "require_evidence",
    "FLAG": "require_approval",
}


@dataclass(frozen=True)
class Rule:
    rule_key: str
    version: int
    description: str
    parameters: dict[str, Any]
    jurisdiction: str | None = None
    client_id: UUID | None = None
    enforcement_type: str = ""
    capability: str = ""

    @property
    def ref(self) -> str:
        """Stable reference stored with every decision, e.g. `intake.sol.NY@v1`."""
        return f"{self.rule_key}@v{self.version}"

    @property
    def outcome(self) -> str:
        return str(self.parameters["outcome"])

    @property
    def reason(self) -> str:
        return str(self.parameters["reason"])

    @property
    def hold(self) -> str | None:
        """The lifecycle hold type an intake rule opens (its effects live in the workflow)."""
        value = self.parameters.get("hold")
        return str(value) if value else None


@dataclass(frozen=True)
class RuleSet:
    rules: dict[str, Rule] = field(default_factory=dict)

    def get(self, rule_key: str) -> Rule | None:
        return self.rules.get(rule_key)

    def sol_rule(self, state: str | None) -> Rule | None:
        return self.rules.get(f"intake.sol.{state}") if state else None


class UnconfirmedRuleError(ConfigurationError):
    """A rule (or calendar) not confirmed by an attorney was used outside local/test."""


def unconfirmed_reason(parameters: Mapping[str, Any]) -> str | None:
    """Why a rule may not be used in production yet, or None (decision D52)."""
    if parameters.get("needs_attorney_confirmation") is True:
        return "needs_attorney_confirmation"
    if parameters.get("placeholder") is True:
        return "placeholder"
    return None


class RefusedParameters(Mapping[str, Any]):
    """The parameters of an unconfirmed rule outside local/test: any use is refused, loudly, the
    way fake vendors are refused there - a guessed legal value can never decide a real case."""

    def __init__(self, ref: str, reason: str) -> None:
        self._ref, self._reason = ref, reason

    def _refuse(self) -> UnconfirmedRuleError:
        return UnconfirmedRuleError(
            f"{self._ref} is marked {self._reason}: refused outside local/test until an "
            "attorney confirms it (make rules-status)"
        )

    def __getitem__(self, key: str) -> Any:
        raise self._refuse()

    def __iter__(self) -> Iterator[str]:
        raise self._refuse()

    def __len__(self) -> int:
        raise self._refuse()


def confirmation_enforced() -> bool:
    """The production gate is on everywhere except local/test environments."""
    from app.core.config import get_settings

    return not get_settings().is_local


async def load_rule_set(
    session: AsyncSession,
    *,
    at: datetime | None = None,
    enforce_confirmation: bool | None = None,
) -> RuleSet:
    """Approved rules in force at `at` (default: now). Latest version wins per rule_key.

    Outside local/test (or with `enforce_confirmation=True`) a rule or calendar marked
    `needs_attorney_confirmation` / `placeholder` is returned with RefusedParameters: reading
    any of its values raises UnconfirmedRuleError. Only loaders that validate configuration
    (not decide cases) pass `enforce_confirmation=False`."""
    enforce = confirmation_enforced() if enforce_confirmation is None else enforce_confirmation
    now = at or func.now()
    rows = (
        await session.scalars(
            select(PolicyRule)
            .where(
                PolicyRule.status == "approved",
                or_(PolicyRule.effective_from.is_(None), PolicyRule.effective_from <= now),
                or_(PolicyRule.effective_until.is_(None), PolicyRule.effective_until > now),
            )
            .order_by(PolicyRule.rule_key, PolicyRule.version)
        )
    ).all()
    rules = {
        row.rule_key: Rule(
            rule_key=row.rule_key,
            version=row.version,
            description=row.description,
            parameters=(
                RefusedParameters(f"{row.rule_key}@v{row.version}", reason)
                if enforce and (reason := unconfirmed_reason(row.parameters))
                else row.parameters
            ),
            jurisdiction=row.jurisdiction,
            client_id=row.client_id,
            enforcement_type=row.enforcement_type,
            capability=row.capability,
        )
        for row in rows
    }
    return RuleSet(rules)


def read_rule_file(path: Path) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text())
    rules = data.get("rules", []) if isinstance(data, dict) else []
    keys = [r["rule_key"] for r in rules]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{path}: duplicate rule_key")
    for r in rules:
        enforcement_type_of(r)  # validates
    return rules


def read_rule_files(directory: Path) -> list[dict[str, Any]]:
    """Every rules file in a directory (rules/*.yaml), synced together: a rule missing from
    every file is retired, so callers must always pass all of them."""
    specs = [spec for path in sorted(directory.glob("*.yaml")) for spec in read_rule_file(path)]
    keys = [spec["rule_key"] for spec in specs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"{directory}: the same rule_key appears in more than one rules file")
    return specs


ENFORCEMENT_TYPES = {"deny", "require_approval", "require_evidence", "deadline_check"}


def enforcement_type_of(spec: dict[str, Any]) -> str:
    """Explicit `enforcement_type`, or derived from an intake rule's `parameters.outcome`."""
    if "enforcement_type" in spec:
        if spec["enforcement_type"] not in ENFORCEMENT_TYPES:
            raise ValueError(f"{spec['rule_key']}: invalid enforcement_type")
        return str(spec["enforcement_type"])
    outcome = spec.get("parameters", {}).get("outcome")
    if outcome not in ENFORCEMENT_FOR_OUTCOME:
        raise ValueError(f"{spec['rule_key']}: needs enforcement_type or a valid outcome")
    return ENFORCEMENT_FOR_OUTCOME[outcome]


@dataclass
class SyncReport:
    created: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    retired: list[str] = field(default_factory=list)


class RuleSyncError(ValueError):
    """A sync that would leave the rules in force inconsistent; nothing is changed."""


async def sync_rules(
    session: AsyncSession,
    specs: list[dict[str, Any]],
    *,
    source: str,
    retire_missing: bool,
) -> SyncReport:
    """Make approved rules match `specs` (new versions for changes). Caller commits.

    `retire_missing=True` only when `specs` is the COMPLETE set (every rules file): rules missing
    from it are retired. With False, rules not in `specs` are left as they are, so syncing a
    subset can never switch anything off. Either way the sync is refused (RuleSyncError, nothing
    changed) if a rule in force afterwards names a holiday calendar that would not be in force
    (e.g. rules/calendars.yaml deleted or left out)."""
    report = SyncReport()
    current = {
        r.rule_key: r
        for r in (
            await session.scalars(
                select(PolicyRule).where(
                    PolicyRule.status == "approved", PolicyRule.effective_until.is_(None)
                )
            )
        ).all()
    }
    wanted = {spec["rule_key"]: spec for spec in specs}
    after = {key: spec["parameters"] for key, spec in wanted.items()}
    if not retire_missing:
        after |= {key: rule.parameters for key, rule in current.items() if key not in wanted}
    missing = sorted(
        f"{key} -> {params['calendar']}"
        for key, params in after.items()
        if params.get("calendar") and params["calendar"] not in after
    )
    if missing:
        raise RuleSyncError(
            "Refusing to sync: these rules would name a calendar that is not in force: "
            + ", ".join(missing)
        )

    for key, spec in wanted.items():
        desired = {
            "description": spec["description"],
            "capability": spec["capability"],
            "parameters": spec["parameters"],
            "jurisdiction": spec.get("jurisdiction"),
            "enforcement_type": enforcement_type_of(spec),
        }
        existing = current.get(key)
        if existing is not None and all(getattr(existing, k) == v for k, v in desired.items()):
            report.unchanged.append(f"{key}@v{existing.version}")
            continue
        latest = await session.scalar(
            select(func.max(PolicyRule.version)).where(PolicyRule.rule_key == key)
        )
        if existing is not None:
            await _retire(session, existing)
            report.retired.append(f"{key}@v{existing.version}")
        version = (latest or 0) + 1
        session.add(
            PolicyRule(
                rule_key=key,
                version=version,
                status="approved",
                effective_from=func.now(),
                scope_priority=int(spec.get("scope_priority", 0)),
                conflict_resolution=spec.get("conflict_resolution", "escalate"),
                **desired,
            )
        )
        report.created.append(f"{key}@v{version} ({source})")

    for key, existing in current.items():
        if retire_missing and key not in wanted:
            await _retire(session, existing)
            report.retired.append(f"{key}@v{existing.version}")
    await session.flush()
    return report


async def _retire(session: AsyncSession, rule: PolicyRule) -> None:
    await session.execute(
        update(PolicyRule)
        .where(PolicyRule.id == rule.id)
        .values(status="retired", effective_until=func.now())
    )

"""Agent definitions (prompts + settings) are authored in agents/definitions.yaml and versioned.

`sync_agent_definitions` makes `agent_definitions` match the file: a changed agent gets a NEW
version that becomes the only active one; earlier versions stay (inactive), so every past run
still references the exact prompt it used. An agent removed from the file is deactivated (its rows
stay). Nothing is edited in place.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import PROJECT_ROOT
from app.db.models import AgentDefinition

DEFINITIONS_FILE = PROJECT_ROOT / "agents" / "definitions.yaml"
_FIELDS = ("role_description", "system_prompt", "model_config", "allowed_capabilities")


def read_agent_file(path: Path = DEFINITIONS_FILE) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text())
    agents = data.get("agents", []) if isinstance(data, dict) else []
    names = [a["stable_name"] for a in agents]
    if len(names) != len(set(names)):
        raise ValueError(f"{path}: duplicate stable_name")
    for agent in agents:
        missing = [f for f in ("stable_name", "system_prompt") if not agent.get(f)]
        if missing:
            raise ValueError(f"{path}: {agent.get('stable_name')} is missing {missing}")
    return agents


@dataclass
class AgentSyncReport:
    created: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    deactivated: list[str] = field(default_factory=list)


async def sync_agent_definitions(
    session: AsyncSession, specs: list[dict[str, Any]]
) -> AgentSyncReport:
    """Create a new active version for every changed agent. Caller commits."""
    report = AgentSyncReport()
    for spec in specs:
        name = spec["stable_name"]
        desired = {
            "role_description": spec.get("role_description"),
            "system_prompt": spec["system_prompt"].strip(),
            "model_config": spec.get("model_config", {}),
            "allowed_capabilities": spec.get("allowed_capabilities", []),
        }
        latest = await session.scalar(
            select(AgentDefinition)
            .where(AgentDefinition.stable_name == name)
            .order_by(AgentDefinition.version.desc())
            .limit(1)
        )
        if latest is not None and all(getattr(latest, f) == desired[f] for f in _FIELDS):
            if not latest.active:
                await _activate_only(session, name, latest.version)
            report.unchanged.append(f"{name}@v{latest.version}")
            continue
        version = (
            await session.scalar(
                select(func.max(AgentDefinition.version)).where(AgentDefinition.stable_name == name)
            )
            or 0
        ) + 1
        await session.execute(
            update(AgentDefinition).where(AgentDefinition.stable_name == name).values(active=False)
        )
        session.add(AgentDefinition(stable_name=name, version=version, active=True, **desired))
        report.created.append(f"{name}@v{version}")
    wanted = {spec["stable_name"] for spec in specs}
    removed = (
        await session.scalars(
            select(AgentDefinition).where(
                AgentDefinition.active.is_(True), AgentDefinition.stable_name.not_in(wanted)
            )
        )
    ).all()
    for row in removed:
        await session.execute(
            update(AgentDefinition).where(AgentDefinition.id == row.id).values(active=False)
        )
        report.deactivated.append(f"{row.stable_name}@v{row.version}")
    await session.flush()
    return report


async def _activate_only(session: AsyncSession, name: str, version: int) -> None:
    await session.execute(
        update(AgentDefinition)
        .where(AgentDefinition.stable_name == name)
        .values(active=AgentDefinition.version == version)
    )

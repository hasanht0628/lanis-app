"""The Pre-demand Checklist Agent (PydanticAI) - stage 03 of the collections lifecycle.

Reads the assigned case through the read-only case tools (app/agents/case_tools, its own toolset
id) and pre-fills the attorney's pre-demand checklist. Deterministic guards: it must answer
every checklist item exactly once, cite only records a tool returned in this run, and cite at least
one record for any item it marks supported or contradicted. One correction allowed, then the run
fails (the workflow then sends the case to the attorney without a pre-fill).
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext

from app.agents.case_tools.citations import retrieved_refs
from app.agents.case_tools.tools import case_read_toolset
from app.agents.durable import durable_capabilities
from app.agents.models import LANIS_MODEL_ID
from app.agents.pre_demand.contracts import ChecklistDeps, ChecklistResult

STABLE_NAME = "pre_demand_checklist"

pre_demand_read_tools = case_read_toolset("pre_demand_read_tools")

pre_demand_checklist_agent: Agent[ChecklistDeps, ChecklistResult] = Agent(
    LANIS_MODEL_ID,
    name=STABLE_NAME,
    output_type=NativeOutput(ChecklistResult),
    deps_type=ChecklistDeps,
    toolsets=[pre_demand_read_tools],
    retries=1,
    capabilities=durable_capabilities(),
)


@pre_demand_checklist_agent.output_validator
def checklist_is_complete_and_cited(
    ctx: RunContext[ChecklistDeps], result: ChecklistResult
) -> ChecklistResult:
    keys = [item.key for item in result.items]
    expected = list(ctx.deps.item_keys)
    if sorted(keys) != sorted(expected):
        raise ModelRetry(
            f"Answer every checklist item exactly once. Expected keys: {expected}; got: {keys}."
        )
    unsupported = [i.key for i in result.items if i.status != "unknown" and not i.sources]
    if unsupported:
        raise ModelRetry(f"Cite at least one record for: {unsupported} (or mark them unknown).")
    unknown = result.cited_refs() - retrieved_refs(ctx.messages)
    if unknown:
        raise ModelRetry(
            "Cite only records returned by your tools, using their exact table and id. "
            f"Not returned: {sorted(str(r) for r in unknown)}"
        )
    return result


def build_checklist_prompt(case_id: UUID, items: list[dict[str, Any]]) -> str:
    checklist = [{"key": item["key"], "question": item["question"]} for item in items]
    return (
        f"Pre-fill the pre-demand checklist for case {case_id}. Use your tools to read it.\n"
        f"CHECKLIST: {json.dumps(checklist)}"
    )


def build_instructions(system_prompt: str, attorney_feedback: str | None) -> str:
    """The versioned prompt, plus the attorney's notes when they asked for changes."""
    if not attorney_feedback:
        return system_prompt
    return (
        f"{system_prompt}\n\nThe attorney asked for changes to your previous checklist. "
        f"Take this feedback into account:\n{attorney_feedback}"
    )

"""The Case Assessment Agent (PydanticAI).

- Reads the assigned case through read-only tools (tools.py) - it is given only the case id.
- Output: Claude's native structured output, validated against CaseAssessment, including ONE
  recommended action from a fixed list. The recommendation is a proposal, never an authorization.
- Instructions come from the versioned `agent_definitions` row at run time.
- Deterministic guard: every citation must be a record that a tool actually returned in this run.
  On a bad citation the model gets ONE chance to correct itself; after that the run fails.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_core import to_jsonable_python

from app.agents.case_assessment.contracts import AssessmentDeps, CaseAssessment
from app.agents.case_assessment.tools import case_read_tools
from app.agents.durable import durable_capabilities
from app.agents.models import LANIS_MODEL_ID

STABLE_NAME = "case_assessment"
OUTPUT_RETRIES = 1

case_assessment_agent: Agent[AssessmentDeps, CaseAssessment] = Agent(
    LANIS_MODEL_ID,
    name=STABLE_NAME,
    output_type=NativeOutput(CaseAssessment),
    deps_type=AssessmentDeps,
    toolsets=[case_read_tools],
    retries=OUTPUT_RETRIES,
    capabilities=durable_capabilities(),
)


def _collect_refs(value: Any, found: set[tuple[str, UUID]]) -> None:
    if isinstance(value, dict):
        if isinstance(value.get("table"), str) and value.get("id"):
            with suppress(ValueError):
                found.add((value["table"], UUID(str(value["id"]))))
        for item in value.values():
            _collect_refs(item, found)
    elif isinstance(value, list):
        for item in value:
            _collect_refs(item, found)


def retrieved_refs(messages: list[ModelMessage]) -> set[tuple[str, UUID]]:
    """Every (table, id) a tool returned in this run - the only things the agent may cite."""
    found: set[tuple[str, UUID]] = set()
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    _collect_refs(to_jsonable_python(part.content), found)
    return found


@case_assessment_agent.output_validator
def citations_must_be_retrieved_records(
    ctx: RunContext[AssessmentDeps], assessment: CaseAssessment
) -> CaseAssessment:
    unknown = assessment.cited_refs() - retrieved_refs(ctx.messages)
    if unknown:
        listed = ", ".join(f"{table}:{record_id}" for table, record_id in sorted(unknown, key=str))
        raise ModelRetry(
            f"These citations are not records your tools returned: {listed}. "
            "Cite only records returned by your tools, using their exact table and id."
        )
    if assessment.recommended_action == "place_on_hold" and not assessment.hold_reason:
        raise ModelRetry("place_on_hold needs a hold_reason.")
    return assessment


def build_user_prompt(case_id: UUID) -> str:
    return f"Assess case {case_id}. Use your tools to read it."


def build_instructions(system_prompt: str, reviewer_feedback: str | None) -> str:
    if not reviewer_feedback:
        return system_prompt
    return (
        f"{system_prompt}\n\nA reviewer asked for changes to your previous recommendation. "
        f"Take this feedback into account:\n{reviewer_feedback}"
    )

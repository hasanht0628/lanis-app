"""The Case Assessment Agent (PydanticAI).

- No tools: the agent cannot read or write anything beyond the CaseContext it is given.
- Output: Claude's native structured output, validated against CaseAssessment.
- Instructions: come from the versioned `agent_definitions` row at run time (not hard-coded).
- Deterministic guard: every citation must match a record in the CaseContext. On a bad
  citation the model gets ONE chance to correct itself; after that the run fails.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext

from app.agents.case_assessment.contracts import CaseAssessment, CaseContext
from app.agents.durable import durable_capabilities
from app.agents.models import LANIS_MODEL_ID

STABLE_NAME = "case_assessment"
OUTPUT_RETRIES = 1


@dataclass(frozen=True)
class AssessmentDeps:
    context: CaseContext


case_assessment_agent: Agent[AssessmentDeps, CaseAssessment] = Agent(
    LANIS_MODEL_ID,
    name=STABLE_NAME,
    output_type=NativeOutput(CaseAssessment),
    deps_type=AssessmentDeps,
    retries=OUTPUT_RETRIES,
    capabilities=durable_capabilities(),
)


@case_assessment_agent.output_validator
def citations_must_match_the_records(
    ctx: RunContext[AssessmentDeps], assessment: CaseAssessment
) -> CaseAssessment:
    unknown = assessment.cited_refs() - ctx.deps.context.citable_refs()
    if unknown:
        listed = ", ".join(f"{table}:{record_id}" for table, record_id in sorted(unknown, key=str))
        raise ModelRetry(
            f"These citations do not match any record in the case data: {listed}. "
            "Cite only records provided, using their exact table and id."
        )
    return assessment


def build_user_prompt(context: CaseContext) -> str:
    return "Assess this case. Case records (JSON):\n" + context.model_dump_json(indent=2)

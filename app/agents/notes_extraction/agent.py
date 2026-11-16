"""Notes Extraction Agent (PydanticAI): free-text placement notes -> cited NotesFacts.

No tools; sees only the notes of one placement (never the consumer record, so no SSN). Every cited
note line must be one it was given, otherwise it gets one correction and then the run fails.
Instructions come from the versioned `agent_definitions` row ("notes_extraction").
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext

from app.agents.durable import durable_capabilities
from app.agents.models import LANIS_MODEL_ID
from app.agents.notes_extraction.contracts import (
    ExtractionOutput,
    FactError,
    to_notes_facts,
)
from app.intake.ygc import NoteLine

STABLE_NAME = "notes_extraction"
PROMPT_MARKER = "Notes (JSON lines):\n"


@dataclass(frozen=True)
class ExtractionDeps:
    note_lines: frozenset[int]


notes_extraction_agent: Agent[ExtractionDeps, ExtractionOutput] = Agent(
    LANIS_MODEL_ID,
    name=STABLE_NAME,
    output_type=NativeOutput(ExtractionOutput),
    deps_type=ExtractionDeps,
    retries=1,
    capabilities=durable_capabilities(),
)


@notes_extraction_agent.output_validator
def facts_must_be_valid_and_cited(
    ctx: RunContext[ExtractionDeps], output: ExtractionOutput
) -> ExtractionOutput:
    try:
        facts = to_notes_facts(output)
    except FactError as exc:
        raise ModelRetry(f"Invalid fact: {exc}. Fix it and return all facts again.") from None
    unknown = sorted(facts.cited_lines() - ctx.deps.note_lines)
    if unknown:
        raise ModelRetry(
            f"Cited note lines {unknown} were not provided. Cite only the line numbers given."
        )
    return output


def build_notes_prompt(notes: list[NoteLine]) -> str:
    rows = [
        json.dumps({"line": n.line, "date": n.date.isoformat() if n.date else None, "text": n.text})
        for n in notes
    ]
    return "Extract the facts from these placement notes. " + PROMPT_MARKER + "\n".join(rows)

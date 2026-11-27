"""Inbound Document Agent (PydanticAI): one incoming document's text -> InboundExtraction.

No tools: it sees only the document's text, page by page (never the case records). Every
citation must be a quote that is really on its page; otherwise it gets one correction, and code
checks again afterwards (app/inbound/extraction.py). Instructions come from the versioned
`agent_definitions` row ("inbound_document"). It decides nothing (D74): code proposes from its
extraction and a person verifies.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from pydantic_ai import Agent, ModelRetry, NativeOutput, RunContext

from app.agents.durable import durable_capabilities
from app.agents.models import LANIS_MODEL_ID
from app.inbound.contracts import InboundExtraction
from app.inbound.extraction import failed_citations

STABLE_NAME = "inbound_document"
PROMPT_MARKER = "Document pages (JSON lines):\n"


@dataclass(frozen=True)
class InboundDeps:
    pages: tuple[str, ...]


inbound_document_agent: Agent[InboundDeps, InboundExtraction] = Agent(
    LANIS_MODEL_ID,
    name=STABLE_NAME,
    output_type=NativeOutput(InboundExtraction),
    deps_type=InboundDeps,
    retries=1,
    capabilities=durable_capabilities(),
)


@inbound_document_agent.output_validator
def quotes_must_be_on_their_pages(
    ctx: RunContext[InboundDeps], output: InboundExtraction
) -> InboundExtraction:
    bad = failed_citations(output, list(ctx.deps.pages))
    if bad:
        raise ModelRetry(
            "These citations are not quoted exactly from the page they name: "
            + ", ".join(bad)
            + ". Copy the quote exactly from that page, or report the value as missing."
        )
    return output


def build_document_prompt(pages: list[str]) -> str:
    rows = [json.dumps({"page": i, "text": text}) for i, text in enumerate(pages, 1)]
    return "Read this document and report what it says. " + PROMPT_MARKER + "\n".join(rows)

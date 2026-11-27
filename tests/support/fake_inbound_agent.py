# ruff: noqa: E501 - oracle data tables
"""Offline stand-in for the inbound document agent (no API calls).

An "oracle": it finds the document in tests/fixtures/inbound/labels.jsonl by its text and returns
the labelled type and fields as an InboundExtraction, with real citations (lines of the page
text) and identifiers read from the text with regular expressions - so the whole pipeline
(citations, matching, proposals, holds, verification) runs deterministically. The live eval
(tests/integration/test_live_inbound_eval.py) checks the real model against the same labels.

`override` lets a test replace the extraction for one file (e.g. a wrong type, a low confidence).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.agents.inbound_document.agent import PROMPT_MARKER
from app.inbound.extraction import normalise
from app.inbound.types import DOCUMENT_TYPES
from app.services.inbound import pdf_pages

FIXTURES = Path(__file__).parents[1] / "fixtures" / "inbound"
SIGNAL_OF_EVENT = {
    "dispute_received": "dispute", "original_creditor_request": "original_creditor",
    "cease_and_desist_received": "cease", "attorney_representation": "attorney",
    "bankruptcy_notice": "bankruptcy", "death_notice": "death", "hardship_reported": "hardship",
    "complaint_received": "complaint", "fraud_reported": "fraud", "answer_filed": "answer",
    "counterclaim_filed": "counterclaim",
}  # fmt: skip
KEYWORDS = {  # words a citation line for this value / signal should contain
    "dispute": ["dispute", "isn't mine", "verif"], "cease": ["cease", "stop", "do not call"],
    "original_creditor": ["original creditor"], "attorney": ["represent", "direct all", "retained"],
    "bankruptcy": ["bankruptcy"], "death": ["passed away", "died", "estate"],
    "hardship": ["lost my job", "hospital", "hours were cut"], "complaint": ["complain"],
    "fraud": ["fraud", "identity"], "answer": ["denies"], "counterclaim": ["counterclaim"],
}  # fmt: skip


def labels() -> dict[str, dict[str, Any]]:
    rows = [json.loads(line) for line in (FIXTURES / "labels.jsonl").read_text().splitlines()]
    return {r["file"]: r for r in rows}


def _pages(messages: list[ModelMessage]) -> list[str]:
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                content = part.content if isinstance(part, UserPromptPart) else None
                if isinstance(content, str) and PROMPT_MARKER in content:
                    body = content.split(PROMPT_MARKER, 1)[1]
                    return [json.loads(row)["text"] for row in body.splitlines() if row.strip()]
    raise AssertionError("document pages not found in prompt")


def _line(page: str, *needles: str) -> str:
    lines = [ln.strip() for ln in page.splitlines() if ln.strip()]
    for needle in needles:
        for ln in lines:
            if needle and normalise(needle) in normalise(ln):
                return ln[:300]
    return lines[0][:300]


def _cite(page: str, *needles: str) -> dict[str, Any]:
    return {"page": 1, "quote": _line(page, *needles)}


def identifiers(page: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def add(kind: str, value: str) -> None:
        found.append({"kind": kind, "value": value, "citation": _cite(page, value)})

    for m in re.finditer(r"Case No\. ([0-9A-Z ]+?\d{6})", page):
        add("court_case_number", m[1].strip())
    for m in re.finditer(r"\b(SYN-\d{5})\b", page):
        add("our_reference", m[1])
    for m in re.finditer(r"account ending(?: in)? (\d{4})", page, re.IGNORECASE):
        add("account_number", m[1])
    for m in re.finditer(r"(?:Account|Loan Number|Contract No\.?):?\s*([A-Z]{2}-\d{5})", page):
        add("account_number", m[1])
    for name in ("Avery Sample", "Jordan Testcase", "Riley Placeholder", "Morgan Fakename",
                 "Casey Example", "Pat Nobody", "Marcus Li", "Maya Reynolds", "Noah Whitaker",
                 "Avery Johnson", "Sofia Patel", "Derek Morgan", "Priya Nair", "Elena Brooks",
                 "Marcus Hill"):  # fmt: skip
        if name.casefold() in page.casefold():
            add("name", name)
    for m in re.finditer(r"(\d+ \w+ (?:Street|Road)[^\n]*?(?:\n|, )[^\n]*?\d{5})", page):
        add("address", " ".join(m[1].split()))
    return found


def extraction_for(label: dict[str, Any], pages: list[str]) -> dict[str, Any]:
    page = pages[0]
    exp = label["expected"]
    doc_type = exp["document_type"]
    signals = [
        {"kind": SIGNAL_OF_EVENT[e], "citation": _cite(page, *KEYWORDS[SIGNAL_OF_EVENT[e]])}
        for e in exp["events"] if e in SIGNAL_OF_EVENT
    ]  # fmt: skip
    fields = []
    for name in DOCUMENT_TYPES[doc_type].fields:
        value = exp["fields"].get(name)
        if value is None:
            fields.append({"name": name, "value": None, "citation": None, "reason": "not stated"})
            continue
        needle = {"served": "served", "unclaimed": "unclaimed", "refused": "refused",
                  "failed": "could not", "denial": "denies", "counterclaim": "counterclaim",
                  "entered": "judgment is entered", "denied": "denied",
                  "certified_mail": "certified", "ordinary_mail": "ordinary"}.get(str(value), "")  # fmt: skip
        quote = _cite(page, needle, *(value if isinstance(value, list) else [str(value)]),
                      *KEYWORDS.get(doc_type.split("_")[0], []), name.split("_")[0])  # fmt: skip
        fields.append({"name": name, "value": value, "citation": quote})
    date_field = None
    if exp.get("occurred_on"):
        date_field = {"name": "document_date", "value": exp["occurred_on"],
                      "citation": _cite(page, "Filed", "Judge", "Clerk", "Bailiff", "filed")}  # fmt: skip
    return {
        "document_type": doc_type,
        "type_citation": None if doc_type == "other_or_unreadable" else _cite(
            page, *KEYWORDS.get(SIGNAL_OF_EVENT.get((exp["events"] or [""])[0], ""), []), "Re:"),
        "confidence": "high",
        "unsure_reason": None,
        "protective_signals": signals,
        "identifiers": identifiers(page),
        "document_date": date_field,
        "fields": fields,
    }  # fmt: skip


def fake_inbound_model(override: dict[str, dict[str, Any]] | None = None) -> FunctionModel:
    """`override`: file -> a full InboundExtraction dict to return instead of the label's."""
    by_text = {
        normalise(pdf_pages((FIXTURES / file).read_bytes())[0]): label
        for file, label in labels().items()
        if not file.startswith("edge/unreadable")
    }

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        pages = _pages(messages)
        label = by_text.get(normalise(pages[0]))
        if label is None:
            out = {"document_type": "other_or_unreadable", "type_citation": None,
                   "confidence": "low", "unsure_reason": "unknown test document",
                   "protective_signals": [], "identifiers": [], "fields": []}  # fmt: skip
        elif override and label["file"] in override:
            out = override[label["file"]]
        else:
            out = extraction_for(label, pages)
        return ModelResponse(parts=[TextPart(json.dumps(out))])

    return FunctionModel(respond, model_name="fake-inbound-agent")

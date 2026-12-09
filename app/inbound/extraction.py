"""Check an agent's extraction against the document's own text (pure, deterministic).

Every value must cite a page and a quote that is really on that page (whitespace and case
ignored). A value whose citation fails becomes missing ("citation not found"); a type whose
citation fails becomes `other_or_unreadable` (a person looks). Values are checked against the
allowed lists (FIELD_VALUES) and dates must be dates. Problems name fields, never values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.inbound.contracts import Citation, InboundExtraction
from app.inbound.types import DATE_FIELDS, DOCUMENT_TYPES, FIELD_VALUES

UNREADABLE = "other_or_unreadable"
MIN_TEXT_CHARS = 20  # a page with less has no text layer (a blank back, or a scan)


def text_pages(pages: list[str]) -> list[tuple[int, str]]:
    """Pages a model can read, numbered as in the document. A short page is left out."""
    return [(i, text) for i, text in enumerate(pages, 1) if len(text) >= MIN_TEXT_CHARS]


# Typographic quotes and dashes compare equal to their plain forms.
_PLAIN = str.maketrans(
    {0x2019: "'", 0x2018: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-"}
)


def normalise(text: str) -> str:
    return " ".join(text.translate(_PLAIN).split()).casefold()


def cited(citation: Citation | None, pages: list[str]) -> bool:
    if citation is None or not 1 <= citation.page <= len(pages):
        return False
    return normalise(citation.quote) in normalise(pages[citation.page - 1])


@dataclass
class CheckedExtraction:
    document_type: str
    confidence: str
    unsure_reason: str | None
    signals: list[dict[str, Any]] = field(default_factory=list)  # {kind, citation}
    identifiers: list[dict[str, Any]] = field(default_factory=list)  # {kind, value, citation}
    document_date: date | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    citations: dict[str, dict[str, Any]] = field(default_factory=dict)  # field -> citation
    missing: dict[str, str] = field(default_factory=dict)  # field -> reason
    problems: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "document_type": self.document_type,
            "confidence": self.confidence,
            "unsure_reason": self.unsure_reason,
            "signals": self.signals,
            "identifiers": self.identifiers,
            "document_date": self.document_date.isoformat() if self.document_date else None,
            "fields": self.fields,
            "citations": self.citations,
            "missing": self.missing,
            "problems": self.problems,
        }


def failed_citations(output: InboundExtraction, pages: list[str]) -> list[str]:
    """Where the agent quoted something that is not on the page (for one retry)."""
    bad = []
    if output.type_citation is not None and not cited(output.type_citation, pages):
        bad.append("type_citation")
    for i, ident in enumerate(output.identifiers):
        if not cited(ident.citation, pages):
            bad.append(f"identifiers[{i}] ({ident.kind})")
    for value in [*output.fields, *([output.document_date] if output.document_date else [])]:
        if value.value not in (None, "", []) and not cited(value.citation, pages):
            bad.append(f"field {value.name}")
    for i, signal in enumerate(output.protective_signals):
        if not cited(signal.citation, pages):
            bad.append(f"protective_signals[{i}] ({signal.kind})")
    return bad


def check_extraction(output: InboundExtraction, pages: list[str]) -> CheckedExtraction:
    checked = CheckedExtraction(
        document_type=output.document_type,
        confidence=output.confidence,
        unsure_reason=output.unsure_reason,
    )
    spec = DOCUMENT_TYPES[output.document_type]
    if output.document_type != UNREADABLE and not cited(output.type_citation, pages):
        checked.problems.append("the type's citation is not on its page: a person decides")
        checked.document_type, checked.confidence = UNREADABLE, "low"
        checked.unsure_reason = checked.unsure_reason or "type citation not found"
    if checked.confidence != "high" and not checked.unsure_reason:
        checked.unsure_reason = "the agent gave no reason"
    for signal in output.protective_signals:  # signals are kept even if the type was dropped
        if cited(signal.citation, pages):
            checked.signals.append({"kind": signal.kind, "citation": signal.citation.model_dump()})
        else:
            checked.problems.append(f"protective signal {signal.kind}: citation not found")
    for ident in output.identifiers:
        if cited(ident.citation, pages):
            checked.identifiers.append(ident.model_dump())
        else:
            checked.problems.append(f"identifier {ident.kind}: citation not found")
    if output.document_date is not None and output.document_date.value:
        when = _date(output.document_date.value)
        if when is None or not cited(output.document_date.citation, pages):
            checked.missing["document_date"] = (
                "not a date" if when is None else "citation not found"
            )
        else:
            checked.document_date = when
            checked.citations["document_date"] = output.document_date.citation.model_dump()  # type: ignore[union-attr]
    wanted = set(spec.fields)
    for value in output.fields:
        if value.name not in wanted:
            checked.problems.append(f"field {value.name} is not one of the type's fields")
            continue
        if value.value in (None, "", []):
            checked.missing[value.name] = value.reason or "not stated"
            continue
        if not cited(value.citation, pages):
            checked.missing[value.name] = "citation not found"
            continue
        problem, clean = _clean(value.name, value.value)
        if problem:
            checked.missing[value.name] = problem
            continue
        checked.fields[value.name] = clean
        checked.citations[value.name] = value.citation.model_dump()  # type: ignore[union-attr]
    for name in wanted - set(checked.fields) - set(checked.missing):
        checked.missing[name] = "not returned"
    return checked


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        return None


AMOUNT = re.compile(r"^\$?\d{1,3}(,?\d{3})*(\.\d{1,2})?$")


def _clean(name: str, value: Any) -> tuple[str | None, Any]:
    allowed = FIELD_VALUES.get(name)
    if name == "disputes":
        values = value if isinstance(value, list) else [value]
        if not values or any(v not in (allowed or ()) for v in values):
            return f"must be a list of {list(allowed or ())}", None
        return None, list(values)
    if isinstance(value, list):
        return "a single value is expected", None
    if allowed is not None:
        return (None, value) if value in allowed else (f"must be one of {list(allowed)}", None)
    if name in DATE_FIELDS:
        when = _date(value)
        return (None, when.isoformat()) if when else ("not a date (YYYY-MM-DD)", None)
    if name in ("amount", "court_costs"):
        raw = str(value).strip()
        return (None, raw.replace("$", "").replace(",", "")) if AMOUNT.match(raw) else (
            "not an amount", None,
        )  # fmt: skip
    return None, " ".join(str(value).split())

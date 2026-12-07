"""Everything a workflow definition can reference, and the outcomes each one can return.

A definition is DATA; this catalog is the fixed set of building blocks the engine knows how to
run. Static validation (definition.py) uses it to prove that a definition only references things
that exist and maps EVERY possible outcome of every step - so a running case never reaches an
outcome its workflow does not handle.

Pure data, no I/O: imported by workflow code (sandbox) and by validation.
"""

from __future__ import annotations

from dataclasses import dataclass

# Outcome every step can produce when the system (not the business) fails: the agent could not
# answer, a vendor call failed after retries... Unmapped -> the case is escalated to a person.
SYSTEM_FAILURE = "failed"


@dataclass(frozen=True)
class Block:
    description: str
    outcomes: tuple[str, ...]


# Deterministic checks (app/lifecycle/checks.py).
CHECKS: dict[str, Block] = {
    "intake_outcome": Block(
        "How intake left the case: accepted (active), needs review (flagged), on hold, or closed.",
        ("accepted", "needs_review", "on_hold", "closed"),
    ),
    "scrub_freshness": Block(
        "Is the latest result of a scrub (params.check_type) younger than the rule's max age?",
        ("fresh", "stale", "missing"),
    ),
    "pre_print": Block(
        "Notice pre-print checks: name + full address, balance > 0, creditor, scrubs complete.",
        ("pass", "fail"),
    ),
}

# Integrations: (provider, operation). Local/test environments use fake adapters
# (app/integrations/fakes.py); production needs a real adapter with the same outcomes.
INTEGRATIONS: dict[tuple[str, str], Block] = {
    ("lexisnexis", "consumer_scrub"): Block(
        "Bankruptcy / deceased / litigious-consumer scrub.",
        ("clear", "bankruptcy", "deceased", "litigious"),
    ),
    ("dmdc", "scra_check"): Block(
        "DoD DMDC active-duty (SCRA) check.",
        ("clear", "active_duty"),
    ),
    ("print_vendor", "mail_letter"): Block(
        "Print and mail a generated letter (first-class mail). A letter is mailed on its letter "
        "date only; later -> `letter_date_passed` (nothing mailed, regenerate it).",
        ("mailed", "letter_date_passed"),
    ),
    # Stub until a real e-filing vendor exists (the fake files instantly).
    ("court_efile", "file_document"): Block(
        "File a generated court document (e-filing).",
        ("filed",),
    ),
}

# Integration operations that send a generated document out of the firm. They name the document
# step in `params.document_step`; the definition must approve it first (document_approval), and
# the code re-checks the approval before the vendor call (decision D28).
DOCUMENT_RELEASE_OPERATIONS: frozenset[str] = frozenset({"mail_letter", "file_document"})

# A document_approval step: the document's approval class decides who approves (firm rules).
DOCUMENT_APPROVAL_OUTCOMES: tuple[str, ...] = (
    "approved",
    "not_required",
    "changes_requested",
    "rejected",
)

# Agent steps (app/workflows/case_lifecycle.py runs them durably). The outcome is computed by
# code from the agent's output, never chosen freely by the model.
AGENTS: dict[str, Block] = {
    "pre_demand_checklist": Block(
        "Pre-fills the attorney pre-demand checklist from the case records, with citations.",
        ("all_supported", "issues_found"),
    ),
}

APPROVAL_OUTCOMES: tuple[str, ...] = ("approved", "rejected", "changes_requested")

# Deterministic internal actions (app/services/lifecycle.py).
ACTIONS: dict[str, Block] = {
    "release_hold": Block("Release the case's active hold(s) of params.hold_type.", ("released",)),
}

# Document templates a lifecycle may generate: keys of the firm's template package
# (document_templates/, versions in the `document_templates` table; the newest approved version
# is used). The case data is built from the database by app/documents/case_data.py.
TEMPLATES: dict[str, str] = {
    "L01": "Validation notice (Reg F Model Form B-1)",
}

STEP_KINDS: tuple[str, ...] = (
    "check",
    "integration",
    "agent",
    "approval",
    "document",
    "document_approval",
    "action",
    "wait",
    "await",
)

# Outcome of a wait / await whose deadline ran out. An await's other outcomes are its own events.
ELAPSED = "elapsed"

CASE_END_STATUSES: tuple[str, ...] = ("active", "paused", "closed")


def outcomes_for(kind: str, ref: str | tuple[str, str] | None) -> tuple[str, ...] | None:
    """Outcomes a step can return, or None if it references something unknown."""
    if kind == "check":
        block = CHECKS.get(str(ref))
    elif kind == "integration":
        block = INTEGRATIONS.get(ref) if isinstance(ref, tuple) else None
    elif kind == "agent":
        block = AGENTS.get(str(ref))
    elif kind == "action":
        block = ACTIONS.get(str(ref))
    elif kind == "approval":
        return APPROVAL_OUTCOMES
    elif kind == "document":
        return ("generated",) if ref in TEMPLATES else None
    elif kind == "document_approval":
        return DOCUMENT_APPROVAL_OUTCOMES if ref else None
    elif kind == "wait":
        return (ELAPSED,)
    elif kind == "await":
        return None  # its outcomes are the step's own events + elapsed (definition.py)
    else:
        return None
    return block.outcomes if block else None

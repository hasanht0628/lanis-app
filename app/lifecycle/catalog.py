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
    "dispute_response": Block(
        "Which letter answers the open dispute (rule disputes.response): L03 needs no attorney "
        "choice (staff); L02 / L04 / a possible L18 need the attorney (enclosures, nothing new).",
        ("staff", "attorney"),
    ),
    "open_disputes": Block(
        "Is another verified dispute or original-creditor request still unanswered?",
        ("more", "none"),
    ),
    # Litigation part 1 (docs/litigation.md). Every condition is a firm rule (litigation.*).
    "suit_readiness": Block(
        "C01's conditions, each a firm rule: notice mailed + pre-suit period run + not returned, "
        "no hold on file_lawsuit, within limitations, SCRA fresh by the client's rule, account "
        "documents on file, a court whose venue covers the consumer. not_ready names each failure.",
        ("ready", "not_ready"),
    ),
    "complaint_template": Block(
        "Which complaint the client uses: MID01 for Midland, else C01.",
        ("chosen",),
    ),
    "default_notice": Block(
        "Rule litigation.default.notice_if_appeared: a verified defendant_contact since the suit "
        "began means the defendant may have appeared (notice before a default) - a person decides.",
        ("none", "contact"),
    ),
    "default_judgment_amounts": Block(
        "Do the default-judgment documents (params.document_steps) state the same principal, "
        "interest rate and interest start date?",
        ("match", "mismatch"),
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
    # Delivers a generated document (and its enclosures) by the channel the firm rule
    # `documents.delivery` picks: mail now (print vendor); email designed only (D51, O30).
    ("delivery", "deliver_document"): Block(
        "Deliver a generated document by the channel the firm rules choose (mail now).",
        ("delivered", "letter_date_passed"),
    ),
    # One e-filing envelope with one or more approved documents (params.document_steps); the
    # release check runs on each. The court's answer comes later as dated court events.
    ("court_efile", "file_documents"): Block(
        "E-file approved court documents together (one envelope): accepted for the clerk's "
        "review, or rejected by the clerk.",
        ("filed", "rejected"),
    ),
}

# Integration operations that send a generated document out of the firm. They name the document
# step in `params.document_step`; the definition must approve it first (document_approval), and
# the code re-checks the approval before the vendor call (decision D28).
DOCUMENT_RELEASE_OPERATIONS: frozenset[str] = frozenset(
    {"mail_letter", "deliver_document", "file_documents"}
)
# Release operations that send several documents at once name them in `params.document_steps`.
MULTI_DOCUMENT_OPERATIONS: frozenset[str] = frozenset({"file_documents"})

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
    "classify_dispute_hold": Block(
        "Classify the open dispute (timely? written?) by the dispute rules; a late or oral one "
        "swaps dispute_pending for dispute. Nothing verified to answer -> not_verified / "
        "nothing_open.",
        ("kept", "downgraded", "not_verified", "nothing_open"),
    ),
    "release_dispute_holds": Block(
        "Release the answered dispute's holds after its response was mailed "
        "(rule disputes.release_on_mailing).",
        ("released",),
    ),
    "open_lawsuit": Block(
        "Create the case's lawsuits row (status preparing) from the attorney's suit-readiness "
        "decision: court, claim (rule litigation.claim + the attorney's choices), service method, "
        "assigned attorney.",
        ("opened",),
    ),
    "record_judgment": Block(
        "Record the judgments row from the verified judgment_entered event.",
        ("recorded",),
    ),
}

# Structured choices an approval step may carry (D45), checked when the decision is recorded.
CHOICE_SPECS: dict[str, str] = {
    "dispute_response": "response (one of the allowed letters), enclosures (this case's "
    "account documents), answer (optional text)",
    "suit_readiness": "interest_rate (default 0%), interest_from (YYYY-MM-DD, with a rate), "
    "venue_basis (optional text), statement_source (Midland: statement | plaintiff_records)",
    "contested_case": "path: judgment_on_pleadings | discovery | settle | dismiss | other; "
    "note (optional text)",
}

# Document templates a lifecycle may generate: keys of the firm's template package
# (document_templates/, versions in the `document_templates` table; the newest approved version
# is used). The case data is built from the database by app/documents/case_data.py.
TEMPLATES: dict[str, str] = {
    "L01": "Validation notice (Reg F Model Form B-1)",
    "L02": "Debt verification response",
    "L03": "Original creditor information",
    "L04": "Dispute response - cease communication account",
    "L18": "Repeat dispute - already answered",
    "C01": "Complaint on account",
    "MID01": "Complaint (Midland Funding)",
    "C02": "Instructions for service",
    "C03": "Motion to deem service complete",
    "C04": "Motion for default judgment",
    "C05": "SCRA affidavit",
    "C06": "Default judgment entry",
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

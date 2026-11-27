"""The fixed list of inbound document types, and what each one may propose.

The agent only names a type from this list; which event a type proposes (and with which
fields) is decided here, in code. Which types are protective is a firm rule
(`inbound.protective`), so it cannot drift from what the owner decided (D73).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Group = Literal["consumer", "court", "media", "other"]


@dataclass(frozen=True)
class DocType:
    group: Group
    description: str
    event: str | None = None  # the event it proposes (None: chosen by a field, or none at all)
    fields: tuple[str, ...] = ()  # the fields the agent must try to extract for it
    event_by: tuple[str, dict[str, str]] | None = None  # (field, value -> event)
    media_kind: str | None = None  # account media: the documents.source_type kind


DOCUMENT_TYPES: dict[str, DocType] = {
    # ---- consumer mail
    "dispute_or_validation_request": DocType(
        "consumer", "The consumer disputes the debt or asks us to verify / validate it.",
        "dispute_received", ("disputes", "other"),
    ),
    "original_creditor_request": DocType(
        "consumer", "The consumer asks for the name and address of the original creditor.",
        "original_creditor_request",
    ),
    "cease_letter": DocType(
        "consumer", "The consumer asks us to stop all communication / contact.",
        "cease_and_desist_received",
    ),
    "attorney_representation": DocType(
        "consumer", "An attorney says they represent the consumer for this debt.",
        "attorney_representation", ("attorney_name", "attorney_firm", "attorney_address"),
    ),
    "bankruptcy_notice": DocType(
        "consumer", "A notice that the consumer filed for bankruptcy.",
        "bankruptcy_notice", ("bankruptcy_case_number", "chapter", "filed_on", "court"),
    ),
    "death_notice": DocType(
        "consumer", "A notice that the consumer has died.", "death_notice", ("date_of_death",)
    ),
    "hardship": DocType(
        "consumer", "The consumer describes a hardship (job loss, illness...) affecting payment.",
        "hardship_reported",
    ),
    "complaint": DocType(
        "consumer", "A complaint about our conduct or a threat to sue us (not a court filing).",
        "complaint_received",
    ),
    "fraud_claim": DocType(
        "consumer", "The consumer says the account is fraud or identity theft.", "fraud_reported"
    ),
    "payment_correspondence": DocType(
        "consumer", "A letter about a payment made or offered.", "payment_received",
        ("amount", "paid_on"),
    ),
    "returned_mail": DocType(
        "consumer", "Our letter came back undeliverable (returned by the post office).",
        "mail_returned",
    ),
    # ---- court
    "court_service_return": DocType(
        "court", "The court's return of service of the summons and complaint.",
        fields=("service_result", "method", "served_on", "ordinary_mail_on"),
        event_by=("service_result", {
            "served": "service_perfected", "unclaimed": "certified_mail_unclaimed",
            "refused": "service_refused", "failed": "service_failed",
        }),
    ),
    "court_answer": DocType(
        "court", "The defendant's answer to our complaint.", "answer_filed", ("answer_type",)
    ),
    "court_counterclaim": DocType(
        "court", "A counterclaim filed against our client.", "counterclaim_filed"
    ),
    "court_judgment_entry": DocType(
        "court", "The court's entry granting or denying judgment.",
        fields=("judgment_outcome", "amount", "interest_rate", "court_costs"),
        event_by=("judgment_outcome", {"entered": "judgment_entered", "denied": "judgment_denied"}),
    ),
    "court_filing_notice": DocType(
        "court", "The clerk's notice that our complaint was filed (case number assigned).",
        "complaint_filed", ("judge",),
    ),
    "court_other_notice": DocType("court", "Any other court notice (hearings, orders...)."),
    # ---- account media (the synthetic dataset's types, D81)
    **{
        name: DocType("media", f"Account document: {name.replace('_', ' ')}.", media_kind=kind)
        for name, kind in {
            "enrollment_document": "other",
            "loan_agreement_with_payment_schedule": "agreement",
            "ledger_card": "statement",
            "application_account_report": "statement",
            "consent_to_electronic_communication": "other",
            "consumer_loan_agreement": "agreement",
            "privacy_policy": "other",
            "bill_of_sale_agreement": "bill_of_sale",
            "master_history_report": "statement",
            "retail_installment_contract_security_agr": "agreement",
            "letter_of_assignment": "chain_of_title",
            "consumer_credit_application": "other",
            "retail_purchase_agreement": "agreement",
            "consumer_check": "payment_history",
            "consumer_check_return_stub": "payment_history",
            "auto_account_table_report": "statement",
        }.items()
    },
    # ---- anything else
    "other_or_unreadable": DocType("other", "None of the above, or it cannot be read reliably."),
}  # fmt: skip

DocumentType = Literal[tuple(DOCUMENT_TYPES)]  # type: ignore[valid-type]

# Allowed values of the fields that feed an event's structured details (playbook `details`).
FIELD_VALUES: dict[str, tuple[str, ...]] = {
    "disputes": ("whole_debt", "amount", "identity", "other"),
    "answer_type": ("denial", "admits", "cant_pay", "counterclaim", "other"),
    "service_result": ("served", "unclaimed", "refused", "failed"),
    "method": ("certified_mail", "ordinary_mail", "personal", "residence"),
    "judgment_outcome": ("entered", "denied"),
}
DATE_FIELDS = frozenset({"filed_on", "date_of_death", "paid_on", "ordinary_mail_on", "served_on"})
SIGNAL_KINDS: tuple[str, ...] = (
    "dispute", "original_creditor", "cease", "attorney", "bankruptcy", "death", "hardship",
    "complaint", "fraud", "answer", "counterclaim",
)  # fmt: skip

# Ingest source -> (ingestion_sources.source_type, the channel a consumer letter came in by).
SOURCES: dict[str, tuple[str, str | None]] = {
    "mail": ("scanned_mail", "mail"),
    "email": ("email", "email"),
    "court": ("court_site", None),
    "vendor": ("api", None),
}


@dataclass(frozen=True)
class EventPlan:
    """What a type + fields propose: an event, or filing as media, or nothing (a person)."""

    events: tuple[str, ...] = ()
    media_kind: str | None = None
    problems: tuple[str, ...] = field(default_factory=tuple)


def events_for(document_type: str, fields: dict[str, object]) -> EventPlan:
    """The event(s) a document of this type proposes, from code (never from the agent)."""
    spec = DOCUMENT_TYPES[document_type]
    if spec.media_kind:
        return EventPlan(media_kind=spec.media_kind)
    if spec.event_by is not None:
        name, mapping = spec.event_by
        value = fields.get(name)
        if value not in mapping:
            return EventPlan(problems=(f"{name} is missing - a person decides the event",))
        return EventPlan(events=(mapping[str(value)],))
    if spec.event is None:
        return EventPlan()
    if document_type == "court_answer" and fields.get("answer_type") == "counterclaim":
        return EventPlan(events=("answer_filed", "counterclaim_filed"))  # D77
    return EventPlan(events=(spec.event,))

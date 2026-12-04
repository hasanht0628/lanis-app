"""Disputes and original-creditor requests (piece 8, part 1; docs/disputes.md, D41-D51).

Deterministic, from data and firm rules only (`disputes.*`):

* which dispute a run answers: the earliest VERIFIED `dispute_received` /
  `original_creditor_request` case event that no `dispute_response.mailed` answers yet;
* `classify` (pure): written (channel, `disputes.written_channels`), timely (received on or
  before the validation end date stored on the mailed L01 - unknown counts as timely, D48),
  the hold it needs (`dispute_pending` stays, or a late / oral one is swapped for `dispute`,
  `disputes.late_or_oral`), and the response (`disputes.response`): L03 for an original-creditor
  request, L04 with a cease-and-desist on file, a possible L18 when an earlier dispute was already
  answered with a full verification (the attorney decides "nothing new"), else L02;
* the attorney's structured choices (D45): the letter (one the check allowed), the enclosures
  (this case's account documents, unchanged) and an optional answer to the specific issues.

Holds: a report opens `dispute_pending` at once (D40/D44). Here, a late or oral dispute gets the
narrower `dispute` hold (source = the dispute event) and `dispute_pending` is released when no
other unanswered dispute remains. After the response is mailed both kinds are released
(`disputes.release_on_mailing`); the intake `dispute` hold (no dispute event) is never touched.
Messages name ids, event types and rules only - never what the consumer wrote.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConfigurationError, ConflictError, PermanentBusinessError
from app.db.models import AgentPlan, AgentTask, CaseEvent, CaseHold, Document, WorkflowDefinition
from app.documents.case_data import case_timezone, local_date
from app.rules.repository import RuleSet, load_rule_set
from app.services.lifecycle import _event
from app.workflows.contracts.lifecycle import StepInput, StepResult

DISPUTE_EVENTS = ("dispute_received", "original_creditor_request")
RESPONSE_MAILED = "dispute_response.mailed"
NOTICE_MAILED = "validation_notice.mailed"
PENDING_HOLD = "dispute_pending"
DISPUTE_HOLD = "dispute"
ACCOUNT_MEDIA = "account_media"
CHOICES_SPEC = "dispute_response"
RULES = (
    "disputes.written_channels",
    "disputes.timely",
    "disputes.stop_until_response",
    "disputes.late_or_oral",
    "disputes.response",
    "disputes.release_on_mailing",
)


# ---------------------------------------------------------------- the classification (pure)


@dataclass(frozen=True)
class Dispute:
    event_id: UUID
    event_type: str  # dispute_received | original_creditor_request
    received_on: date  # case time zone
    channel: str | None
    verified: bool


@dataclass(frozen=True)
class Classification:
    written: bool
    timely: bool
    hold: str  # dispute_pending | dispute
    allowed: tuple[str, ...]  # letters that may answer it
    template: str  # the letter code would pick (the attorney may pick another allowed one)
    attorney: bool  # an attorney must choose / confirm (L02 / L04 / possible L18)
    possible_duplicate: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


def classify(
    dispute: Dispute,
    rules: dict[str, dict[str, Any]],
    *,
    validation_end: date | None,
    cease_on_file: bool,
    answered_before: list[str],
) -> Classification:
    """Which hold and which response this dispute needs, by the `disputes.*` rules.

    `rules`: rule key -> parameters (all of RULES). `validation_end`: the date printed on the
    mailed L01 (None: none mailed, or built before it was stored). `answered_before`: the
    templates of this case's earlier, already mailed dispute responses."""
    for key in RULES:
        if key not in rules:
            raise ConfigurationError(f"No firm rule {key} in force")
    channels = rules["disputes.written_channels"]
    if dispute.channel in channels.get("written", []):
        written = True
    elif dispute.channel in channels.get("oral", []):
        written = False
    else:
        raise PermanentBusinessError(
            f"Dispute {dispute.event_id}: channel is not in disputes.written_channels"
        )
    reasons = [f"{dispute.channel}: {'written' if written else 'oral'} (disputes.written_channels)"]
    if validation_end is None:
        timely = written and rules["disputes.timely"].get("when_unknown") == "timely"
        reasons.append(
            "no stored validation end date: treated as timely (disputes.timely, D48)"
            if timely
            else "no stored validation end date: not timely (disputes.timely, D48)"
        )
    else:
        timely = written and dispute.received_on <= validation_end
        reasons.append(
            f"received {dispute.received_on}, validation end {validation_end}: "
            f"{'on time' if dispute.received_on <= validation_end else 'late'} (disputes.timely)"
        )
    hold = PENDING_HOLD if timely else rules["disputes.late_or_oral"]["hold"]
    reasons.append(
        "timely written: all collection stays stopped (disputes.stop_until_response)"
        if timely
        else "late or oral: suit and judgment stopped until answered (disputes.late_or_oral)"
    )
    response = rules["disputes.response"]
    possible_duplicate = False
    if dispute.event_type == "original_creditor_request":
        allowed: tuple[str, ...] = (response["original_creditor_request"],)
    elif cease_on_file:
        allowed = (response["cease_on_file"],)
        reasons.append("cease-and-desist on file: L04 (disputes.response)")
    elif any(t in response["already_answered_with"] for t in answered_before):
        possible_duplicate = True
        allowed = (response["duplicate"], response["default"])
        reasons.append("already answered with a full verification: the attorney decides L18 / L02")
    else:
        allowed = (response["default"],)
    template = response["default"] if possible_duplicate else allowed[0]
    attorney = possible_duplicate or template in response.get("needs_enclosures", [])
    return Classification(
        written=written,
        timely=timely,
        hold=hold,
        allowed=allowed,
        template=template,
        attorney=attorney,
        possible_duplicate=possible_duplicate,
        reasons=tuple(reasons),
    )


# ---------------------------------------------------------------- facts (database)


async def _rules(session: AsyncSession) -> tuple[RuleSet, dict[str, dict[str, Any]]]:
    rule_set = await load_rule_set(session)
    return rule_set, {k: r.parameters for k in RULES if (r := rule_set.get(k)) is not None}


async def dispute_events(session: AsyncSession, case_id: UUID) -> list[CaseEvent]:
    return list(
        await session.scalars(
            select(CaseEvent)
            .where(CaseEvent.case_id == case_id, CaseEvent.event_type.in_(DISPUTE_EVENTS))
            .order_by(CaseEvent.occurred_at, CaseEvent.recorded_at)
        )
    )


async def responses(session: AsyncSession, case_id: UUID) -> list[CaseEvent]:
    return list(
        await session.scalars(
            select(CaseEvent)
            .where(CaseEvent.case_id == case_id, CaseEvent.event_type == RESPONSE_MAILED)
            .order_by(CaseEvent.occurred_at, CaseEvent.recorded_at)
        )
    )


def _answered(mailed: list[CaseEvent]) -> set[str]:
    return {str((e.payload or {}).get("answers_event_id")) for e in mailed}


async def unanswered(
    session: AsyncSession, case_id: UUID
) -> tuple[list[CaseEvent], list[CaseEvent]]:
    """(verified, unverified) dispute events no mailed response answers yet, oldest first."""
    answered = _answered(await responses(session, case_id))
    open_ = [e for e in await dispute_events(session, case_id) if str(e.id) not in answered]
    verified = [e for e in open_ if (e.payload or {}).get("verified")]
    return verified, [e for e in open_ if not (e.payload or {}).get("verified")]


async def to_dispute(session: AsyncSession, event: CaseEvent) -> Dispute:
    zone = await case_timezone(session, event.case_id)
    details = (event.payload or {}).get("details") or {}
    return Dispute(
        event_id=event.id,
        event_type=event.event_type,
        received_on=local_date(event.occurred_at, zone),
        channel=details.get("channel"),
        verified=bool((event.payload or {}).get("verified")),
    )


async def validation_end_date(session: AsyncSession, case_id: UUID) -> date | None:
    """The validation end date stored on the build of the latest MAILED L01 (D48: None if none)."""
    mailed = await session.scalar(
        select(CaseEvent)
        .where(CaseEvent.case_id == case_id, CaseEvent.event_type == NOTICE_MAILED)
        .order_by(CaseEvent.occurred_at.desc())
        .limit(1)
    )
    document_id = (mailed.payload or {}).get("document_id") if mailed else None
    if not document_id:
        return None
    generated = await session.scalar(
        select(CaseEvent).where(
            CaseEvent.case_id == case_id,
            CaseEvent.event_type == "document.generated",
            CaseEvent.payload["document_id"].astext == str(document_id),
        )
    )
    stored = (generated.payload or {}).get("validation_end_date") if generated else None
    return date.fromisoformat(stored) if stored else None


async def _cease_on_file(session: AsyncSession, case_id: UUID) -> bool:
    return (
        await session.scalar(
            select(CaseHold.id).where(
                CaseHold.case_id == case_id,
                CaseHold.hold_type == "cease_and_desist",
                CaseHold.status == "active",
            )
        )
        is not None
    )


async def classify_open(
    session: AsyncSession, case_id: UUID
) -> tuple[CaseEvent | None, Classification | None, list[CaseEvent]]:
    """The dispute this run answers, its classification, and the unverified open ones."""
    verified, unverified = await unanswered(session, case_id)
    if not verified:
        return None, None, unverified
    event = verified[0]
    _, rules = await _rules(session)
    answered_before = [
        str((e.payload or {}).get("template")) for e in await responses(session, case_id)
    ]
    found = classify(
        await to_dispute(session, event),
        rules,
        validation_end=await validation_end_date(session, case_id),
        cease_on_file=await _cease_on_file(session, case_id),
        answered_before=answered_before,
    )
    return event, found, unverified


async def _hold_restricts(session: AsyncSession, plan_id: UUID, hold_type: str) -> list[str]:
    """What a hold type restricts, from the plan's own workflow definition."""
    plan = await session.get(AgentPlan, plan_id)
    definition_id = (plan.plan or {}).get("workflow_definition_id") if plan else None
    row = await session.get(WorkflowDefinition, UUID(definition_id)) if definition_id else None
    hold = ((row.definition or {}).get("holds") or {}).get(hold_type) if row else None
    if not hold:
        raise ConfigurationError(f"Hold type {hold_type!r} is not in the plan's definition")
    return list(hold["restricts"])


# ---------------------------------------------------------------- steps


async def classify_dispute_hold(session: AsyncSession, params: StepInput) -> StepResult:
    """Action: classify the open dispute; a late / oral one swaps dispute_pending for dispute."""
    event, found, unverified = await classify_open(session, params.case_id)
    if event is None or found is None:
        outcome = "not_verified" if unverified else "nothing_open"
        return StepResult(outcome=outcome, detail=f"{len(unverified)} unverified open report(s)")
    refs = {"dispute_event_id": str(event.id), "timely": str(found.timely).lower()}
    outcome = "kept"
    if found.hold == DISPUTE_HOLD:
        exists = await session.scalar(
            select(CaseHold.id).where(
                CaseHold.case_id == params.case_id,
                CaseHold.source_event_id == event.id,
                CaseHold.hold_type == DISPUTE_HOLD,
            )
        )
        if exists is None:
            hold = CaseHold(
                case_id=params.case_id,
                hold_type=DISPUTE_HOLD,
                reason=f"Late or oral {event.event_type} (disputes.late_or_oral)",
                restricted_capabilities=await _hold_restricts(
                    session, params.plan_id, DISPUTE_HOLD
                ),
                source_event_id=event.id,
            )
            session.add(hold)
            await session.flush()
            session.add(
                _event(
                    params.case_id,
                    "hold.opened",
                    {
                        "hold_id": str(hold.id),
                        "hold_type": DISPUTE_HOLD,
                        "source": "rule",
                        "rule": "disputes.late_or_oral",
                        "dispute_event_id": str(event.id),
                    },
                    correlation=params.task_id,
                )
            )
        others, more_unverified = await unanswered(session, params.case_id)
        if len(others) == 1 and not more_unverified:  # nothing else still needs the full stop
            await _release(session, params, [PENDING_HOLD], None, "disputes.late_or_oral")
        outcome = "downgraded"
    session.add(
        _event(
            params.case_id,
            "dispute.classified",
            {
                "dispute_event_id": str(event.id),
                "written": found.written,
                "timely": found.timely,
                "hold": found.hold,
                "allowed": list(found.allowed),
                "template": found.template,
                "possible_duplicate": found.possible_duplicate,
                "reasons": list(found.reasons),
            },
            correlation=params.task_id,
        )
    )
    await session.commit()
    return StepResult(outcome=outcome, detail="; ".join(found.reasons)[:400], refs=refs)


async def choose_response(session: AsyncSession, params: StepInput) -> StepResult:
    """Check: which letter answers the open dispute; staff (L03) or the attorney decides."""
    event, found, _ = await classify_open(session, params.case_id)
    if event is None or found is None:
        raise PermanentBusinessError("No verified dispute is open to answer")
    return StepResult(
        outcome="attorney" if found.attorney else "staff",
        detail=f"{found.template} ({', '.join(found.allowed)} allowed)",
        refs={
            "dispute_event_id": str(event.id),
            "subject_event_id": str(event.id),
            "template": found.template,
            "allowed": ",".join(found.allowed),
            "possible_duplicate": str(found.possible_duplicate).lower(),
        },
    )


async def open_disputes(session: AsyncSession, params: StepInput) -> StepResult:
    verified, _ = await unanswered(session, params.case_id)
    return StepResult(
        outcome="more" if verified else "none", detail=f"{len(verified)} verified open"
    )


async def release_dispute_holds(session: AsyncSession, params: StepInput) -> StepResult:
    """Action: after the response is mailed, release this dispute's holds (rule
    disputes.release_on_mailing) - only when no other dispute (verified or not) is open."""
    _, rules = await _rules(session)
    if "disputes.release_on_mailing" not in rules:
        raise ConfigurationError("No firm rule disputes.release_on_mailing in force")
    mailed = await responses(session, params.case_id)
    answered = [str((e.payload or {}).get("answers_event_id")) for e in mailed]
    if not mailed:
        raise PermanentBusinessError("No dispute response was mailed")
    verified, unverified = await unanswered(session, params.case_id)
    if verified or unverified:
        await session.commit()
        return StepResult(outcome="released", detail="kept: another dispute is still open")
    count = await _release(
        session, params, list(rules["disputes.release_on_mailing"]["holds"]),
        [UUID(a) for a in answered if a and a != "None"], "disputes.release_on_mailing",
    )  # fmt: skip
    await session.commit()
    return StepResult(outcome="released", detail=f"{count} dispute hold(s) released")


async def _release(
    session: AsyncSession,
    params: StepInput,
    hold_types: list[str],
    dispute_ids: list[UUID] | None,
    rule_key: str,
) -> int:
    """Release active holds of these types. `dispute` holds only if a dispute event opened
    them (never the intake hold)."""
    rule = (await load_rule_set(session)).get(rule_key)
    holds = (
        await session.scalars(
            select(CaseHold).where(
                CaseHold.case_id == params.case_id,
                CaseHold.hold_type.in_(hold_types),
                CaseHold.status == "active",
            )
        )
    ).all()
    released = 0
    for hold in holds:
        if hold.hold_type == DISPUTE_HOLD and (
            dispute_ids is None or hold.source_event_id not in dispute_ids
        ):
            continue
        await session.execute(
            update(CaseHold)
            .where(CaseHold.id == hold.id)
            .values(status="resolved", resolved_at=func.now())
        )
        session.add(
            _event(
                params.case_id,
                "hold.released",
                {
                    "hold_id": str(hold.id),
                    "hold_type": hold.hold_type,
                    "rule": rule.ref if rule else rule_key,
                    "by": "system",
                },
                correlation=hold.id,
            )
        )
        released += 1
    return released


# ---------------------------------------------------------------- the attorney's choices (D45)


async def latest_response_choice(session: AsyncSession, task: AgentTask) -> AgentTask | None:
    """The latest completed `choose_dispute_response` in this plan, if there is one."""
    if task.plan_id is None:
        return None
    return await session.scalar(
        select(AgentTask)
        .where(
            AgentTask.plan_id == task.plan_id,
            AgentTask.input_refs["step"].astext == "choose_dispute_response",
            AgentTask.status == "completed",
        )
        .order_by(AgentTask.completed_at.desc())
        .limit(1)
    )


async def check_choices(
    session: AsyncSession,
    settings: Settings | None,
    task: AgentTask,
    choices: dict[str, Any] | None,
) -> dict[str, Any]:
    """Validate the attorney's dispute-response choices; return what is stored."""
    from app.services.document_approvals import stored_sha256

    if not isinstance(choices, dict):
        raise ConflictError("This approval needs choices: response, enclosures, answer")
    # The approval's context task is the choose step only when this approval runs straight
    # after it. A resume or continue-as-new points it elsewhere, so use the latest choose.
    context = await latest_response_choice(session, task)
    refs = (context.result_refs or {}) if context else {}
    allowed = [a for a in str(refs.get("allowed", "")).split(",") if a]
    response = choices.get("response") or refs.get("template")
    if response not in allowed:
        raise ConflictError(f"response must be one of {allowed}")
    _, rules = await _rules(session)
    needs = rules.get("disputes.response", {}).get("needs_enclosures", [])
    enclosures = []
    for raw in choices.get("enclosures") or []:
        try:
            document_id = UUID(str(raw))
        except (TypeError, ValueError):
            raise ConflictError(f"Enclosure {raw} is not a document id") from None
        document = await session.get(Document, document_id)
        if (
            document is None
            or document.case_id != task.case_id
            or document.document_type != ACCOUNT_MEDIA
            or document.status != "final"
        ):
            raise ConflictError(f"Enclosure {raw} is not an account document of this case")
        if settings is not None and await stored_sha256(settings, document) != document.sha256:
            raise ConflictError(f"Enclosure {raw}: stored file does not match its sha256")
        attached = await session.scalar(
            select(CaseEvent).where(
                CaseEvent.case_id == task.case_id,
                CaseEvent.event_type == "document.attached",
                CaseEvent.payload["document_id"].astext == str(document.id),
            )
        )
        enclosures.append(
            {
                "document_id": str(document.id),
                "version": document.version,
                "sha256": document.sha256,
                "title": document.title,
                "kind": (document.source_type or "").removeprefix("upload:"),
                "attached_by": str(attached.actor_id) if attached and attached.actor_id else None,
                "attached_at": attached.occurred_at.isoformat() if attached else None,
            }
        )
    if response in needs and not enclosures:
        raise ConflictError(f"{response} needs at least one enclosure")
    answer = choices.get("answer") or ""
    if not isinstance(answer, str) or len(answer) > 2000:
        raise ConflictError("answer must be text of at most 2000 characters")
    unknown = set(choices) - {"response", "enclosures", "answer"}
    if unknown:
        raise ConflictError(f"Unknown choices {sorted(unknown)}")
    return {"response": response, "enclosures": enclosures, "answer": answer}


def subject_refs(context_refs: dict[str, Any]) -> dict[str, str]:
    """What an attorney decision carries forward from the check it decided on."""
    return {k: str(context_refs[k]) for k in ("subject_event_id",) if context_refs.get(k)}


def received_on(event: CaseEvent, zone: str) -> date:
    return local_date(event.occurred_at, zone)


__all__ = [
    "CHOICES_SPEC",
    "Classification",
    "Dispute",
    "check_choices",
    "choose_response",
    "classify",
    "classify_dispute_hold",
    "latest_response_choice",
    "open_disputes",
    "release_dispute_holds",
    "validation_end_date",
]

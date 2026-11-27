"""Document approvals: draft -> approved -> final, pinned to the exact PDF (piece 6).

Who must approve a template comes from firm rules (`documents.approval.classes` +
`documents.approval.<class>`, docs/document_approvals.md), never from the manifest's text:

* `approved_once`: the template was approved once by an attorney; each document is covered by an
  approval of its case (L01: the attorney pre-demand review). Stored as `approved` directly.
* `staff_send` / `attorney_review` / `attorney_signs`: a person with the rule's role approves
  each document. The approval row pins the PDF's sha256 (`target_hash`), and the approvals
  trigger refuses a decision if the document's sha256 no longer matches it.

Status flow (owner decision D17: superseded = `archived` + a `document.superseded` event):

    draft --request--> review --approved--> approved --mailed/filed--> final
                          |--changes_requested--> draft     (fix the data, rebuild: v+1)
                          '--rejected-----------> archived
    a rebuild of a not-final document: old -> archived, new version v+1 in the same family

`require_releasable` is the guard every mail / file step runs before the vendor call (D28),
whatever the playbook says. Messages name ids and reasons only, never document content.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    ConfigurationError,
    ConflictError,
    NotFoundError,
    PermanentBusinessError,
    PermissionDeniedError,
)
from app.db.models import AgentTask, Approval, Case, CaseEvent, Document
from app.db.session import Database
from app.rules.repository import RuleSet, load_rule_set
from app.services.lifecycle import _event
from app.storage import object_store
from app.workflows.contracts.lifecycle import DocumentApprovalInput, DocumentApprovalRequest

CLASSES_RULE = "documents.approval.classes"
APPROVED_ONCE = "approved_once"
PER_DOCUMENT_CLASSES = ("staff_send", "attorney_review", "attorney_signs")
CLASS_RULE_PREFIX = "documents.approval."
# documents.status after each decision on its approval
STATUS_AFTER = {"approved": "approved", "changes_requested": "draft", "rejected": "archived"}
# Status changes the code may make (anything else is refused).
TRANSITIONS: dict[str, set[str]] = {
    "draft": {"review", "archived"},
    "review": {"approved", "draft", "archived"},
    "approved": {"final", "archived"},
    "final": set(),
    "archived": set(),
}


class DocumentNotReleasableError(PermanentBusinessError):
    """A mail / file step was asked to send a document that is not approved as it is now."""


def check_transition(current: str, new: str) -> None:
    if new not in TRANSITIONS.get(current, set()):
        raise ConflictError(f"A document cannot go from {current} to {new}")


def approval_class(rules: RuleSet, template_key: str) -> str:
    """The template's class from the rules in force; a template without one is refused."""
    rule = rules.get(CLASSES_RULE)
    found = ((rule.parameters.get("by_template") or {}) if rule else {}).get(template_key)
    if found not in (APPROVED_ONCE, *PER_DOCUMENT_CLASSES):
        raise ConfigurationError(f"{template_key}: no approval class in {CLASSES_RULE}")
    return str(found)


def covering_rule(rules: RuleSet, template_key: str) -> str:
    """approved_once: which case approval covers each document of this template."""
    rule = rules.get(CLASS_RULE_PREFIX + APPROVED_ONCE)
    covered = ((rule.parameters.get("covered_by") or {}) if rule else {}).get(template_key)
    if not covered:
        raise ConfigurationError(f"{template_key}: approved_once but no covered_by rule")
    return str(covered)


def per_document_rule(rules: RuleSet, cls: str, template_key: str) -> tuple[str, str, list[str]]:
    """(rule key, approval_type, approver roles) for a per-document class."""
    key = CLASS_RULE_PREFIX + cls
    rule = rules.get(key)
    if rule is None or rule.enforcement_type != "require_approval":
        raise ConfigurationError(f"No approval rule {key!r} in force")
    params = rule.parameters
    approval_type = (params.get("approval_type_by_template") or {}).get(template_key) or params.get(
        "approval_type"
    )
    roles = list(params.get("approver_roles") or [])
    if not approval_type or not roles:
        raise ConfigurationError(f"{rule.ref} needs approval_type and approver_roles")
    return key, str(approval_type), roles


async def stored_sha256(settings: Settings, document: Document) -> str:
    """sha256 of the bytes actually stored for the document (decrypted)."""
    data = await object_store(settings).get_bytes(document.storage_key)
    return hashlib.sha256(data).hexdigest()


async def generated_event(session: AsyncSession, document: Document) -> dict[str, Any]:
    event = await session.scalar(
        select(CaseEvent).where(
            CaseEvent.case_id == document.case_id,
            CaseEvent.event_type == "document.generated",
            CaseEvent.payload["document_id"].astext == str(document.id),
        )
    )
    return dict(event.payload) if event else {}


async def document_from_step(
    session: AsyncSession, plan_id: UUID, step: str, *, exclude_task: UUID | None = None
) -> Document | None:
    """The document made by the latest completed run of `step` in this plan."""
    query = (
        select(AgentTask)
        .where(
            AgentTask.plan_id == plan_id,
            AgentTask.input_refs["step"].astext == step,
            AgentTask.status == "completed",
        )
        .order_by(AgentTask.completed_at.desc())
        .limit(1)
    )
    if exclude_task is not None:
        query = query.where(AgentTask.id != exclude_task)
    task = await session.scalar(query)
    document_id = (task.result_refs or {}).get("document_id") if task else None
    return await session.get(Document, UUID(document_id)) if document_id else None


async def approval_task(session: AsyncSession, approval: Approval) -> AgentTask | None:
    """The lifecycle task waiting for an approval (document approvals target the document)."""
    if approval.target_type == "agent_task":
        return await session.get(AgentTask, approval.target_id)
    return await session.scalar(
        select(AgentTask).where(AgentTask.result_refs["approval_id"].astext == str(approval.id))
    )


async def covering_approval_ok(
    session: AsyncSession, document: Document, plan_id: UUID | None, rule_key: str
) -> bool:
    """approved_once: the approval named on the document's generation event is approved, comes
    from the covering rule, and (when known) belongs to this plan."""
    approval_id = (await generated_event(session, document)).get("approval_id")
    if not approval_id:
        return False
    query = (
        select(Approval.id)
        .join(AgentTask, AgentTask.id == Approval.target_id)
        .where(
            Approval.id == UUID(approval_id),
            Approval.case_id == document.case_id,
            Approval.status == "approved",
            AgentTask.result_refs["approval_rule"].astext == rule_key,
        )
    )
    if plan_id is not None:
        query = query.where(AgentTask.plan_id == plan_id)
    return await session.scalar(query) is not None


# ---------------------------------------------------------------- the approval step


async def request_document_approval(
    db: Database, settings: Settings, params: DocumentApprovalInput
) -> DocumentApprovalRequest:
    """Ask for the approval the document's class needs (or confirm none is needed)."""
    async with db.session() as session:
        task = await session.get(AgentTask, params.task_id)
        if task is None:
            raise NotFoundError(f"Task {params.task_id} not found")
        refs = task.result_refs or {}
        if refs.get("approval_id"):  # repeated activity
            return DocumentApprovalRequest(approval_id=UUID(refs["approval_id"]))
        document = await document_from_step(session, params.plan_id, params.document_step)
        if document is None:
            raise PermanentBusinessError(
                f"No document generated by step {params.document_step!r} in this plan"
            )
        rules = await load_rule_set(session)
        cls = approval_class(rules, document.document_type)
        if cls == APPROVED_ONCE:
            rule_key = covering_rule(rules, document.document_type)
            if document.status != "approved" or not await covering_approval_ok(
                session, document, params.plan_id, rule_key
            ):
                raise DocumentNotReleasableError(
                    f"Document {document.id}: approved_once but no approved {rule_key} covers it"
                )
            return DocumentApprovalRequest(
                not_required=True,
                detail=f"{document.document_type} is approved_once (covered by {rule_key})",
                refs={"document_id": str(document.id), "sha256": document.sha256},
            )
        if document.status != "draft":
            raise DocumentNotReleasableError(
                f"Document {document.id} is {document.status}; only a draft can go for approval"
            )
        if await stored_sha256(settings, document) != document.sha256:
            raise DocumentNotReleasableError(f"Document {document.id}: stored file does not match")
        rule_key, approval_type, roles = per_document_rule(rules, cls, document.document_type)
        case = await session.get(Case, document.case_id)
        assert case is not None
        approval = Approval(
            case_id=document.case_id,
            approval_type=approval_type,
            target_type="document",
            target_id=document.id,
            target_document_id=document.id,
            target_hash=document.sha256,
            status="pending",
            request_summary=(
                f"{params.title}\n{document.title} ({document.document_type} v{document.version}) "
                f"for case {case.case_number}; PDF sha256 {document.sha256}; "
                f"approvers: {', '.join(roles)}. "
                f"View it with `make doc-show document={document.id}`."
            )[:2000],
        )
        session.add(approval)
        await session.flush()
        check_transition(document.status, "review")
        await session.execute(
            update(Document).where(Document.id == document.id).values(status="review")
        )
        await session.execute(
            update(AgentTask)
            .where(AgentTask.id == task.id)
            .values(
                status="waiting",
                result_refs={
                    **refs,
                    "approval_rule": rule_key,
                    "approval_id": str(approval.id),
                    "document_id": str(document.id),
                    "sha256": document.sha256,
                    "step": params.title,
                },
            )
        )
        session.add(
            _event(
                document.case_id,
                "approval.requested",
                {
                    "approval_id": str(approval.id),
                    "rule": rule_key,
                    "task_id": str(task.id),
                    "document_id": str(document.id),
                    "version": document.version,
                    "sha256": document.sha256,
                },
                correlation=approval.id,
            )
        )
        await session.commit()
        return DocumentApprovalRequest(approval_id=approval.id)


async def check_document_decision(
    session: AsyncSession,
    settings: Settings | None,
    approval: Approval,
    *,
    reviewer_user_id: UUID | None = None,
    status: str | None = None,
) -> Document:
    """Before a decision on a document approval: the document is still the one requested, and a
    court document that names its signing attorney is approved by that attorney (rule
    documents.approval.attorney_signs `signer: approver`)."""
    document = await session.get(Document, approval.target_document_id)
    if document is None:
        raise NotFoundError(f"Document {approval.target_document_id} not found")
    if document.sha256 != approval.target_hash:
        raise ConflictError(f"Document {document.id} changed since approval {approval.id}")
    if settings is not None and await stored_sha256(settings, document) != approval.target_hash:
        raise ConflictError(f"Document {document.id}: stored file does not match its approval")
    if document.status != "review":
        raise ConflictError(f"Document {document.id} is {document.status}, not awaiting review")
    if status == "approved" and reviewer_user_id is not None:
        generated = await session.scalar(
            select(CaseEvent.payload["signer_user_id"].astext).where(
                CaseEvent.case_id == document.case_id,
                CaseEvent.event_type == "document.generated",
                CaseEvent.payload["document_id"].astext == str(document.id),
            )
        )
        if generated and generated != str(reviewer_user_id):
            raise PermissionDeniedError(
                f"Document {document.id} names its signing attorney: only they may approve it"
            )
    return document


async def apply_document_decision(
    session: AsyncSession, approval: Approval, document: Document, status: str
) -> None:
    """The document's status after a decision (same transaction as the decision)."""
    new = STATUS_AFTER[status]
    check_transition(document.status, new)
    await session.execute(update(Document).where(Document.id == document.id).values(status=new))


async def withdraw_document_approval(session: AsyncSession, approval: Approval) -> None:
    if approval.target_type != "document" or approval.target_document_id is None:
        return
    await session.execute(
        update(Document)
        .where(Document.id == approval.target_document_id, Document.status == "review")
        .values(status="draft")
    )


# ---------------------------------------------------------------- the release guard (D28)


async def require_releasable(
    session: AsyncSession, settings: Settings, document: Document, plan_id: UUID | None
) -> None:
    """Refuse (DocumentNotReleasableError) unless this exact PDF may be mailed or filed."""
    where = f"Document {document.id}"
    newer = await session.scalar(
        select(func.max(Document.version)).where(
            Document.document_family_id == document.document_family_id
        )
    )
    if newer is not None and newer > document.version:
        raise DocumentNotReleasableError(f"{where} was superseded by version {newer}")
    if document.status != "approved":
        raise DocumentNotReleasableError(f"{where} is {document.status}, not approved")
    if await stored_sha256(settings, document) != document.sha256:
        raise DocumentNotReleasableError(f"{where}: stored file does not match its sha256")
    # D47: every enclosure recorded on the letter's build must still be exactly that file.
    for enclosure in (await generated_event(session, document)).get("enclosures") or []:
        attached = await session.get(Document, UUID(enclosure["document_id"]))
        if (
            attached is None
            or attached.sha256 != enclosure["sha256"]
            or attached.version != enclosure["version"]
            or await stored_sha256(settings, attached) != enclosure["sha256"]
        ):
            raise DocumentNotReleasableError(
                f"{where}: enclosure {enclosure['document_id']} changed since the letter was built"
            )
    rules = await load_rule_set(session)
    cls = approval_class(rules, document.document_type)
    if cls == APPROVED_ONCE:
        rule_key = covering_rule(rules, document.document_type)
        if not await covering_approval_ok(session, document, plan_id, rule_key):
            raise DocumentNotReleasableError(f"{where}: no approved {rule_key} covers it")
        return
    pinned = await session.scalar(
        select(Approval.id).where(
            Approval.target_document_id == document.id,
            Approval.target_hash == document.sha256,
            Approval.status == "approved",
        )
    )
    if pinned is None:
        raise DocumentNotReleasableError(f"{where}: no approval pinned to its sha256 ({cls})")


async def mark_released(session: AsyncSession, document: Document) -> None:
    check_transition(document.status, "final")
    await session.execute(update(Document).where(Document.id == document.id).values(status="final"))


# ---------------------------------------------------------------- rebuilds (D17)


async def supersede(session: AsyncSession, old: Document, new: Document, reason: str) -> None:
    """`new` replaces `old` (same family, next version); `old` becomes archived."""
    check_transition(old.status, "archived")
    await session.execute(update(Document).where(Document.id == old.id).values(status="archived"))
    pending = await session.scalars(
        select(Approval).where(Approval.target_document_id == old.id, Approval.status == "pending")
    )
    for approval in pending:  # a pending approval of the old version no longer applies
        await session.execute(
            update(Approval).where(Approval.id == approval.id).values(status="withdrawn")
        )
    session.add(
        _event(
            old.case_id,
            "document.superseded",
            {
                "document_id": str(old.id),
                "replaced_by": str(new.id),
                "family_id": str(old.document_family_id),
                "version": old.version,
                "new_version": new.version,
                "reason": reason,
            },
        )
    )


# ---------------------------------------------------------------- viewing (CLI now, API in Phase 5)


async def export_for_review(
    db: Database,
    settings: Settings,
    document_id: UUID,
    out_dir: Any,
    *,
    viewer_user_id: UUID | None = None,
) -> tuple[Any, Document]:
    """Decrypt a document's PDF, check it against its sha256 and write it to `out_dir` for a
    reviewer to open. With `viewer_user_id`, records who viewed which exact file."""
    async with db.session() as session:
        document = await session.get(Document, document_id)
        if document is None:
            raise NotFoundError(f"Document {document_id} not found")
        case = await session.get(Case, document.case_id) if document.case_id else None
        data = await object_store(settings).get_bytes(document.storage_key)
        if hashlib.sha256(data).hexdigest() != document.sha256:
            raise DocumentNotReleasableError(f"Document {document.id}: stored file does not match")
        folder = Path(out_dir)
        number = case.case_number if case else "no-case"
        path = folder / f"{number}-{document.document_type}-v{document.version}.pdf"
        await asyncio.to_thread(_write_file, path, data)
        if viewer_user_id is not None and document.case_id is not None:
            session.add(
                _event(
                    document.case_id,
                    "document.viewed",
                    {"document_id": str(document.id), "sha256": document.sha256},
                    actor_type="human",
                    actor_id=viewer_user_id,
                )
            )
            await session.commit()
    return path, document


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)

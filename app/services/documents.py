"""Generate a case document from the firm's templates.

    data (case data in the schema's shape) -> HTML (render.py) -> PDF (Gotenberg) ->
    encrypted object store -> `documents` row + `document_template_uses` rows + case event

The template, firm, state, client and schema versions used are the newest approved ones at the
moment the document is made, and every one of them is recorded against the document, so the
exact wording a consumer received can always be traced and re-created. The PDF's sha256 is on
the `documents` row (it is what an approval later pins).

Status (owner decision D14): a document starts as `draft`. Only a document covered by an
existing approval may start as `approved` - today the validation notice (L01), whose template
the attorney approved once and whose case has an approved attorney pre-demand review; the
approval id is recorded on the `document.generated` event. Court filings always need their own
per-document attorney approval.

The database work is split around the PDF call so no transaction is held open while Chromium
renders.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text

from app.core.config import Settings
from app.core.errors import ConfigurationError, NotFoundError
from app.db.models import Case, Client, Document, DocumentTemplateUse
from app.db.session import Database
from app.documents.pdf import html_to_pdf
from app.documents.render import TemplateSet, render_html
from app.documents.repository import client_document_settings, current_template_set
from app.services.document_approvals import supersede
from app.services.lifecycle import _event
from app.storage import object_store

PDF = "application/pdf"


@dataclass(frozen=True)
class GeneratedDocument:
    document_id: UUID
    sha256: str
    template: str  # e.g. "L01@v3"
    versions: list[str]  # every part used, e.g. ["L01@v3", "firm@v1", "state:OH@v1", ...]
    created: bool = True  # False: this actor had already made it (a retried step)


RESERVED_EVENT_KEYS = frozenset({"document_id", "template", "versions", "sha256", "approval_id"})


async def template_set_for_case(db: Database, case_id: UUID, template_key: str) -> TemplateSet:
    async with db.session() as session:
        client = await session.scalar(
            select(Client).join(Case, Case.client_id == Client.id).where(Case.id == case_id)
        )
        if client is None:
            raise NotFoundError(f"Case {case_id} not found")
        return await current_template_set(session, template_key, client_document_settings(client))


async def generate_case_document(
    db: Database,
    settings: Settings,
    *,
    case_id: UUID,
    template_key: str,
    data: dict[str, Any],
    actor_type: str = "system",
    actor_id: UUID | None = None,
    status: str = "draft",
    approval_id: UUID | None = None,
    parts: TemplateSet | None = None,
    correlation: UUID | None = None,
    event_details: dict[str, Any] | None = None,
    as_of: datetime | None = None,
    supersedes: UUID | None = None,
) -> GeneratedDocument:
    """`parts`: the template set the data was built for (so build and render use the same
    versions); `approval_id`: the approval that lets the document start `approved`;
    `supersedes`: an earlier, not-final document this one replaces (next version, same family;
    the old one is archived - decision D17)."""
    if status not in ("draft", "approved"):
        raise ConfigurationError(f"A new document starts as draft or approved, not {status!r}")
    if status == "approved" and approval_id is None:
        raise ConfigurationError("An approved document must name the approval that covers it")
    clash = RESERVED_EVENT_KEYS & set(event_details or {})
    if clash:
        raise ConfigurationError(f"event_details may not set {sorted(clash)}")
    if parts is None:
        parts = await template_set_for_case(db, case_id, template_key)
    html = render_html(parts, data)  # strict: schema, applicability, placeholders
    pdf = await html_to_pdf(settings, html, created_at=as_of)  # as_of: same data, same bytes
    storage_key, sha256 = await object_store(settings).put_bytes("documents", pdf)
    versions = [part.label for part in parts.parts()]
    async with db.session() as session:
        if actor_id is not None:
            # One document per actor (e.g. a lifecycle step's task id): an overlapping retry
            # waits here, then finds the first attempt's document instead of adding a second.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"document:{actor_type}:{actor_id}"},
            )
            existing = await session.scalar(
                select(Document).where(
                    Document.created_by_actor_type == actor_type,
                    Document.created_by_actor_id == actor_id,
                )
            )
            if existing is not None:  # our PDF object is left unreferenced
                return GeneratedDocument(
                    document_id=existing.id,
                    sha256=existing.sha256,
                    template=(existing.source_type or "").removeprefix("template:"),
                    versions=[],
                    created=False,
                )
        fields: dict[str, Any] = dict(
            case_id=case_id,
            document_type=template_key,
            title=parts.template.title,
            source_type=f"template:{parts.template.label}",
            storage_key=storage_key,
            sha256=sha256,
            mime_type=PDF,
            status=status,
            created_by_actor_type=actor_type,
            created_by_actor_id=actor_id,
        )
        old = await session.get(Document, supersedes) if supersedes else None
        if old is not None and old.status != "final":
            document = Document(
                id=uuid4(), document_family_id=old.document_family_id, version=old.version + 1,
                **fields,
            )  # fmt: skip
        else:  # nothing to replace (or it was already sent): a new family
            document = Document.new_root(**fields)
        session.add(document)
        await session.flush()
        if old is not None and old.status != "final":
            await supersede(session, old, document, "rebuilt")
        for part in parts.parts():
            session.add(DocumentTemplateUse(document_id=document.id, document_template_id=part.id))
        session.add(
            _event(
                case_id,
                "document.generated",
                {
                    "document_id": str(document.id),
                    "template": parts.template.label,
                    "versions": versions,
                    "sha256": sha256,
                    **({"approval_id": str(approval_id)} if approval_id else {}),
                    **(event_details or {}),
                },
                actor_type=actor_type,
                actor_id=actor_id,
                correlation=correlation,
            )
        )
        await session.commit()
    return GeneratedDocument(
        document_id=document.id, sha256=sha256, template=parts.template.label, versions=versions
    )


# ---------------------------------------------------------------- account documents (D47)

ACCOUNT_MEDIA = "account_media"
MEDIA_KINDS = (
    "agreement",
    "statement",
    "bill_of_sale",
    "chain_of_title",
    "payment_history",
    "other",
)


async def attach_account_document(
    db: Database,
    settings: Settings,
    *,
    case_id: UUID,
    data: bytes,
    kind: str,
    title: str,
    attached_by: UUID,
) -> GeneratedDocument:
    """Store an account document (agreement, statement, bill of sale ...) a person attaches to a
    case, so a letter can enclose it: encrypted file, `documents` row (type account_media,
    status final, sha256) and a `document.attached` event recording who attached it and when."""
    from app.db.models import User

    if kind not in MEDIA_KINDS:
        raise ConfigurationError(f"kind must be one of {MEDIA_KINDS}")
    if not data.startswith(b"%PDF"):
        raise ConfigurationError("Only PDF files can be attached")
    if not title.strip() or len(title) > 200:
        raise ConfigurationError("A title (up to 200 characters) is required")
    async with db.session() as session:
        case = await session.get(Case, case_id)
        person = await session.get(User, attached_by)
        if case is None:
            raise NotFoundError(f"Case {case_id} not found")
        if person is None or person.status != "active":
            raise ConfigurationError("The person attaching must be an active user")
    storage_key, sha256 = await object_store(settings).put_bytes("documents", data)
    async with db.session() as session:
        document = Document.new_root(
            case_id=case_id,
            document_type=ACCOUNT_MEDIA,
            title=" ".join(title.split()),
            source_type=f"upload:{kind}",
            storage_key=storage_key,
            sha256=sha256,
            mime_type=PDF,
            status="final",
            created_by_actor_type="human",
            created_by_actor_id=attached_by,
        )
        session.add(document)
        await session.flush()
        session.add(
            _event(
                case_id,
                "document.attached",
                {"document_id": str(document.id), "kind": kind, "sha256": sha256},
                actor_type="human",
                actor_id=attached_by,
            )
        )
        await session.commit()
    return GeneratedDocument(document_id=document.id, sha256=sha256, template=ACCOUNT_MEDIA,
                             versions=[])  # fmt: skip


async def case_documents(db: Database, case_id: UUID) -> list[Document]:
    async with db.session() as session:
        return list(
            await session.scalars(
                select(Document)
                .where(Document.case_id == case_id)
                .order_by(Document.created_at, Document.version)
            )
        )

"""Generate a case document from the firm's templates.

    data (case data in the schema's shape) -> HTML (render.py) -> PDF (Gotenberg) ->
    encrypted object store -> `documents` row + `document_template_uses` rows + case event

The template, firm, state, client and schema versions used are the newest approved ones at the
moment the document is made, and every one of them is recorded against the document, so the
exact wording a consumer received can always be traced and re-created. The PDF's sha256 is on
the `documents` row (it is what an approval later pins).

The database work is split around the PDF call so no transaction is held open while Chromium
renders.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select

from app.core.config import Settings
from app.core.errors import NotFoundError
from app.db.models import Case, Client, Document, DocumentTemplateUse
from app.db.session import Database
from app.documents.pdf import html_to_pdf
from app.documents.render import TemplateSet, render_html
from app.documents.repository import client_document_settings, current_template_set
from app.services.lifecycle import _event
from app.storage import object_store

PDF = "application/pdf"


@dataclass(frozen=True)
class GeneratedDocument:
    document_id: UUID
    sha256: str
    template: str  # e.g. "L01@v3"
    versions: list[str]  # every part used, e.g. ["L01@v3", "firm@v1", "state:OH@v1", ...]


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
) -> GeneratedDocument:
    parts = await template_set_for_case(db, case_id, template_key)
    return await store_case_document(
        db, settings, case_id=case_id, parts=parts, data=data, actor_type=actor_type,
        actor_id=actor_id, status=status,
    )  # fmt: skip


async def store_case_document(
    db: Database,
    settings: Settings,
    *,
    case_id: UUID,
    parts: TemplateSet,
    data: dict[str, Any],
    actor_type: str = "system",
    actor_id: UUID | None = None,
    status: str = "draft",
) -> GeneratedDocument:
    """Render `data` with exactly these versions, make the PDF, store it and record it."""
    template_key = parts.template.key
    html = render_html(parts, data)  # strict: schema, applicability, placeholders
    pdf = await html_to_pdf(settings, html)
    storage_key, sha256 = await object_store(settings).put_bytes("documents", pdf)
    versions = [part.label for part in parts.parts()]
    async with db.session() as session:
        document = Document.new_root(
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
        session.add(document)
        await session.flush()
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
                },
                actor_type=actor_type,
                actor_id=actor_id,
            )
        )
        await session.commit()
    return GeneratedDocument(
        document_id=document.id, sha256=sha256, template=parts.template.label, versions=versions
    )

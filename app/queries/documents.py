"""A stored document's file (decrypted for a signed-in staff member)."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import NotFoundError
from app.db.models import Case, Document
from app.storage import object_store


@dataclass(frozen=True)
class DocumentFile:
    content: bytes
    mime_type: str
    filename: str
    sha256: str


async def document_file(
    session: AsyncSession, settings: Settings, document_id: UUID
) -> DocumentFile:
    document = await session.get(Document, document_id)
    if document is None:
        raise NotFoundError(f"Document {document_id} not found")
    case = await session.get(Case, document.case_id) if document.case_id else None
    content = await object_store(settings).get_bytes(document.storage_key)
    extension = "pdf" if document.mime_type == "application/pdf" else "txt"
    prefix = f"{case.case_number}-" if case else ""
    return DocumentFile(
        content=content,
        mime_type=document.mime_type,
        filename=f"{prefix}{document.document_type}-v{document.version}.{extension}",
        sha256=document.sha256,
    )

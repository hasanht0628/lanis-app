"""Template versions in `document_templates`.

`sync_document_templates` makes the table match a validated package: a changed part becomes a
NEW approved version and the previous one is retired; an unchanged part is skipped; a part that
is gone from the package is retired. Rows are never edited (the database trigger enforces it and
also that the approver is an active attorney).

`current_template_set` reads the newest approved versions a document needs - the version in
force at the moment the document is made.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConfigurationError, PermissionDeniedError
from app.db.models import Client, DocumentTemplate, User
from app.documents.library import (
    DEFAULT_CLIENT_SETTINGS,
    FIRM_KEY,
    SCHEMA_KEY,
    Library,
    Part,
    client_key,
    state_key,
)
from app.documents.render import TemplateSet

# clients.config key naming the client's wording file in document_templates/config/clients/
CLIENT_DOCUMENT_SETTING = "document_settings"


@dataclass
class TemplateSyncReport:
    created: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    retired: list[str] = field(default_factory=list)


async def require_attorney(session: AsyncSession, email: str) -> UUID:
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        raise PermissionDeniedError(f"No user {email}")
    if user.status != "active" or "attorney" not in (user.roles or []):
        raise PermissionDeniedError(f"{email} is not an active attorney; only an attorney can "
                                    "change document templates")  # fmt: skip
    return user.id


async def sync_document_templates(
    session: AsyncSession, library: Library, *, approved_by_user_id: UUID
) -> TemplateSyncReport:
    """Load a VALIDATED package (see validation.validate_library). Caller commits."""
    report = TemplateSyncReport()
    current = {
        row.template_key: row
        for row in (
            await session.scalars(
                select(DocumentTemplate).where(DocumentTemplate.status == "approved")
            )
        ).all()
    }
    wanted = {part.key: part for part in library.parts()}
    for key, part in wanted.items():
        digest = part.content_sha256()
        existing = current.get(key)
        if existing is not None and existing.content_sha256 == digest:
            report.unchanged.append(f"{key}@v{existing.version}")
            continue
        latest = await session.scalar(
            select(func.max(DocumentTemplate.version)).where(DocumentTemplate.template_key == key)
        )
        if existing is not None:
            await _retire(session, existing)
            report.retired.append(f"{key}@v{existing.version}")
        version = (latest or 0) + 1
        session.add(
            DocumentTemplate(
                template_key=key,
                version=version,
                kind=part.kind,
                title=part.title,
                category=part.category,
                jurisdiction=part.jurisdiction,
                manifest=part.manifest,
                files=part.files,
                content_sha256=digest,
                status="approved",
                approved_by_user_id=approved_by_user_id,
            )
        )
        # Flush per row: the retired row must be written before its replacement (one approved
        # version per key is a unique index).
        await session.flush()
        report.created.append(f"{key}@v{version}")
    for key, existing in current.items():
        if key not in wanted:
            await _retire(session, existing)
            report.retired.append(f"{key}@v{existing.version}")
    await session.flush()
    return report


async def _retire(session: AsyncSession, row: DocumentTemplate) -> None:
    await session.execute(
        update(DocumentTemplate).where(DocumentTemplate.id == row.id).values(status="retired")
    )
    await session.flush()


def client_document_settings(client: Client) -> str:
    """Which wording file a client's documents use (clients.config.document_settings)."""
    configured = (client.config or {}).get(CLIENT_DOCUMENT_SETTING)
    return str(configured) if configured else DEFAULT_CLIENT_SETTINGS


async def current_part(session: AsyncSession, key: str) -> Part:
    row = await session.scalar(
        select(DocumentTemplate).where(
            DocumentTemplate.template_key == key, DocumentTemplate.status == "approved"
        )
    )
    if row is None:
        raise ConfigurationError(
            f"No approved document template {key!r} - run `make load-templates`"
        )
    return part_from_row(row)


async def current_template_set(
    session: AsyncSession, template_key: str, client_settings: str
) -> TemplateSet:
    template = await current_part(session, template_key)
    if template.kind != "template":
        raise ConfigurationError(f"{template_key!r} is not a template")
    return TemplateSet(
        template=template,
        firm=await current_part(session, FIRM_KEY),
        state=await current_part(session, state_key(template.jurisdiction or "")),
        client=await current_part(session, client_key(client_settings)),
        schema=await current_part(session, SCHEMA_KEY),
    )


def part_from_row(row: DocumentTemplate) -> Part:
    return Part(
        key=row.template_key,
        kind=row.kind,  # type: ignore[arg-type]
        title=row.title,
        category=row.category,
        jurisdiction=row.jurisdiction,
        manifest=row.manifest,
        files=row.files,
        version=row.version,
        id=row.id,
    )

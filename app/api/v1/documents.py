"""A generated document's file (e.g. the validation notice PDF), decrypted for staff."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import Response

from app.api.deps import PrincipalDep, SessionDep, SettingsDep
from app.queries.documents import document_file

router = APIRouter(tags=["documents"])


@router.get(
    "/documents/{document_id}/file",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def document(
    document_id: UUID, _: PrincipalDep, session: SessionDep, settings: SettingsDep
) -> Response:
    found = await document_file(session, settings, document_id)
    return Response(
        content=found.content,
        media_type=found.mime_type,
        headers={
            "Content-Disposition": f'inline; filename="{found.filename}"',
            "Cache-Control": "no-store",  # consumer data: never cached by the browser
            "X-Content-SHA256": found.sha256,
        },
    )

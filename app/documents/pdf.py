"""HTML -> PDF through Gotenberg (headless Chromium in the `gotenberg` compose service).

Chromium is the engine the template previews were made with, so a rendered PDF matches them.
The page size and margins come from the templates' own `@page` CSS. Gotenberg runs inside our
network with JavaScript disabled and no network access for the page, so consumer data never
leaves it.
"""

from __future__ import annotations

import httpx

from app.core.config import Settings
from app.core.errors import PermanentBusinessError, TransientError

CONVERT_HTML = "/forms/chromium/convert/html"


async def html_to_pdf(settings: Settings, html: str) -> bytes:
    form = {"preferCssPageSize": "true", "printBackground": "true"}
    try:
        async with httpx.AsyncClient(
            base_url=settings.gotenberg_url, timeout=settings.gotenberg_timeout_seconds
        ) as client:
            response = await client.post(
                CONVERT_HTML,
                files={"files": ("index.html", html.encode(), "text/html")},
                data=form,
            )
    except httpx.HTTPError as exc:
        raise TransientError(
            f"PDF service unavailable at {settings.gotenberg_url} ({type(exc).__name__}) - "
            "is `make up` running?"
        ) from None
    if response.status_code >= 500 or response.status_code == 429:
        raise TransientError(f"PDF service error {response.status_code}")
    if response.status_code != 200:
        raise PermanentBusinessError(
            f"PDF service rejected the document ({response.status_code}): {response.text[:200]}"
        )
    if not response.content.startswith(b"%PDF"):
        raise TransientError("PDF service returned something that is not a PDF")
    return response.content

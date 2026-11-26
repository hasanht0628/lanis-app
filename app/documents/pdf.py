"""HTML -> PDF through Gotenberg (headless Chromium in the `gotenberg` compose service).

Chromium is the engine the template previews were made with, so a rendered PDF matches them.
The page size and margins come from the templates' own `@page` CSS. Gotenberg runs inside our
network with JavaScript disabled and no network access for the page, so consumer data never
leaves it.

Chromium stamps the render time into the PDF (`/CreationDate`, `/ModDate`). Pass `created_at`
(the document's as-of moment) and both are set to it, so the same document data always gives
the same bytes. The stamps are replaced with values of the same length, so the PDF's byte
offsets (xref table) stay valid.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import httpx

from app.core.config import Settings
from app.core.errors import ConfigurationError, PermanentBusinessError, TransientError

CONVERT_HTML = "/forms/chromium/convert/html"


_PDF_DATE = re.compile(rb"/(CreationDate|ModDate) \(D:\d{14}[+-]\d\d'\d\d'\)")


def stamp_pdf_dates(pdf: bytes, created_at: datetime) -> bytes:
    """Set the Info dictionary's creation/modification dates to `created_at` (UTC)."""
    if created_at.tzinfo is None:
        raise ValueError("created_at must be timezone-aware")
    stamp = created_at.astimezone(UTC).strftime("D:%Y%m%d%H%M%S+00'00'").encode()
    stamped, count = _PDF_DATE.subn(lambda m: b"/" + m.group(1) + b" (" + stamp + b")", pdf)
    if count != 2:  # the PDF engine changed its date format: same bytes can no longer hold
        raise ConfigurationError(
            f"PDF dates not in the expected format ({count} of 2 stamped) - check the PDF engine"
        )
    return stamped


async def html_to_pdf(
    settings: Settings, html: str, *, created_at: datetime | None = None
) -> bytes:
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
    if created_at is not None:
        return stamp_pdf_dates(response.content, created_at)
    return response.content

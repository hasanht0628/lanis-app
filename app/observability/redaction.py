"""Scrubs sensitive values before they reach logs (and, later, traces).

Two layers:
1. Key-based: values under sensitive keys (ssn, dob, password, token...) are replaced entirely.
2. Pattern-based: SSN-like and long account/card-like numbers inside any string are masked,
   as are passwords embedded in connection URLs.

This is a safety net, not a licence to log PII. Code should log IDs, not consumer data.
The patterns deliberately over-redact (e.g. any standalone 9-digit number).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEYS = frozenset(
    {
        "ssn",
        "encrypted_ssn",
        "social_security_number",
        "dob",
        "date_of_birth",
        "legal_name",
        "contact_data",
        "authorization",
        "cookie",
        "set-cookie",
        "database_url",
        "credential_secret_ref",
    }
)
_SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "private_key",
)

# Boundaries exclude letters, digits and '-', so parts of UUIDs/identifiers are never matched
# (a UUID's last group can be 12 plain digits).
_B_START = r"(?<![\w-])"
_B_END = r"(?![\w-])"
# 123-45-6789, 123 45 6789, or a standalone 9-digit number
_SSN_RE = re.compile(_B_START + r"\d{3}[- ]?\d{2}[- ]?\d{4}" + _B_END)
# 12-19 consecutive digits: card / bank / account numbers -> keep last 4
_LONG_NUMBER_RE = re.compile(_B_START + r"\d{8,15}(\d{4})" + _B_END)
# scheme://user:password@host -> scheme://user:[REDACTED]@host
_URL_PASSWORD_RE = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://[^:/\s@]+:)([^@\s]+)(@)")


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SENSITIVE_KEYS or any(f in lowered for f in _SENSITIVE_KEY_FRAGMENTS)


def _is_token_count(key: str, value: Any) -> bool:
    """LLM usage metrics (`input_tokens=2329`) are numbers, not credentials - keep them visible."""
    return key.lower().endswith("_tokens") and type(value) is int


def redact_text(text: str) -> str:
    text = _URL_PASSWORD_RE.sub(rf"\1{REDACTED}\3", text)
    text = _LONG_NUMBER_RE.sub(r"[REDACTED-NUMBER-****\1]", text)
    return _SSN_RE.sub("[REDACTED-SSN]", text)


def redact(value: Any) -> Any:
    """Recursively redact a value (str, mapping, list/tuple/set; other types pass through)."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            k: (
                REDACTED
                if isinstance(k, str) and is_sensitive_key(k) and not _is_token_count(k, v)
                else redact(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return type(value)(redact(v) for v in value)
    return value


def redact_event_dict(_logger: Any, _method: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    """structlog processor."""
    return redact(event_dict)

"""Fake vendors for local development and tests (synthetic data only).

They return "clear" / "mailed" unless the case's account asks for something else in
`accounts.extra_data.fake_vendor`, e.g. {"lexisnexis": "bankruptcy", "dmdc": "active_duty"}
(set with `make lifecycle case=... fake=lexisnexis=bankruptcy`). Same idempotency key -> same
external id, like a real vendor that de-duplicates requests.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from app.integrations import VendorResult
from app.lifecycle.catalog import INTEGRATIONS


@dataclass(frozen=True)
class FakeAdapter:
    provider: str
    integration_type: str
    display_name: str
    default_outcome: str

    async def call(
        self, operation: str, request: dict[str, Any], *, idempotency_key: str
    ) -> VendorResult:
        allowed = INTEGRATIONS[(self.provider, operation)].outcomes
        wanted = request.get("fake_outcome") or self.default_outcome
        outcome = wanted if wanted in allowed else self.default_outcome
        job = hashlib.sha256(f"{self.provider}:{idempotency_key}".encode()).hexdigest()[:16]
        return VendorResult(
            outcome=outcome,
            external_id=f"FAKE-{self.provider.upper()}-{job}",
            response={"fake": True, "operation": operation, "outcome": outcome},
        )


FAKE_ADAPTERS: dict[str, FakeAdapter] = {
    "lexisnexis": FakeAdapter("lexisnexis", "scrub", "LexisNexis (fake)", "clear"),
    "dmdc": FakeAdapter("dmdc", "scrub", "DoD DMDC SCRA (fake)", "clear"),
    "print_vendor": FakeAdapter(
        "print_vendor", "print_mail", "Print & mail vendor (fake)", "mailed"
    ),
    "court_efile": FakeAdapter("court_efile", "efile", "Court e-filing (fake)", "filed"),
}

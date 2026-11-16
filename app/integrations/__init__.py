"""External vendors (scrubs, print/mail, ...) behind one adapter interface.

Only fake adapters exist today (fakes.py) and they are refused outside local/test environments:
production needs a real adapter per provider returning the outcomes declared in
app/lifecycle/catalog.py. Every call is recorded in `integration_operations` with an idempotency
key (app/services/lifecycle_steps.py), so a retried activity never repeats a vendor action.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.config import Settings
from app.core.errors import ConfigurationError


@dataclass(frozen=True)
class VendorResult:
    outcome: str
    external_id: str
    response: dict[str, Any] = field(default_factory=dict)


class VendorAdapter(Protocol):
    provider: str
    integration_type: str
    display_name: str

    async def call(
        self, operation: str, request: dict[str, Any], *, idempotency_key: str
    ) -> VendorResult: ...


def adapter_for(provider: str, settings: Settings) -> VendorAdapter:
    from app.integrations.fakes import FAKE_ADAPTERS

    if not settings.is_local:
        raise ConfigurationError(f"No production adapter for {provider!r} yet (fakes are dev-only)")
    adapter = FAKE_ADAPTERS.get(provider)
    if adapter is None:
        raise ConfigurationError(f"No adapter for provider {provider!r}")
    return adapter

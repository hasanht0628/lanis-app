"""Temporal client connection."""

from __future__ import annotations

import asyncio
from pathlib import Path

from temporalio.client import Client, TLSConfig
from temporalio.contrib.pydantic import pydantic_data_converter

from app.core.config import TemporalSettings


def _tls_config(settings: TemporalSettings) -> bool | TLSConfig:
    if not settings.tls_enabled:
        # API keys are only sent over TLS.
        return settings.api_key is not None

    def read(path: Path | None) -> bytes | None:
        return path.read_bytes() if path is not None else None

    return TLSConfig(
        server_root_ca_cert=read(settings.tls_server_ca_path),
        client_cert=read(settings.tls_client_cert_path),
        client_private_key=read(settings.tls_client_key_path),
        domain=settings.tls_server_name,
    )


async def connect_temporal(settings: TemporalSettings) -> Client:
    """Connect to Temporal. All payloads use the Pydantic data converter."""
    return await Client.connect(
        settings.address,
        namespace=settings.namespace,
        tls=_tls_config(settings),
        api_key=settings.api_key.get_secret_value() if settings.api_key else None,
        data_converter=pydantic_data_converter,
    )


class TemporalClientProvider:
    """Lazily connects and caches one client per process.

    The API keeps running if Temporal is down at startup; the first request that needs
    Temporal retries the connection.
    """

    def __init__(self, settings: TemporalSettings) -> None:
        self._settings = settings
        self._client: Client | None = None
        self._lock = asyncio.Lock()

    async def get(self) -> Client:
        if self._client is None:
            async with self._lock:
                if self._client is None:
                    self._client = await connect_temporal(self._settings)
        return self._client

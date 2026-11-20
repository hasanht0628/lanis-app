"""Object storage for documents and raw vendor responses.

Local implementation: files under `settings.storage_dir`, AES-256-GCM encrypted with
PII_ENCRYPTION_KEY (they contain consumer data). Interim until S3 + KMS; callers only see keys,
so swapping the backend does not change them.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from uuid import uuid4

from app.core.config import Settings
from app.core.errors import ConfigurationError, NotFoundError
from app.core.pii import PiiCipher


class ObjectStore:
    def __init__(self, root: Path, cipher: PiiCipher) -> None:
        self._root = root
        self._cipher = cipher

    def _path(self, key: str) -> Path:
        path = (self._root / key).resolve()
        if self._root.resolve() not in path.parents:
            raise NotFoundError("Invalid storage key")
        return path

    async def put_text(self, prefix: str, text: str) -> tuple[str, str]:
        """Store `text`; returns (storage key, sha256 of the plaintext)."""
        return await self.put_bytes(prefix, text.encode())

    async def get_text(self, key: str) -> str:
        return (await self.get_bytes(key)).decode()

    async def put_bytes(self, prefix: str, data: bytes) -> tuple[str, str]:
        """Store `data` (e.g. a PDF); returns (storage key, sha256 of the plaintext)."""
        key = f"{prefix}/{uuid4().hex}.enc"
        path = self._path(key)
        blob = self._cipher.encrypt_bytes(data)

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)

        await asyncio.to_thread(write)
        return key, hashlib.sha256(data).hexdigest()

    async def get_bytes(self, key: str) -> bytes:
        path = self._path(key)
        if not await asyncio.to_thread(path.is_file):
            raise NotFoundError(f"No stored object {key}")
        return self._cipher.decrypt_bytes(await asyncio.to_thread(path.read_bytes))


def object_store(settings: Settings) -> ObjectStore:
    if settings.pii_encryption_key is None:
        raise ConfigurationError("PII_ENCRYPTION_KEY is not set (needed to store documents)")
    cipher = PiiCipher(settings.pii_encryption_key.get_secret_value())
    return ObjectStore(settings.storage_dir, cipher)

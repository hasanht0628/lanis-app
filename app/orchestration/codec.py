"""Temporal payload encryption: everything Temporal stores is ciphertext.

Workflow inputs/outputs, activity arguments/results, agent prompts and model responses are
encrypted by the client/worker before they reach the Temporal server (AES-256-GCM, key in
TEMPORAL_PAYLOAD_ENCRYPTION_KEY). Temporal's server, database and UI only ever see ciphertext;
only our own processes - which hold the key - can read history (Temporal's standard "payload
codec" pattern). This keeps consumer data out of Temporal in readable form (master prompt D/H).

Format: metadata {"encoding": "binary/encrypted", "encryption-key-id": <id>}, data = nonce +
ciphertext of the serialized original Payload. The key id detects a wrong/rotated key instead of
silently failing.
"""

from __future__ import annotations

import base64
import hashlib
import os
from collections.abc import Sequence

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from temporalio.api.common.v1 import Payload
from temporalio.converter import PayloadCodec

from app.core.errors import ConfigurationError

ENCODING = b"binary/encrypted"
_NONCE_BYTES = 12


class EncryptionCodec(PayloadCodec):
    def __init__(self, key_b64: str) -> None:
        try:
            key = base64.b64decode(key_b64, validate=True)
        except ValueError:
            raise ConfigurationError(
                "TEMPORAL_PAYLOAD_ENCRYPTION_KEY is not valid base64"
            ) from None
        if len(key) != 32:
            raise ConfigurationError("TEMPORAL_PAYLOAD_ENCRYPTION_KEY must decode to 32 bytes")
        self._aead = AESGCM(key)
        self.key_id = hashlib.sha256(key).hexdigest()[:16].encode()

    async def encode(self, payloads: Sequence[Payload]) -> list[Payload]:
        return [
            Payload(
                metadata={"encoding": ENCODING, "encryption-key-id": self.key_id},
                data=self._encrypt(p.SerializeToString()),
            )
            for p in payloads
        ]

    async def decode(self, payloads: Sequence[Payload]) -> list[Payload]:
        decoded = []
        for p in payloads:
            if p.metadata.get("encoding", b"") != ENCODING:
                decoded.append(p)  # not ours (e.g. written before encryption was enabled)
                continue
            if p.metadata.get("encryption-key-id") != self.key_id:
                raise ConfigurationError(
                    "Temporal payload was encrypted with a different key "
                    f"({p.metadata.get('encryption-key-id', b'?').decode()})"
                )
            decoded.append(Payload.FromString(self._decrypt(p.data)))
        return decoded

    def _encrypt(self, data: bytes) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, data, self.key_id)

    def _decrypt(self, data: bytes) -> bytes:
        return self._aead.decrypt(data[:_NONCE_BYTES], data[_NONCE_BYTES:], self.key_id)

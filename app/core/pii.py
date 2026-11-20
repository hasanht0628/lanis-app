"""Field-level encryption for highly sensitive values (SSNs) stored in the database.

AES-256-GCM with a key from PII_ENCRYPTION_KEY. Ciphertext layout: b"v1" + 12-byte nonce +
ciphertext+tag, so the scheme can be rotated / replaced (e.g. AWS KMS envelope encryption) later
without ambiguity. Plaintext never leaves this module except via `decrypt`, which nothing in the
app currently needs.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.errors import ConfigurationError

_VERSION = b"v1"
_NONCE_BYTES = 12


class PiiCipher:
    def __init__(self, key_b64: str) -> None:
        try:
            key = base64.b64decode(key_b64, validate=True)
        except binascii.Error:
            raise ConfigurationError("PII_ENCRYPTION_KEY is not valid base64") from None
        if len(key) != 32:
            raise ConfigurationError("PII_ENCRYPTION_KEY must decode to 32 bytes")
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: str) -> bytes:
        return self.encrypt_bytes(plaintext.encode())

    def decrypt(self, blob: bytes) -> str:
        return self.decrypt_bytes(blob).decode()

    def encrypt_bytes(self, plaintext: bytes) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        return _VERSION + nonce + self._aead.encrypt(nonce, plaintext, _VERSION)

    def decrypt_bytes(self, blob: bytes) -> bytes:
        if blob[:2] != _VERSION:
            raise ValueError("Unknown PII ciphertext version")
        nonce, body = blob[2 : 2 + _NONCE_BYTES], blob[2 + _NONCE_BYTES :]
        return self._aead.decrypt(nonce, body, _VERSION)

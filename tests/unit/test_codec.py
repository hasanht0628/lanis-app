import base64
import os

import pytest
from temporalio.api.common.v1 import Payload

from app.core.errors import ConfigurationError
from app.orchestration.codec import ENCODING, EncryptionCodec


def key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


async def test_round_trip_and_ciphertext() -> None:
    codec = EncryptionCodec(key())
    original = Payload(metadata={"encoding": b"json/plain"}, data=b'{"name": "Jane Synthetic"}')
    [encoded] = await codec.encode([original])
    assert encoded.metadata["encoding"] == ENCODING
    assert b"Jane" not in encoded.data and b"json/plain" not in encoded.SerializeToString()
    assert await codec.decode([encoded]) == [original]


async def test_wrong_key_is_detected_not_garbled() -> None:
    [encoded] = await EncryptionCodec(key()).encode([Payload(data=b"x")])
    with pytest.raises(ConfigurationError, match="different key"):
        await EncryptionCodec(key()).decode([encoded])


async def test_unencrypted_payloads_pass_through() -> None:
    plain = Payload(metadata={"encoding": b"json/plain"}, data=b"1")
    assert await EncryptionCodec(key()).decode([plain]) == [plain]


def test_bad_key_rejected() -> None:
    with pytest.raises(ConfigurationError):
        EncryptionCodec(base64.b64encode(b"short").decode())

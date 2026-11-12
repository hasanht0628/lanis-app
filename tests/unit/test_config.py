import ssl
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import DatabaseSettings, TemporalSettings
from app.db.session import ssl_connect_arg

DB_URL = "postgresql+asyncpg://lanis:s3cr3t@localhost:5433/lanis"


def test_database_password_is_not_exposed_in_repr() -> None:
    settings = DatabaseSettings(_env_file=None, url=DB_URL)
    assert "s3cr3t" not in repr(settings)
    assert "s3cr3t" not in str(settings.model_dump())


def test_verify_full_requires_a_ca_bundle() -> None:
    with pytest.raises(ValidationError, match="DATABASE_SSL_ROOT_CERT"):
        DatabaseSettings(_env_file=None, url=DB_URL, ssl_mode="verify-full")


@pytest.mark.parametrize(("mode", "expected"), [("disable", False), ("require", "require")])
def test_ssl_modes_map_to_asyncpg_arguments(mode: str, expected: object) -> None:
    settings = DatabaseSettings(_env_file=None, url=DB_URL, ssl_mode=mode)
    assert ssl_connect_arg(settings) == expected


def test_verify_full_builds_a_verifying_ssl_context(tmp_path: Path) -> None:
    ca = ssl.get_default_verify_paths().cafile
    if ca is None:
        pytest.skip("no system CA bundle available")
    settings = DatabaseSettings(
        _env_file=None, url=DB_URL, ssl_mode="verify-full", ssl_root_cert=Path(ca)
    )
    context = ssl_connect_arg(settings)
    assert isinstance(context, ssl.SSLContext)
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_temporal_client_cert_requires_key() -> None:
    with pytest.raises(ValidationError, match="must be set together"):
        TemporalSettings(_env_file=None, tls_client_cert_path=Path("client.pem"))

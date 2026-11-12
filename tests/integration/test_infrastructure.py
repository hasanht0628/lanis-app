"""Checks against the real local services. Run with `make test-integration` after `make up`."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import Database
from app.main import create_app

pytestmark = pytest.mark.integration


async def test_postgres_is_reachable_with_pgvector() -> None:
    db = Database(get_settings().database)
    try:
        async with db.engine.connect() as conn:
            extensions = set(
                (await conn.execute(text("SELECT extname FROM pg_extension"))).scalars()
            )
            current_user = (await conn.execute(text("SELECT current_user"))).scalar_one()
    finally:
        await db.dispose()
    assert "vector" in extensions
    # The app connects as the least-privilege `lanis` role, not the superuser.
    assert current_user == "lanis"


def test_readiness_reports_all_dependencies_up() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/health")
    assert response.status_code == 200, response.text
    assert response.json()["checks"] == {"database": "up", "temporal": "up"}

"""API behaviour with Postgres and Temporal UNREACHABLE (no Docker needed)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import DatabaseSettings, LoggingSettings, Settings, TemporalSettings
from app.main import create_app


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        app_env="test",
        health_check_timeout_seconds=1,
        # Port 1 on localhost: connections are refused immediately.
        database=DatabaseSettings(
            _env_file=None,
            url="postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none",
            connect_timeout_seconds=1,
        ),
        temporal=TemporalSettings(_env_file=None, address="127.0.0.1:1", connect_timeout_seconds=1),
        logging=LoggingSettings(_env_file=None, level="WARNING", format="console"),
    )
    with TestClient(create_app(settings), raise_server_exceptions=False) as test_client:
        yield test_client


def test_liveness_does_not_depend_on_infrastructure(client: TestClient) -> None:
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_reports_each_dependency_down(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"] == {"database": "down", "temporal": "down"}


def test_request_id_is_echoed_or_generated(client: TestClient) -> None:
    assert (
        client.get("/health/live", headers={"X-Request-ID": "abc-123"}).headers["x-request-id"]
        == "abc-123"
    )
    # Invalid incoming IDs are replaced, not reflected.
    generated = client.get("/health/live", headers={"X-Request-ID": "<script>"}).headers[
        "x-request-id"
    ]
    assert generated != "<script>"
    assert len(generated) == 32


def test_temporal_outage_returns_503_with_error_shape(client: TestClient) -> None:
    response = client.post("/workflows/hello", json={"name": "test"})
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "temporarily_unavailable"
    assert error["request_id"] == response.headers["x-request-id"]


def test_invalid_workflow_input_is_rejected(client: TestClient) -> None:
    assert client.post("/workflows/hello", json={"name": ""}).status_code == 422
    assert (
        client.post("/workflows/hello", json={"name": "x", "wait_seconds": -1}).status_code == 422
    )

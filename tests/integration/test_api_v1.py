"""Staff API v1 end to end: sign-in, roles, and the screens' data and actions against a real
(scratch) database and a lifecycle running on Temporal's time-skipping test server.

The API is called over ASGI exactly as the web UI calls it (bearer token from dev sign-in).
Decisions and resumes go through the running workflow, so the role checks of the workflow and
the database apply - the API cannot bypass them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from pydantic import SecretStr
from pydantic_ai.durable_exec.temporal import PydanticAIPlugin
from temporalio.client import Client
from temporalio.testing import WorkflowEnvironment

from app.agents.case_tools.tools import set_tool_database
from app.agents.models import set_model_override
from app.api.deps import get_temporal
from app.core.config import AuthSettings, DatabaseSettings, Settings, TemporalSettings
from app.db.session import Database
from app.main import create_app
from app.orchestration.registry import bound_activities
from app.orchestration.starters import start_lifecycle
from app.orchestration.worker import build_worker
from tests.support.fake_checklist import fake_checklist_model
from tests.support.firm_config import load_firm_config
from tests.support.scratch_db import (
    ScratchDatabases,
    app_dsn,
    app_sqlalchemy_url,
    run_alembic,
    run_script,
)
from tests.unit.test_rules_and_pii import key as new_pii_key

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
async def temporal() -> AsyncIterator[WorkflowEnvironment]:
    env = await WorkflowEnvironment.start_time_skipping(plugins=[PydanticAIPlugin()])
    try:
        yield env
    finally:
        await env.shutdown()


class _TestTemporal:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def client(self) -> Client:
        return self._client


@pytest.fixture
async def env(
    scratch: ScratchDatabases, temporal: WorkflowEnvironment, tmp_path: Path
) -> AsyncIterator[dict[str, Any]]:
    name = await scratch.create("api")
    await asyncio.to_thread(run_alembic, name, "upgrade", "head")
    seeded = await asyncio.to_thread(run_script, name, "scripts/seed.py")
    assert seeded.returncode == 0, seeded.stderr
    url = app_sqlalchemy_url(name)
    db = Database(DatabaseSettings(url=SecretStr(url)))
    await load_firm_config(db)
    task_queue = f"api-{uuid4().hex[:8]}"
    settings = Settings(
        app_env="test",
        database=DatabaseSettings(url=SecretStr(url)),
        pii_encryption_key=SecretStr(new_pii_key()),
        storage_dir=tmp_path / "objects",
        temporal=TemporalSettings(task_queue=task_queue),
        auth=AuthSettings(mode="dev", dev_signing_key=SecretStr(new_pii_key())),
    )
    set_model_override("pre_demand_checklist", fake_checklist_model()[0])
    set_tool_database(db)
    app = create_app(settings)
    app.dependency_overrides[get_temporal] = lambda: _TestTemporal(temporal.client)
    worker = build_worker(
        temporal.client, task_queue=task_queue, activities=bound_activities(db, settings)
    )
    async with worker, app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield {"name": name, "db": db, "settings": settings, "http": http,
                   "client": temporal.client}  # fmt: skip
    set_model_override("pre_demand_checklist", None)
    set_tool_database(None)
    await db.dispose()


# ---------------------------------------------------------------- helpers


async def fetch(env: dict[str, Any], sql: str, *args: Any) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(app_dsn(env["name"]))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def sign_in(env: dict[str, Any], email: str) -> dict[str, str]:
    response = await env["http"].post("/api/v1/auth/dev-login", json={"email": email})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def start(env: dict[str, Any], number: str) -> UUID:
    target = (await fetch(env, "SELECT id FROM cases WHERE case_number = $1", number))[0]["id"]
    await start_lifecycle(env["client"], env["settings"].temporal, case_id=target)
    return target


async def until(
    env: dict[str, Any], headers: dict[str, str], case: UUID, check: Callable[[dict], bool]
) -> dict[str, Any]:
    async with asyncio.timeout(30):
        while True:
            response = await env["http"].get(f"/api/v1/cases/{case}/progress", headers=headers)
            assert response.status_code == 200, response.text
            progress = response.json()
            if progress and check(progress):
                return progress
            await asyncio.sleep(0.2)


# ---------------------------------------------------------------- sign-in and roles


async def test_sign_in_and_staff_only_access(env: dict[str, Any]) -> None:
    http = env["http"]
    assert (await http.get("/api/v1/cases")).status_code == 401
    bad = await http.get("/api/v1/cases", headers={"Authorization": "Bearer nonsense"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "unauthenticated"
    assert (await http.get("/api/v1/auth/config")).json() == {"mode": "dev", "oidc": None}
    emails = {u["email"] for u in (await http.get("/api/v1/auth/dev-users")).json()}
    assert "attorney@example.com" in emails
    unknown = await http.post("/api/v1/auth/dev-login", json={"email": "nobody@example.com"})
    assert unknown.status_code == 401

    headers = await sign_in(env, "operator@example.com")
    me = (await http.get("/api/v1/me", headers=headers)).json()
    assert (me["email"], me["roles"]) == ("operator@example.com", ["operator"])
    page = (await http.get("/api/v1/cases?limit=2", headers=headers)).json()
    assert page["total"] == 6 and len(page["items"]) == 2

    # a client-portal user (not staff) and a disabled user get nothing
    await fetch(env, "INSERT INTO users (email, display_name, roles) VALUES "
                     "('client@example.com', 'Client Viewer', '[\"client_viewer\"]')")  # fmt: skip
    client_headers = (await http.post("/api/v1/auth/dev-login",
                                      json={"email": "client@example.com"}))  # fmt: skip
    assert client_headers.status_code == 401
    await fetch(env, "UPDATE users SET status = 'disabled' WHERE email = 'operator@example.com'")
    assert (await http.get("/api/v1/me", headers=headers)).status_code == 403


# ---------------------------------------------------------------- approvals


async def test_an_attorney_signs_off_through_the_api(env: dict[str, Any]) -> None:
    http = env["http"]
    attorney = await sign_in(env, "attorney@example.com")
    operator = await sign_in(env, "operator@example.com")
    reviewer = await sign_in(env, "reviewer@example.com")
    case = await start(env, "SYN-00002")
    progress = await until(env, operator, case, lambda p: p["state"] == "awaiting_approval"
                           and p["step"] == "attorney_pre_demand_review")  # fmt: skip

    [item] = (await http.get("/api/v1/approvals", headers=attorney)).json()
    assert item["id"] == progress["pending_approval_id"]
    assert (item["case_number"], item["approver_roles"], item["can_decide"]) == (
        "SYN-00002", ["attorney"], True)  # fmt: skip
    assert (await http.get("/api/v1/approvals", headers=operator)).json()[0]["can_decide"] is False
    detail = (await http.get(f"/api/v1/approvals/{item['id']}", headers=attorney)).json()
    assert len(detail["checklist"]["items"]) == 6
    assert detail["checklist"]["outcome"] == "all_supported"
    assert detail["case"]["current_balance"] == "8120.55"

    for headers in (operator, reviewer):  # the firm rule names attorneys only
        refused = await http.post(f"/api/v1/approvals/{item['id']}/decision", headers=headers,
                                  json={"decision": "approve"})  # fmt: skip
        assert refused.status_code == 422, refused.text
    decided = await http.post(f"/api/v1/approvals/{item['id']}/decision", headers=attorney,
                              json={"decision": "approve", "notes": "Looks right."})  # fmt: skip
    assert decided.status_code == 200 and decided.json()["status"] == "approved"

    await until(env, operator, case, lambda p: p["stage"] == "pre_suit_collection")
    detail = (await http.get(f"/api/v1/cases/{case}", headers=operator)).json()
    steps = [(s["step"], s["outcome"]) for s in detail["plans"][0]["steps"]]
    assert ("generate_notice", "generated") in steps and ("mail_notice", "mailed") in steps
    [document] = detail["documents"]
    assert (document["document_type"], document["mime_type"]) == ("L01", "application/pdf")
    pdf = await http.get(f"/api/v1/documents/{document['id']}/file", headers=operator)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert pdf.headers["cache-control"] == "no-store"
    assert (await http.get(f"/api/v1/documents/{document['id']}/file")).status_code == 401

    runs = (await http.get(f"/api/v1/agent-runs?case_id={case}", headers=operator)).json()
    assert [(r["agent"], r["status"], r["outcome"]) for r in runs] == [
        ("pre_demand_checklist", "completed", "all_supported")]  # fmt: skip
    run = (await http.get(f"/api/v1/agent-runs/{runs[0]['id']}", headers=operator)).json()
    assert run["checklist"]["items"] and run["step"] == "pre_demand_checklist"
    decided_list = (await http.get("/api/v1/approvals?status=approved", headers=operator)).json()
    assert decided_list[0]["reviewer"]["email"] == "attorney@example.com"


# ---------------------------------------------------------------- needs attention


async def test_an_escalated_case_is_listed_and_resumed_by_an_attorney(env: dict[str, Any]) -> None:
    http = env["http"]
    attorney = await sign_in(env, "attorney@example.com")
    operator = await sign_in(env, "operator@example.com")
    # A later intake decision whose numbers do not reconcile -> the notice step escalates.
    target = (await fetch(env, "SELECT id FROM cases WHERE case_number = 'SYN-00004'"))[0]["id"]
    [latest] = await fetch(env, "SELECT payload FROM case_events WHERE case_id = $1 AND "
                                "event_type = 'intake.decision'", target)  # fmt: skip
    payload = json.loads(latest["payload"])
    payload["facts"]["post_charge_off_interest"]["amount"] = "25.00"
    insert = ("INSERT INTO case_events (case_id, event_type, actor_type, payload) "
              "VALUES ($1, 'intake.decision', 'system', $2)")  # fmt: skip
    await fetch(env, insert, target, json.dumps(payload))
    case = await start(env, "SYN-00004")
    progress = await until(env, operator, case, lambda p: p["state"] == "awaiting_approval")
    await http.post(f"/api/v1/approvals/{progress['pending_approval_id']}/decision",
                    headers=attorney, json={"decision": "approve"})  # fmt: skip
    await until(env, operator, case, lambda p: p["state"] == "escalated")

    [item] = (await http.get("/api/v1/attention", headers=operator)).json()
    assert (item["kind"], item["case_number"]) == ("escalation", "SYN-00004")
    assert "does not reconcile" in item["reason"]
    detail = (await http.get(f"/api/v1/cases/{case}", headers=operator)).json()
    assert detail["open_escalation"]["kind"] == "escalation"
    targets = {t["value"] for t in detail["actions"]["resume_targets"]}
    assert "end:closed_returned_to_client" in targets
    listed = (await http.get("/api/v1/cases?needs_attention=true", headers=operator)).json()
    assert [c["case_number"] for c in listed["items"]] == ["SYN-00004"]

    body = {"target": "end:closed_returned_to_client", "notes": "Return to client."}
    refused = await http.post(f"/api/v1/cases/{case}/resume", headers=operator, json=body)
    assert refused.status_code == 422  # operators cannot redirect a case
    accepted = await http.post(f"/api/v1/cases/{case}/resume", headers=attorney, json=body)
    assert accepted.status_code == 202, accepted.text
    async with asyncio.timeout(30):
        while True:
            if (await http.get(f"/api/v1/cases/{case}", headers=operator)).json()["status"] == (
                "closed"
            ):
                break
            await asyncio.sleep(0.2)
    assert (await http.get("/api/v1/attention", headers=operator)).json() == []

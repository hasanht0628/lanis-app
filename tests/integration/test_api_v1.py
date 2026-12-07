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
    # This approval asks for no structured choices; the body still has to reach the workflow.
    extra = await http.post(
        f"/api/v1/approvals/{item['id']}/decision", headers=attorney,
        json={"decision": "approve", "choices": {"response": "L02"}},
    )  # fmt: skip
    assert extra.status_code == 422 and "takes no choices" in extra.text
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
    assert len(decided_list) == 1  # not also matched to the L01 step that names it (D14)
    assert decided_list[0]["reviewer"]["email"] == "attorney@example.com"
    await env["client"].get_workflow_handle(f"lifecycle-{case}").terminate("test done")


# ---------------------------------------------------------------- needs attention


async def test_an_escalated_case_is_listed_and_resumed_by_an_attorney(env: dict[str, Any]) -> None:
    http = env["http"]
    attorney = await sign_in(env, "attorney@example.com")
    operator = await sign_in(env, "operator@example.com")
    # Reported itemization figures that do not reconcile with the current balance -> the case
    # data builder refuses the notice and the lifecycle escalates (never prints a guessed amount).
    await fetch(env, "UPDATE accounts SET extra_data = jsonb_set(extra_data, "
                     "'{itemization,interest}', '\"25.00\"') WHERE id = (SELECT account_id "
                     "FROM cases WHERE case_number = 'SYN-00004')")  # fmt: skip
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


# ---------------------------------------------------------------- document approvals


async def test_a_document_approval_shows_the_exact_pdf_to_approve(env: dict[str, Any]) -> None:
    """Per-document approvals (app/services/document_approvals.py) target the document, not
    the task; the inbox and the case page still find the step and who may decide."""
    from datetime import UTC, datetime

    from app.documents.case_data import build_case_data
    from app.services.documents import generate_case_document

    http = env["http"]
    reviewer = await sign_in(env, "reviewer@example.com")
    operator = await sign_in(env, "operator@example.com")
    target = (await fetch(env, "SELECT id FROM cases WHERE case_number = 'SYN-00001'"))[0]["id"]
    as_of = datetime.now(UTC)  # firm rules apply as in force at this moment
    built = await build_case_data(env["db"], target, "L01", as_of=as_of)
    made = await generate_case_document(
        env["db"], env["settings"], case_id=target, template_key="L01", data=built.data,
        parts=built.parts, as_of=as_of,
    )  # fmt: skip
    [document] = await fetch(env, "SELECT sha256 FROM documents WHERE id = $1", made.document_id)
    # What the document_approval step records (request_document_approval).
    [approval] = await fetch(
        env,
        "INSERT INTO approvals (case_id, approval_type, target_type, target_id, "
        "target_document_id, target_hash, status, request_summary) VALUES ($1, 'document_review', "
        "'document', $2, $2, $3, 'pending', 'Approve the letter') RETURNING id",
        target, made.document_id, document["sha256"],
    )  # fmt: skip
    await fetch(
        env,
        "INSERT INTO agent_tasks (case_id, title, status, input_refs, result_refs) VALUES "
        "($1, 'x/approve_letter: Approve the letter', 'waiting', $2, $3)",
        target,
        json.dumps({"stage": "x", "step": "approve_letter", "kind": "document_approval"}),
        json.dumps({"approval_id": str(approval["id"]), "step": "Approve the letter",
                    "approval_rule": "documents.approval.staff_send"}),
    )  # fmt: skip

    [item] = (await http.get("/api/v1/approvals", headers=reviewer)).json()
    assert (item["kind"], item["title"], item["can_decide"]) == (
        "document", "Approve the letter", True)  # fmt: skip
    assert item["approver_roles"] == ["reviewer", "attorney"]
    assert item["document"]["id"] == str(made.document_id)
    assert item["document_sha256"] == document["sha256"]
    assert (await http.get("/api/v1/approvals", headers=operator)).json()[0]["can_decide"] is False
    detail = (await http.get(f"/api/v1/approvals/{approval['id']}", headers=reviewer)).json()
    assert detail["document"]["document_type"] == "L01" and detail["checklist"] is None
    pdf = await http.get(f"/api/v1/documents/{made.document_id}/file", headers=reviewer)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    case = await http.get(f"/api/v1/cases/{target}", headers=operator)
    assert case.status_code == 200 and case.json()["documents"][0]["status"] == "draft"


# ---------------------------------------------------------------- agent stats


async def test_agent_stats_count_runs_approval_rates_review_time_and_interventions(
    env: dict[str, Any],
) -> None:
    http = env["http"]
    reviewer = await sign_in(env, "reviewer@example.com")
    attorney = await sign_in(env, "attorney@example.com")
    case = await start(env, "SYN-00001")  # flagged at intake: intake review, then pre-demand

    async def decide(headers: dict[str, str], step: str, decision: str, seconds: int) -> None:
        progress = await until(env, headers, case, lambda p: p["state"] == "awaiting_approval"
                               and p["step"] == step)  # fmt: skip
        approval = progress["pending_approval_id"]
        timed = await http.post(f"/api/v1/approvals/{approval}/review-time", headers=headers,
                                json={"active_seconds": seconds})  # fmt: skip
        assert timed.status_code == 204
        body = {"decision": decision, "notes": "Check the balance."}
        done = await http.post(f"/api/v1/approvals/{approval}/decision", headers=headers, json=body)
        assert done.status_code == 200, done.text

    await decide(reviewer, "intake_review", "approve", 40)
    await decide(attorney, "attorney_pre_demand_review", "request_changes", 30)
    await decide(attorney, "attorney_pre_demand_review", "approve", 20)
    await until(env, reviewer, case, lambda p: p["stage"] == "pre_suit_collection")

    stats = (await http.get("/api/v1/stats/agents?days=7", headers=reviewer)).json()
    rates = {a["rule"]: a for a in stats["approvals"]}
    intake, pre_demand = rates["lifecycle.approval.intake_review"], rates[
        "lifecycle.approval.pre_demand"]  # fmt: skip
    assert (intake["decided"], intake["approved"], intake["approval_rate"]) == (1, 1, 1.0)
    assert (pre_demand["decided"], pre_demand["approved"], pre_demand["changes_requested"]) == (
        2, 1, 1)  # fmt: skip
    assert pre_demand["approval_rate"] == 0.5
    assert intake["median_active_review_seconds"] == 40 and pre_demand["reviews_tracked"] == 2
    assert pre_demand["by_workflow_version"][0]["approval_rate"] == 0.5

    [checklist] = [r for r in stats["runs_by_agent"] if r["agent"] == "pre_demand_checklist"]
    assert (checklist["runs"], checklist["completed"], checklist["failed"]) == (2, 2, 0)
    assert checklist["success_rate"] == 1.0
    assert sum(d["completed"] for d in stats["runs_by_day"]) >= 2
    steps = {s["step"]: s for s in stats["steps"]}
    assert steps["pre_demand_checklist"]["runs"] == 2
    assert stats["oversight"]["by_type"]["Changes requested"] == 1
    assert stats["oversight"]["interventions"] == 1 and stats["oversight"]["decisions"] == 3
    assert set(rates) == {"lifecycle.approval.intake_review", "lifecycle.approval.pre_demand"}
    assert stats["cost"]["active_review_seconds"] == 90
    assert stats["cost"]["approval_wait_seconds"] >= 0 and stats["cost"]["money"] is None
    assert stats["waiting"]["approvals"] == 0

    # Only one workflow version ran; asking for another one shows nothing from it.
    other = (await http.get("/api/v1/stats/agents?workflow_version=99", headers=reviewer)).json()
    assert other["approvals"] == [] and other["steps"] == []
    await env["client"].get_workflow_handle(f"lifecycle-{case}").terminate("test done")


async def test_a_dated_event_report_keeps_occurred_on(env: dict[str, Any]) -> None:
    http = env["http"]
    operator = await sign_in(env, "operator@example.com")
    case = await start(env, "SYN-00002")
    await until(env, operator, case, lambda p: p["state"] in ("running", "awaiting_approval"))
    response = await http.post(
        f"/api/v1/cases/{case}/events",
        headers=operator,
        json={
            "event_type": "dispute_received",
            "occurred_on": "2026-11-20",
            "note": "by phone",
            "details": {"channel": "phone", "disputes": ["amount"]},
        },
    )
    assert response.status_code == 202, response.text
    [row] = await fetch(
        env,
        "SELECT payload FROM case_events WHERE case_id = $1 AND event_type = 'dispute_received'",
        case,
    )
    payload = json.loads(row["payload"])
    assert payload["occurred_on"] == "2026-11-20"
    assert payload["details"] == {"channel": "phone", "disputes": ["amount"]}
    await env["client"].get_workflow_handle(f"lifecycle-{case}").terminate("test done")

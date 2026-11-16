"""Assess one case: the agent reads it with tools, recommends ONE action, and (if a firm rule
requires it) the workflow waits for a reviewer's decision.

Usage:  make assess case=SYN-00002      (case number or case UUID; durable - needs `make worker`)
        uv run python scripts/assess_case.py SYN-00002 --direct   (in-process, no Temporal;
                                                                   records the proposal only)
Then:   make approvals / make decide approval=<id> decision=approve reviewer=<email>

Calls the configured LLM (costs money). Local/test only: development uses synthetic data.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

from sqlalchemy import select

from app.agents.case_assessment.contracts import CaseAssessment
from app.core.config import get_settings
from app.core.errors import LanisError
from app.db.models import AgentTask, Approval, Case, CaseEvent
from app.db.session import Database
from app.observability.logging import configure_logging
from app.orchestration.client import connect_temporal
from app.orchestration.starters import start_assessment
from app.services.case_assessment import assess_case
from app.workflows.case_assessment import CaseAssessmentWorkflow


async def resolve_case_id(db: Database, ref: str) -> UUID:
    try:
        return UUID(ref)
    except ValueError:
        pass
    async with db.session() as session:
        case_id = await session.scalar(select(Case.id).where(Case.case_number == ref))
    if case_id is None:
        raise SystemExit(f"No case with number {ref!r}")
    return case_id


def show(a: CaseAssessment, usage: dict[str, int], model: dict[str, str]) -> None:
    print(f"\nSUMMARY  (confidence: {a.confidence})\n  {a.summary}")
    print("\nKEY FACTS")
    for fact in a.key_facts:
        sources = ", ".join(f"{s.table}:{str(s.id)[:8]}" for s in fact.sources)
        print(f"  - {fact.statement}  [{sources}]")
    print("\nMISSING INFORMATION")
    for item in a.missing_information:
        print(f"  - {item.item} - {item.why_it_matters}")
    print("\nDATA-QUALITY ISSUES")
    for issue in a.data_quality_issues:
        print(f"  - {issue.description}")
    print("\nOPEN QUESTIONS")
    for question in a.open_questions:
        print(f"  - {question}")
    print(f"\nRECOMMENDED ACTION: {a.recommended_action}\n  {a.action_reasoning}")
    if a.hold_reason:
        print(f"  hold reason: {a.hold_reason}")
    print(
        f"\nmodel={model.get('model')} effort={model.get('effort')} | "
        f"input={usage.get('input_tokens')} output={usage.get('output_tokens')} tokens, "
        f"{usage.get('requests')} request(s)"
    )


async def show_task(db: Database, task_id: UUID) -> None:
    async with db.session() as session:
        task = await session.get(AgentTask, task_id)
        assert task is not None
        event = await session.get(CaseEvent, UUID(task.input_refs["assessment_event_id"]))
        approval = await session.scalar(select(Approval).where(Approval.target_id == task_id))
    assert event is not None
    show(
        CaseAssessment.model_validate(event.payload["assessment"]),
        event.payload["usage"],
        event.payload["model"],
    )
    if approval is not None and approval.status == "pending":
        print(f"\nAWAITING APPROVAL {approval.id}")
        print(
            f"  make decide approval={approval.id} decision=approve|reject|request_changes "
            'reviewer=attorney@example.com notes="..."'
        )
    else:
        print(f"\nTask {task.status}: {task.result_refs.get('detail', '')}")


async def durable(db: Database, case_id: UUID) -> int:
    settings = get_settings()
    client = await connect_temporal(settings.temporal)
    handle = await start_assessment(client, settings.temporal, case_id=case_id)
    print(f"started {handle.id} (needs a running worker: `make worker`)")
    while True:
        progress = await handle.query(CaseAssessmentWorkflow.progress)
        if progress.stage in ("awaiting_approval", "done") and progress.task_id is not None:
            break
        await asyncio.sleep(1)
    await show_task(db, progress.task_id)
    return 0


async def main(ref: str, use_direct: bool) -> int:
    settings = get_settings()
    configure_logging(settings.logging)
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        case_id = await resolve_case_id(db, ref)
        try:
            if not use_direct:
                return await durable(db, case_id)
            result = await assess_case(db, case_id, llm=settings.llm)
            assert result.proposal is not None
            await show_task(db, result.proposal.task_id)
            print("(direct mode: nothing waits for the approval - use the durable mode for that)")
            return 0
        except LanisError as exc:
            print(f"\nAssessment failed: {exc}", file=sys.stderr)
            return 1
    finally:
        await db.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("case", help="case number (e.g. SYN-00002) or case id")
    parser.add_argument("--direct", action="store_true", help="run in-process, without Temporal")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.case, args.direct)))

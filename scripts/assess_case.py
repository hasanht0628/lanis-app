"""Assess one case with the Case Assessment Agent and print the result.

Usage:  make assess case=SYN-00002      (case number or case UUID)

Calls the configured LLM (LLM_PROVIDER / LLM_MODEL / LLM_EFFORT, ANTHROPIC_API_KEY) - this costs
money. The assessment is saved as a `case_assessment.completed` case event.
Local/test only: development uses synthetic data.
"""

from __future__ import annotations

import asyncio
import sys
from uuid import UUID

from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import LanisError
from app.db.models import Case
from app.db.session import Database
from app.observability.logging import configure_logging
from app.services.case_assessment import AssessmentResult, assess_case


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


def show(result: AssessmentResult) -> None:
    a = result.assessment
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
    print("\nSUGGESTED NEXT STEPS  (all require attorney review)")
    for step in a.suggested_next_steps:
        print(f"  - {step.action} - {step.rationale}")
    print("\nOPEN QUESTIONS")
    for question in a.open_questions:
        print(f"  - {question}")
    u, m = result.usage, result.model
    print(
        f"\nmodel={m['model']} effort={m['effort']} | input={u['input_tokens']} "
        f"output={u['output_tokens']} tokens, {u['requests']} request(s)"
        f"\nsaved: case_events {result.case_event_id} (execution {result.execution_id})"
    )


async def main(ref: str) -> int:
    settings = get_settings()
    configure_logging(settings.logging)
    if not settings.is_local:
        print("Refusing to run: local/test environments only.", file=sys.stderr)
        return 1
    db = Database(settings.database)
    try:
        case_id = await resolve_case_id(db, ref)
        try:
            result = await assess_case(db, case_id, llm=settings.llm)
        except LanisError as exc:
            print(f"\nAssessment failed: {exc}", file=sys.stderr)
            return 1
        show(result)
        return 0
    finally:
        await db.dispose()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: assess_case.py <case number or case id>", file=sys.stderr)
        sys.exit(2)
    sys.exit(asyncio.run(main(sys.argv[1])))

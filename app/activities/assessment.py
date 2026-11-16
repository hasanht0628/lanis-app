"""Case assessment activities: thin wrappers over app/services/case_assessment.py (idempotent)."""

from __future__ import annotations

from temporalio import activity

from app.core.config import Settings
from app.db.session import Database
from app.services import case_assessment as service
from app.workflows.contracts.assessment import (
    ActionOutcome,
    DecisionInput,
    DecisionRecorded,
    PrepareAssessmentInput,
    PreparedAssessment,
    ProposalResult,
    RecordFailureInput,
    RecordProposalInput,
    TaskInput,
)


class AssessmentActivities:
    def __init__(self, db: Database, settings: Settings) -> None:
        self._db = db
        self._settings = settings

    @activity.defn(name="assessment.prepare")
    async def prepare(self, params: PrepareAssessmentInput) -> PreparedAssessment:
        info = activity.info()
        return await service.prepare_assessment(
            self._db,
            params.case_id,
            params.execution_id,
            llm=self._settings.llm,
            durable=True,
            workflow_id=info.workflow_id,
            run_id=info.workflow_run_id,
        )

    @activity.defn(name="assessment.record_proposal")
    async def record_proposal(self, params: RecordProposalInput) -> ProposalResult:
        return await service.record_proposal(
            self._db,
            params.prepared,
            params.assessment,
            params.usage,
            revision_of_task_id=params.revision_of_task_id,
        )

    @activity.defn(name="assessment.record_failure")
    async def record_failure(self, params: RecordFailureInput) -> None:
        await service.record_failure(self._db, params.prepared, params.error_code)

    @activity.defn(name="assessment.record_decision")
    async def record_decision(self, params: DecisionInput) -> DecisionRecorded:
        return await service.record_decision(self._db, params)

    @activity.defn(name="assessment.execute_action")
    async def execute_action(self, params: TaskInput) -> ActionOutcome:
        return await service.execute_action(self._db, params.task_id, params.approval_id)

    @activity.defn(name="assessment.close_task")
    async def close_task(self, params: TaskInput) -> ActionOutcome:
        return await service.close_task(self._db, params.task_id, params.approval_id)

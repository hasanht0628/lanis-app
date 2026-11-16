"""Case assessment activities: thin wrappers over app/services/case_assessment.py (idempotent)."""

from __future__ import annotations

from uuid import UUID

from temporalio import activity

from app.core.config import Settings
from app.db.session import Database
from app.services import case_assessment as service
from app.workflows.contracts.assessment import (
    PrepareAssessmentInput,
    PreparedAssessment,
    RecordFailureInput,
    RecordSuccessInput,
)


class AssessmentActivities:
    def __init__(self, db: Database, settings: Settings) -> None:
        self._db = db
        self._settings = settings

    @activity.defn(name="assessment.prepare")
    async def prepare(self, params: PrepareAssessmentInput) -> PreparedAssessment:
        return await service.prepare_assessment(
            self._db, params.case_id, params.execution_id, llm=self._settings.llm, durable=True
        )

    @activity.defn(name="assessment.record_success")
    async def record_success(self, params: RecordSuccessInput) -> UUID:
        return await service.record_success(
            self._db, params.prepared, params.assessment, params.usage
        )

    @activity.defn(name="assessment.record_failure")
    async def record_failure(self, params: RecordFailureInput) -> None:
        await service.record_failure(self._db, params.prepared, params.error_code)

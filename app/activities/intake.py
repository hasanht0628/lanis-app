"""Intake activities: thin wrappers over app/services/intake.py (each step is idempotent).

Activities run at least once (Temporal semantics); the service steps are written so repeating them
is safe. Permanent errors (NotFoundError, ConfigurationError...) are made non-retryable by the
worker's ErrorClassificationInterceptor.
"""

from __future__ import annotations

from pathlib import Path

from temporalio import activity

from app.core.config import Settings
from app.db.session import Database
from app.services import intake as service
from app.workflows.contracts.intake import (
    BatchInfo,
    BatchSummary,
    CaseResult,
    CompleteBatchInput,
    DecideInput,
    ListPlacementsInput,
    LoadNotesInput,
    PlacementNotes,
    PreparedExtraction,
    RegisterBatchInput,
    StartExtractionInput,
)


class IntakeActivities:
    def __init__(self, db: Database, settings: Settings) -> None:
        self._db = db
        self._settings = settings

    @property
    def _pii_key(self) -> str | None:
        key = self._settings.pii_encryption_key
        return key.get_secret_value() if key else None

    @activity.defn(name="intake.register_batch")
    async def register_batch(self, params: RegisterBatchInput) -> BatchInfo:
        return await service.register_batch(
            self._db,
            client_code=params.client_code,
            path=Path(params.file_path),
            batch_id=params.batch_id,
            pii_key=self._pii_key,
        )

    @activity.defn(name="intake.list_placements")
    async def list_placements(self, params: ListPlacementsInput) -> list[str]:
        return await service.list_placements(self._db, params.batch_id, params.offset, params.limit)

    @activity.defn(name="intake.load_notes")
    async def load_notes(self, params: LoadNotesInput) -> PlacementNotes:
        return await service.load_notes(self._db, params.batch_id, params.case_id)

    @activity.defn(name="intake.start_extraction")
    async def start_extraction(self, params: StartExtractionInput) -> PreparedExtraction:
        return await service.start_extraction(
            self._db,
            params.anchor_record_id,
            params.execution_id,
            llm=self._settings.llm,
            durable=True,
        )

    @activity.defn(name="intake.decide_placement")
    async def decide_placement(self, params: DecideInput) -> CaseResult:
        return await service.decide_placement(
            self._db,
            batch_id=params.batch_id,
            case_id=params.case_id,
            facts=params.facts,
            error_code=params.error_code,
            execution_id=params.execution_id,
            usage=params.usage,
            llm=self._settings.llm,
            pii_key=self._pii_key,
        )

    @activity.defn(name="intake.complete_batch")
    async def complete_batch(self, params: CompleteBatchInput) -> BatchSummary:
        return await service.complete_batch(self._db, params.batch_id, params.usage)

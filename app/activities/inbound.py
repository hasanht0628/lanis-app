"""Inbound document activities: thin wrappers over app/services/inbound.py (all idempotent).
The ones that report to a case's lifecycle use the worker's own Temporal client."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from temporalio import activity

from app.core.config import Settings
from app.db.session import Database
from app.services import inbound
from app.workflows.contracts.inbound import (
    DecideActivityInput,
    PreparedInbound,
    PrepareInboundInput,
    ProcessedItem,
    ProcessInput,
)


class InboundActivities:
    def __init__(self, db: Database, settings: Settings) -> None:
        self._db = db
        self._settings = settings

    @activity.defn(name="inbound.extract_text")
    async def extract_text(self, item_id: UUID) -> bool:
        return await inbound.extract_text(self._db, self._settings, item_id)

    @activity.defn(name="inbound.prepare_agent")
    async def prepare_agent(self, params: PrepareInboundInput) -> PreparedInbound:
        prepared = await inbound.prepare_agent(
            self._db, self._settings, params.item_id, params.execution_id,
            llm=self._settings.llm, temporal_workflow_id=activity.info().workflow_id,
        )  # fmt: skip
        return PreparedInbound(**prepared.__dict__)

    @activity.defn(name="inbound.process_extraction")
    async def process_extraction(self, params: ProcessInput) -> ProcessedItem:
        done = await inbound.process_extraction(
            self._db, self._settings, params.item_id, params.execution_id, params.output,
            params.error_code, params.usage,
        )  # fmt: skip
        return ProcessedItem(proposal=done.proposal, due_at=done.due_at, task_id=done.task_id)

    @activity.defn(name="inbound.report_protective")
    async def report_protective(self, item_id: UUID) -> list[dict[str, Any]]:
        return await inbound.report_protective(self._db, activity.client(), item_id)

    @activity.defn(name="inbound.escalate_overdue")
    async def escalate_overdue(self, item_id: UUID) -> None:
        await inbound.escalate_overdue(self._db, item_id)

    @activity.defn(name="inbound.decide")
    async def decide(self, params: DecideActivityInput) -> dict[str, Any]:
        d = params.decision
        return await inbound.decide(
            self._db,
            self._settings,
            activity.client(),
            params.item_id,
            inbound.Decision(
                action=d.action, user_id=d.user_id, document_type=d.document_type,
                case_number=d.case_number, fields=d.fields, events=d.events,
                occurred_on=d.occurred_on, kind=d.kind, reason=d.reason,
            ),
        )  # fmt: skip

    def all(self) -> list[object]:
        return [
            self.extract_text,
            self.prepare_agent,
            self.process_extraction,
            self.report_protective,
            self.escalate_overdue,
            self.decide,
        ]

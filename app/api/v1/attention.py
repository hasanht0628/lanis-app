"""Needs attention: escalated cases and failed agent runs."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import PrincipalDep, SessionDep
from app.queries.attention import AttentionItem, list_attention

router = APIRouter(tags=["attention"])


@router.get("/attention", response_model=list[AttentionItem])
async def attention(_: PrincipalDep, session: SessionDep) -> list[AttentionItem]:
    return await list_attention(session)

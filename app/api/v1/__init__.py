"""Staff API, version 1 (`/api/v1`). Every route except sign-in needs a signed-in staff member.

Routes are thin: reads come from `app/queries`, actions go through `app/services` (workflow
updates), so the API follows exactly the rules the workflows and the database enforce.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import agents, approvals, attention, auth, cases, documents, lookups, stats

router = APIRouter(prefix="/api/v1")
for module in (auth, lookups, approvals, cases, agents, attention, documents, stats):
    router.include_router(module.router)

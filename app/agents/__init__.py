"""AI agents (PydanticAI).

Agents only reason over data handed to them; they never write to the database. Services in
app/services/ load data, run agents, validate output and persist results.
"""

import os

# PydanticAI prints an observability banner on first use; tracing comes with Langfuse (Phase 6).
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

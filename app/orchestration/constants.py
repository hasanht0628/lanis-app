"""Stable workflow ID formats.

Workflow IDs are business keys: starting a workflow with an ID that is already running is
rejected by Temporal, which gives us de-duplication for free (e.g. one assessment per case).
Never put PII in a workflow ID - it is visible in the Temporal UI and history.
"""

from uuid import UUID


class WorkflowIds:
    @staticmethod
    def hello(run_key: UUID) -> str:
        return f"hello-{run_key}"

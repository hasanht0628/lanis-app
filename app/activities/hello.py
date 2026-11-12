"""Phase 1 diagnostic activity."""

import structlog
from temporalio import activity

from app.core.errors import PermanentBusinessError, TransientError
from app.workflows.contracts.hello import Greeting, GreetingRequest

log = structlog.get_logger(__name__)


@activity.defn(name="hello.compose_greeting")
async def compose_greeting(request: GreetingRequest) -> Greeting:
    attempt = activity.info().attempt
    name = request.name.strip()

    if not name:
        # Retrying cannot fix bad input -> fails immediately (see orchestration/interceptors.py)
        raise PermanentBusinessError("Greeting name is blank")

    if attempt <= request.fail_first_attempts:
        log.warning("hello.simulated_transient_failure", attempt=attempt)
        raise TransientError(f"Simulated transient failure on attempt {attempt}")

    log.info("hello.greeting_composed", attempt=attempt)
    return Greeting(message=f"Hello, {name}!", attempt=attempt)

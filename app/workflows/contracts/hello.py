"""Payloads for the Phase 1 diagnostic workflow (no business data)."""

from pydantic import BaseModel, Field

GREETING_MAX_ATTEMPTS = 5


class HelloInput(BaseModel):
    name: str = Field(min_length=1, max_length=100, examples=["Lanis"])
    wait_seconds: int = Field(
        default=10,
        ge=0,
        le=3600,
        description="Length of the durable timer. Stop the worker during it to test recovery.",
    )
    fail_first_attempts: int = Field(
        default=0,
        ge=0,
        le=GREETING_MAX_ATTEMPTS - 1,
        description="How many times the activity fails with a transient error before succeeding.",
    )


class HelloResult(BaseModel):
    message: str
    greeting_attempts: int
    waited_seconds: int


class GreetingRequest(BaseModel):
    name: str
    fail_first_attempts: int = 0


class Greeting(BaseModel):
    message: str
    attempt: int

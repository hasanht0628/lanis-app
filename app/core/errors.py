"""Application error types.

The split between transient and permanent errors drives retry behaviour everywhere:

* `TransientError` - retrying may succeed (network blip, throttling, DB failover).
  Temporal activities raising it are retried according to their retry policy.
* `PermanentBusinessError` - retrying cannot help (invalid input, rule violation, missing record).
  Activities raising it fail immediately; see app/orchestration/interceptors.py.

Error messages end up in Temporal workflow history and API responses.
NEVER put consumer PII (names, SSNs, addresses, balances) in an error message - use IDs.
"""


class LanisError(Exception):
    """Base class for all application errors."""


class TransientError(LanisError):
    """A temporary failure; the same operation may succeed if retried."""


class PermanentBusinessError(LanisError):
    """A failure that retrying cannot fix."""


class NotFoundError(PermanentBusinessError):
    """A requested record does not exist (or is not visible to the caller)."""


class ConflictError(PermanentBusinessError):
    """The request conflicts with the current state (e.g. the same work is already running)."""


class PermissionDeniedError(PermanentBusinessError):
    """The caller is authenticated but not allowed to perform this action."""


class ConfigurationError(LanisError):
    """The application is misconfigured (e.g. a missing API key). Fix the config, don't retry."""

"""Temporal activities - all side effects live here (database, LLM, network).

Activities may be retried, so they must be idempotent: running one twice must not
duplicate an external effect (letter, filing, payment). Use stable idempotency keys.
"""

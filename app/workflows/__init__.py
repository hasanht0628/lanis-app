"""Temporal workflows - DETERMINISTIC code only.

Rules for everything in this package:
* No I/O: no database, HTTP, LLM calls, file access, or reading env/config. Use activities.
* No `datetime.now()`, `random`, `uuid4()`: use `workflow.now()`, `workflow.random()`,
  `workflow.uuid4()`.
* Only IDs in payloads (case_id, approval_id...), never consumer PII or documents.
* Changing logic of a workflow that has running executions needs `workflow.patched()`.
"""

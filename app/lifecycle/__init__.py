"""Case lifecycle: versioned workflow definitions (data) executed by one generic Temporal workflow.

* definition.py - the definition format (Pydantic) + static validation
* catalog.py    - what the engine can run: checks, integrations, agents, actions, templates and
                  the outcomes each one can return (a definition must map every outcome)
* repository.py - loading / versioning definitions in `workflow_definitions`
"""

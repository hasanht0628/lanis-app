"""The workflow definition format (authored in workflow_definitions/*.yaml) and its validation.

A definition is a state machine:
* stages, in order; each stage is a list of steps
* a step has ONE kind (check / integration / agent / approval / document / document_approval /
  action / wait), the
  capabilities it uses (checked against active holds before it runs) and an `outcomes` map:
  outcome -> transition
* transitions (strings, easy to edit):
    next            the next step of the same stage
    step:<id>       another step of the same stage
    stage:<key>     the first step of another stage
    hold:<type>     open a hold of that type, then follow the hold's `on_open` (or `next`)
    hold:<type> then <transition>
                    same, but continue with <transition> when the hold does not route the case
    end:<ending>    finish the lifecycle (endings say what happens to the case)
    escalate        stop and ask a person (they choose where the case continues)
* holds: types that can be opened at any stage, what they block and who may release them
* events: things reported from outside (mail, calls...) at any stage, and the hold they open

Static validation proves that every referenced block exists, every possible outcome of every step
is mapped, every target exists and every stage can be reached - before a definition is loaded.
Pure (no I/O): also imported by workflow code.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.lifecycle.catalog import (
    CASE_END_STATUSES,
    CHOICE_SPECS,
    DOCUMENT_RELEASE_OPERATIONS,
    ELAPSED,
    MULTI_DOCUMENT_OPERATIONS,
    STEP_KINDS,
    SYSTEM_FAILURE,
    TEMPLATES,
    outcomes_for,
)

VALID_ROLES = ("firm_admin", "attorney", "reviewer", "operator", "client_viewer")


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Step(_Spec):
    id: str
    kind: Literal[
        "check",
        "integration",
        "agent",
        "approval",
        "document",
        "document_approval",
        "action",
        "wait",
        "await",
    ]
    title: str
    capabilities: list[str] = Field(default_factory=list)
    # Exactly the field(s) of the step's kind:
    check: str | None = None
    provider: str | None = None
    operation: str | None = None
    agent: str | None = None
    approval_rule: str | None = None  # policy_rules key: approver roles + approval type
    template: str | None = None
    # document step choosing its template at run time (D46): the allowed templates, and the
    # earlier steps whose result names the choice (`choices.response` or `template`), first wins
    templates: list[str] | None = None
    template_from: list[str] | None = None
    # approval step with structured choices (D45): the name of a choice spec in the catalog
    choices: str | None = None
    # document_approval: the document step whose output it approves
    document_step: str | None = None
    action: str | None = None
    wait_rule: str | None = None  # policy_rules key: how long to wait, from which event
    deadline_rule: str | None = None  # await: how long, counted from which event, how
    events: list[str] | None = None  # await: the events that end the wait (first one wins)
    params: dict[str, Any] = Field(default_factory=dict)
    outcomes: dict[str, str]
    max_visits: int = Field(default=3, ge=1)  # loop guard: more visits -> escalate

    @property
    def ref(self) -> str | tuple[str, str] | None:
        if self.kind == "integration":
            return (self.provider or "", self.operation or "")
        return {
            "check": self.check,
            "agent": self.agent,
            "approval": self.approval_rule,
            "document": self.template,
            "document_approval": self.document_step,
            "action": self.action,
            "wait": self.wait_rule,
            "await": self.deadline_rule,
        }[self.kind]


class Stage(_Spec):
    key: str
    title: str
    steps: list[Step] = Field(min_length=1)


class HoldType(_Spec):
    title: str
    restricts: list[str] = Field(min_length=1)
    release_roles: list[str] = Field(default_factory=list)  # empty: cannot be released
    on_open: str | None = None  # transition when the hold opens; None: carry on (`next`)
    # True: the on_open stage is a side stage that ends with `return` - back to the step the
    # hold interrupted, which runs again (D43). Only verified reports route the case (D44).
    returns: bool = False


class Ending(_Spec):
    title: str
    case_status: str
    closure_reason: str | None = None


class DetailField(_Spec):
    """One structured field of an event report (D-disputes: how it came in, what is disputed)."""

    one_of: list[str] | None = None  # exactly one of these values
    any_of: list[str] | None = None  # one or more of these values
    text: bool = False  # free text
    required: bool = False

    def check(self, name: str, value: Any, *, partial: bool = False) -> str | None:
        """A problem with a reported value, or None. `partial`: required values may be absent
        (an unverified agent report resolves nothing; the person verifying completes it)."""
        if value in (None, "", []):
            return f"{name} is required" if self.required and not partial else None
        if self.one_of is not None and value not in self.one_of:
            return f"{name} must be one of {self.one_of}"
        if self.any_of is not None and (
            not isinstance(value, list) or any(v not in self.any_of for v in value)
        ):
            return f"{name} must be a list of {self.any_of}"
        if self.text and not isinstance(value, str):
            return f"{name} must be text"
        return None


# Who may report an event when a stored definition does not say (decision D36).
DEFAULT_REPORTER_ROLES = ("operator", "reviewer", "attorney", "firm_admin")


class ExternalEvent(_Spec):
    """Something reported about a case. It can open a hold, resolve an await step, or both."""

    title: str
    hold: str | None = None
    reported_by: list[str] = Field(default_factory=lambda: list(DEFAULT_REPORTER_ROLES))
    needs_verification: bool = False  # agent / vendor reports resolve nothing until verified
    dated: bool = False  # the report must give occurred_on (required to resolve an await)
    details: dict[str, DetailField] = Field(default_factory=dict)  # structured report fields
    # A court event: also a court_activities row linked to the case's lawsuit (docs/litigation.md)
    court: bool = False

    def detail_problems(self, values: dict[str, Any], *, partial: bool = False) -> list[str]:
        problems = [f"unknown detail {k!r}" for k in values if k not in self.details]
        for name, spec in self.details.items():
            problem = spec.check(name, values.get(name), partial=partial)
            if problem:
                problems.append(problem)
        return problems


class BackgroundDeadline(_Spec):
    """A deadline that runs beside the main path (docs/litigation.md c): opened by a verified
    `started_by` event, closed by any `closed_by` event; if it runs out first, `on_elapsed`
    (`escalate`, or `hold:<type>`, which may route the case like any hold)."""

    title: str
    started_by: str
    deadline_rule: str
    closed_by: list[str] = Field(min_length=1)
    on_elapsed: str = "escalate"


class WorkflowSpec(_Spec):
    workflow_key: str
    title: str
    description: str | None = None
    client_code: str | None = None  # set: only this client's cases may use it
    start_stage: str
    stages: list[Stage] = Field(min_length=1)
    holds: dict[str, HoldType] = Field(default_factory=dict)
    events: dict[str, ExternalEvent] = Field(default_factory=dict)
    endings: dict[str, Ending] = Field(min_length=1)
    background: dict[str, BackgroundDeadline] = Field(default_factory=dict)
    # Who may release holds the definition does not describe (e.g. holds created at intake).
    default_release_roles: list[str] = Field(default_factory=lambda: ["attorney"])

    # ------------------------------------------------------------ navigation

    def stage(self, key: str) -> Stage:
        for stage in self.stages:
            if stage.key == key:
                return stage
        raise KeyError(f"No stage {key!r}")

    def step(self, stage_key: str, step_id: str) -> Step:
        for step in self.stage(stage_key).steps:
            if step.id == step_id:
                return step
        raise KeyError(f"No step {step_id!r} in stage {stage_key!r}")

    def next_step(self, stage_key: str, step_id: str) -> Step | None:
        steps = self.stage(stage_key).steps
        index = [s.id for s in steps].index(step_id)
        return steps[index + 1] if index + 1 < len(steps) else None

    def release_roles(self, hold_type: str) -> list[str]:
        hold = self.holds.get(hold_type)
        return list(hold.release_roles) if hold else list(self.default_release_roles)


# ---------------------------------------------------------------- transitions


@dataclass(frozen=True)
class Target:
    """A parsed transition."""

    kind: Literal["step", "stage", "hold", "end", "escalate", "return"]
    stage: str | None = None
    step: str | None = None
    name: str | None = None  # hold type / ending
    then: str | None = None  # hold: where to continue if the hold does not route the case


def parse_transition(text: str, spec: WorkflowSpec, stage_key: str, step_id: str | None) -> Target:
    """Resolve a transition string at (stage, step). Raises ValueError if it is invalid."""
    text = text.strip()
    if text.startswith("hold:") and " then " in text:
        hold_text, _, then = text.partition(" then ")
        hold = parse_transition(hold_text, spec, stage_key, step_id)
        follow = parse_transition(then, spec, stage_key, step_id)  # validates it
        if follow.kind == "hold":
            raise ValueError("`then` cannot open another hold")
        return Target("hold", stage=stage_key, step=step_id, name=hold.name, then=then.strip())
    if text == "escalate":
        return Target("escalate")
    if text == "return":  # back to where a returning hold interrupted the case
        return Target("return")
    if text == "next":
        if step_id is None:
            raise ValueError("`next` is not allowed here")
        following = spec.next_step(stage_key, step_id)
        if following is None:
            raise ValueError(f"`next` after the last step of stage {stage_key!r}")
        return Target("step", stage=stage_key, step=following.id)
    kind, _, name = text.partition(":")
    if not name:
        raise ValueError(f"Unknown transition {text!r}")
    if kind == "step":
        spec.step(stage_key, name)  # KeyError if missing
        return Target("step", stage=stage_key, step=name)
    if kind == "stage":
        first = spec.stage(name).steps[0]
        return Target("step", stage=name, step=first.id)
    if kind == "hold":
        if name not in spec.holds:
            raise ValueError(f"Unknown hold type {name!r}")
        return Target("hold", stage=stage_key, step=step_id, name=name)
    if kind == "end":
        if name not in spec.endings:
            raise ValueError(f"Unknown ending {name!r}")
        return Target("end", name=name)
    raise ValueError(f"Unknown transition {text!r}")


def after_hold(spec: WorkflowSpec, hold: Target) -> Target:
    """Where a case goes once a `hold:<type>` transition has opened the hold."""
    assert hold.kind == "hold" and hold.name is not None and hold.stage is not None
    on_open = spec.holds[hold.name].on_open
    if on_open is not None:  # a routing hold always wins
        return parse_transition(on_open, spec, hold.stage, None)
    if hold.then is not None:
        return parse_transition(hold.then, spec, hold.stage, hold.step)
    return parse_transition("next", spec, hold.stage, hold.step)


# ---------------------------------------------------------------- validation


class DeadlineRule(Protocol):
    """The parts of a firm rule an await step's deadline rule must have."""

    enforcement_type: str
    parameters: Mapping[str, Any]


def validate_definition(
    spec: WorkflowSpec,
    *,
    rule_keys: set[str] | None = None,
    required_holds: set[str] | None = None,
    rules: Mapping[str, DeadlineRule] | None = None,
) -> list[str]:
    """Every problem found (empty list: valid).

    `rule_keys`: policy rules in force, if known. `rules`: those rules, when their parameters are
    known, so an await's deadline rule can be checked to actually be one. `required_holds`: hold
    types other parts of the system open (e.g. intake rules' `hold`), which this definition must
    therefore define.
    """
    problems: list[str] = []
    for hold_type in sorted((required_holds or set()) - set(spec.holds)):
        problems.append(f"hold type {hold_type!r} is used by a firm rule but not defined here")
    stage_keys = [s.key for s in spec.stages]
    if len(stage_keys) != len(set(stage_keys)):
        problems.append("duplicate stage key")
    if spec.start_stage not in stage_keys:
        problems.append(f"start_stage {spec.start_stage!r} is not a stage")

    for role_list, where in [(spec.default_release_roles, "default_release_roles")] + [
        (h.release_roles, f"hold {k}") for k, h in spec.holds.items()
    ]:
        for role in role_list:
            if role not in VALID_ROLES:
                problems.append(f"{where}: unknown role {role!r}")

    for name, ending in spec.endings.items():
        if ending.case_status not in CASE_END_STATUSES:
            problems.append(f"ending {name}: case_status must be one of {CASE_END_STATUSES}")
        if ending.case_status == "closed" and not ending.closure_reason:
            problems.append(f"ending {name}: a closing ending needs closure_reason")

    for name, event in spec.events.items():
        if event.hold is not None and event.hold not in spec.holds:
            problems.append(f"event {name}: unknown hold {event.hold!r}")
        if not event.reported_by:
            problems.append(f"event {name}: no role may report it (reported_by is empty)")
        for role in event.reported_by:
            if role not in VALID_ROLES:
                problems.append(f"event {name}: unknown role {role!r} in reported_by")

    for name, clock in spec.background.items():
        where = f"background {name}"
        for event_name in (clock.started_by, *clock.closed_by):
            if event_name not in spec.events:
                problems.append(f"{where}: unknown event {event_name!r}")
        if clock.started_by in spec.events and not spec.events[clock.started_by].dated:
            problems.append(f"{where}: started_by {clock.started_by!r} must be a dated event")
        if clock.started_by in clock.closed_by:
            problems.append(f"{where}: started_by cannot also close it")
        if rule_keys is not None and clock.deadline_rule not in rule_keys:
            problems.append(f"{where}: rule {clock.deadline_rule!r} is not in force")
        hold_name = clock.on_elapsed.removeprefix("hold:")
        if clock.on_elapsed != "escalate" and (
            not clock.on_elapsed.startswith("hold:") or hold_name not in spec.holds
        ):
            problems.append(f"{where}: on_elapsed must be escalate or hold:<a defined hold>")
    started = [c.started_by for c in spec.background.values()]
    if len(started) != len(set(started)):
        problems.append("two background deadlines start on the same event")

    returning = {
        hold.on_open.removeprefix("stage:")
        for hold in spec.holds.values()
        if hold.returns and hold.on_open and hold.on_open.startswith("stage:")
    }
    for name, hold in spec.holds.items():
        if hold.returns and not (hold.on_open or "").startswith("stage:"):
            problems.append(f"hold {name}: returns needs on_open stage:<side stage>")
    for stage in spec.stages:
        for step in stage.steps:
            for outcome, transition in step.outcomes.items():
                if transition.strip() == "return" and stage.key not in returning:
                    problems.append(
                        f"{stage.key}/{step.id}: outcome {outcome}: `return` only ends a side "
                        "stage that a returning hold routes to"
                    )
    for name, hold in spec.holds.items():
        if hold.on_open is not None:
            if hold.on_open.strip() == "next" or hold.on_open.startswith(("step:", "hold:")):
                problems.append(f"hold {name}: on_open must be stage:/end:/escalate")
            else:
                try:
                    parse_transition(hold.on_open, spec, spec.stages[0].key, None)
                except (ValueError, KeyError) as exc:
                    problems.append(f"hold {name}: on_open {exc}")

    for stage in spec.stages:
        ids = [s.id for s in stage.steps]
        if len(ids) != len(set(ids)):
            problems.append(f"stage {stage.key}: duplicate step id")
        for step in stage.steps:
            problems += _validate_step(spec, stage, step, rule_keys, rules)
        problems += _validate_document_flow(stage)

    if not problems:
        problems += _unreachable(spec)
    return problems


_KIND_FIELD = {
    "check": ("check",),
    "integration": ("provider", "operation"),
    "agent": ("agent",),
    "approval": ("approval_rule",),
    "document": ("template",),  # or templates + template_from (D46), checked below
    "document_approval": ("document_step",),
    "action": ("action",),
    "wait": ("wait_rule",),
    "await": ("deadline_rule", "events"),
}
_ALL_KIND_FIELDS = {f for fields in _KIND_FIELD.values() for f in fields} | {
    "templates",
    "template_from",
}


def _deadline_rule_problems(where: str, ref: str, rule: DeadlineRule) -> list[str]:
    """An await's rule must be a deadline counted from an event, through the end of the due date."""
    params = rule.parameters or {}
    found: list[str] = []
    if rule.enforcement_type != "deadline_check":
        found.append(f"{where}: rule {ref!r} is not a deadline rule")
    if not params.get("from_event"):
        found.append(f"{where}: rule {ref!r} has no from_event")
    count = params.get("count")
    if not isinstance(count, list) or not count:
        found.append(f"{where}: rule {ref!r} has no count")
    if params.get("takes_effect") != "end_of_day":
        found.append(f"{where}: rule {ref!r} must run out at the end of the due date")
    return found


def _validate_step(
    spec: WorkflowSpec,
    stage: Stage,
    step: Step,
    rule_keys: set[str] | None,
    rules: Mapping[str, DeadlineRule] | None = None,
) -> list[str]:
    where = f"{stage.key}/{step.id}"
    problems: list[str] = []
    assert step.kind in STEP_KINDS
    wanted = set(_KIND_FIELD[step.kind])
    if step.kind == "document" and step.templates is not None:
        wanted = {"templates", "template_from"}  # chosen at run time instead of `template`
    if step.choices is not None and step.kind != "approval":
        problems.append(f"{where}: `choices` belongs on an approval step")
    for field_name in _ALL_KIND_FIELDS:
        present = getattr(step, field_name) is not None
        if field_name in wanted and not present:
            problems.append(f"{where}: a {step.kind} step needs `{field_name}`")
        if field_name not in wanted and present:
            problems.append(f"{where}: `{field_name}` does not belong on a {step.kind} step")
    if problems:
        return problems

    if step.kind == "await":
        events = step.events or []
        if not events:
            return [f"{where}: an await step needs at least one event"]
        for name in events:
            if name not in spec.events:
                problems.append(f"{where}: unknown event {name!r}")
            elif not spec.events[name].dated:
                problems.append(f"{where}: event {name!r} must be dated to resolve an await")
        if ELAPSED in events or len(set(events)) != len(events):
            problems.append(f"{where}: events must be distinct and not named {ELAPSED!r}")
        possible: tuple[str, ...] | None = (*events, ELAPSED)
    elif step.kind == "document" and step.templates is not None:
        earlier = [s.id for s in stage.steps[: [s.id for s in stage.steps].index(step.id)]]
        for key in step.templates:
            if key not in TEMPLATES:
                problems.append(f"{where}: unknown template {key!r}")
        if not step.templates:
            problems.append(f"{where}: `templates` is empty")
        for source in step.template_from or []:
            if source not in earlier:
                problems.append(f"{where}: template_from {source!r} is not an earlier step")
        if not step.template_from:
            problems.append(f"{where}: `template_from` is empty")
        possible = ("generated",)
    else:
        possible = outcomes_for(step.kind, step.ref)
    if step.choices is not None and step.choices not in CHOICE_SPECS:
        problems.append(f"{where}: unknown choices {step.choices!r}")
    if possible is None:
        return [f"{where}: unknown {step.kind} {step.ref!r}"]
    timed = step.kind in ("approval", "wait", "await")
    if timed and rule_keys is not None and step.ref not in rule_keys:
        problems.append(f"{where}: rule {step.ref!r} is not in force")
    if step.kind == "await" and rules is not None and isinstance(step.ref, str):
        shape = rules.get(step.ref)
        if shape is not None:
            problems.extend(_deadline_rule_problems(where, step.ref, shape))
    if step.kind == "agent" and not step.params.get("checklist"):
        problems.append(f"{where}: an agent step needs params.checklist")

    missing = [o for o in possible if o not in step.outcomes]
    if missing:
        problems.append(f"{where}: outcome(s) not handled: {', '.join(missing)}")
    extra = [o for o in step.outcomes if o not in possible and o != SYSTEM_FAILURE]
    if extra:
        problems.append(f"{where}: outcome(s) this step cannot return: {', '.join(extra)}")

    for outcome, transition in step.outcomes.items():
        try:
            target = parse_transition(transition, spec, stage.key, step.id)
            if target.kind == "hold":
                after_hold(spec, target)
        except (ValueError, KeyError) as exc:
            problems.append(f"{where}: outcome {outcome}: {exc}")
    return problems


def _validate_document_flow(stage: Stage) -> list[str]:
    """A document leaves the firm only after its approval step (decision D28; the code checks
    the approval again before every mail / file call)."""
    problems: list[str] = []
    position = {step.id: i for i, step in enumerate(stage.steps)}
    kinds = {step.id: step.kind for step in stage.steps}
    approvals = [
        (i, step.document_step) for i, step in enumerate(stage.steps)
        if step.kind == "document_approval"
    ]  # fmt: skip
    for i, step in enumerate(stage.steps):
        where = f"{stage.key}/{step.id}"
        if step.kind == "document_approval":
            target = step.document_step or ""
            if kinds.get(target) != "document" or position[target] >= i:
                problems.append(
                    f"{where}: document_step {target!r} must be an earlier document step "
                    "in this stage"
                )
        if step.kind == "integration" and step.operation in DOCUMENT_RELEASE_OPERATIONS:
            if step.operation in MULTI_DOCUMENT_OPERATIONS:
                targets = [str(t) for t in step.params.get("document_steps") or []]
                if not targets:
                    problems.append(f"{where}: params.document_steps is empty")
            else:
                targets = [str(step.params.get("document_step") or "")]
            for target in targets:
                if kinds.get(target) != "document" or position[target] >= i:
                    problems.append(
                        f"{where}: document step {target!r} must be an earlier document step "
                        "in this stage"
                    )
                elif not any(position[target] < j < i and doc == target for j, doc in approvals):
                    problems.append(
                        f"{where}: sends {target!r} without a document_approval step for it before"
                    )
    return problems


def _unreachable(spec: WorkflowSpec) -> list[str]:
    seen: set[tuple[str, str]] = set()
    start = (spec.start_stage, spec.stage(spec.start_stage).steps[0].id)
    queue: deque[tuple[str, str]] = deque([start])
    # Holds opened by outside events (or by a background deadline running out) can route anywhere
    # their on_open says, from any stage.
    opened_outside = [e.hold for e in spec.events.values()] + [
        c.on_elapsed.removeprefix("hold:")
        for c in spec.background.values()
        if c.on_elapsed.startswith("hold:")
    ]
    for hold_type in opened_outside:
        if hold_type is None or hold_type not in spec.holds:  # no hold: routes nothing
            continue
        on_open = spec.holds[hold_type].on_open
        if on_open is not None:
            target = parse_transition(on_open, spec, spec.stages[0].key, None)
            if target.kind == "step":
                queue.append((target.stage, target.step))  # type: ignore[arg-type]
    while queue:
        position = queue.popleft()
        if position in seen:
            continue
        seen.add(position)
        stage_key, step_id = position
        for transition in spec.step(stage_key, step_id).outcomes.values():
            target = parse_transition(transition, spec, stage_key, step_id)
            if target.kind == "hold":
                target = after_hold(spec, target)
            if target.kind == "step":
                queue.append((target.stage, target.step))  # type: ignore[arg-type]
    return [
        f"{stage.key}/{step.id}: unreachable"
        for stage in spec.stages
        for step in stage.steps
        if (stage.key, step.id) not in seen
    ]

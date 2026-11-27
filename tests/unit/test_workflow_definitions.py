"""Workflow definitions: the shipped file is valid, and validation catches broken definitions."""

from __future__ import annotations

import copy
from typing import Any

import pytest
import yaml

from app.agents.pre_demand.contracts import ChecklistItemResult, ChecklistResult
from app.lifecycle.catalog import INTEGRATIONS
from app.lifecycle.definition import WorkflowSpec, parse_transition, validate_definition
from app.lifecycle.repository import DEFINITIONS_DIR, definition_sha256, read_definition_files
from app.rules.repository import read_rule_file
from tests.support.intake_fixtures import RULES_FILE

RULE_KEYS = {r["rule_key"] for r in read_rule_file(RULES_FILE)}
SHIPPED = DEFINITIONS_DIR / "collections_lifecycle.yaml"


def raw() -> dict[str, Any]:
    return yaml.safe_load(SHIPPED.read_text())


def problems(data: dict[str, Any], rule_keys: set[str] | None = RULE_KEYS) -> list[str]:
    return validate_definition(WorkflowSpec.model_validate(data), rule_keys=rule_keys)


def step(data: dict[str, Any], stage: str, step_id: str) -> dict[str, Any]:
    stage_data = next(s for s in data["stages"] if s["key"] == stage)
    return next(s for s in stage_data["steps"] if s["id"] == step_id)


def test_shipped_definition_is_valid() -> None:
    [(name, spec)] = read_definition_files()
    assert name == "collections_lifecycle.yaml"
    assert validate_definition(spec, rule_keys=RULE_KEYS) == []
    assert [s.key for s in spec.stages][:2] == ["placement_intake", "scrubs"]
    # Every lifecycle-map hold event is modelled and opens a known hold.
    assert {e.hold for e in spec.events.values()} - {None} <= set(spec.holds)


def test_every_outcome_must_be_handled() -> None:
    data = raw()
    del step(data, "scrubs", "lexisnexis_scrub")["outcomes"]["bankruptcy"]
    assert problems(data) == ["scrubs/lexisnexis_scrub: outcome(s) not handled: bankruptcy"]


def test_outcomes_a_step_cannot_return_are_rejected() -> None:
    data = raw()
    step(data, "scrubs", "scra_scrub")["outcomes"]["maybe"] = "next"
    assert problems(data) == ["scrubs/scra_scrub: outcome(s) this step cannot return: maybe"]


def test_targets_must_exist() -> None:
    data = raw()
    step(data, "scrubs", "scra_scrub")["outcomes"]["clear"] = "stage:nowhere"
    assert any("No stage 'nowhere'" in p for p in problems(data))
    data = raw()
    step(data, "scrubs", "scra_scrub")["outcomes"]["active_duty"] = "hold:mystery"
    assert any("Unknown hold type 'mystery'" in p for p in problems(data))
    data = raw()
    step(data, "pre_suit_collection", "wait_suit_eligibility")["outcomes"]["elapsed"] = "next"
    assert any("`next` after the last step" in p for p in problems(data))


def test_rules_must_be_in_force_and_blocks_must_exist() -> None:
    data = raw()
    step(data, "closing_review", "attorney_closing_review")["approval_rule"] = "lifecycle.nope"
    assert problems(data) == ["closing_review/attorney_closing_review: rule 'lifecycle.nope' "
                              "is not in force"]  # fmt: skip
    data = raw()
    step(data, "scrubs", "scra_scrub")["operation"] = "teleport"
    assert problems(data) == ["scrubs/scra_scrub: unknown integration ('dmdc', 'teleport')"]


def test_fields_must_match_the_step_kind() -> None:
    data = raw()
    step(data, "scrubs", "scra_scrub")["template"] = "validation_notice"
    assert problems(data) == ["scrubs/scra_scrub: `template` does not belong on a integration step"]


def test_unreachable_steps_are_reported() -> None:
    data = raw()
    step(data, "placement_intake", "intake_outcome")["outcomes"]["needs_review"] = "stage:scrubs"
    assert problems(data) == ["placement_intake/intake_review: unreachable"]


def test_endings_and_roles_are_checked() -> None:
    data = raw()
    data["endings"]["closed_returned_to_client"]["closure_reason"] = None
    data["holds"]["hardship"]["release_roles"] = ["janitor"]
    found = problems(data)
    assert "hold hardship: unknown role 'janitor'" in found
    assert "ending closed_returned_to_client: a closing ending needs closure_reason" in found


def test_transitions_resolve() -> None:
    spec = WorkflowSpec.model_validate(raw())
    nxt = parse_transition("next", spec, "scrubs", "scra_scrub")
    assert (nxt.kind, nxt.stage, nxt.step) == ("step", "scrubs", "lexisnexis_scrub")
    stage = parse_transition("stage:validation_notice", spec, "scrubs", "scra_scrub")
    assert (stage.stage, stage.step) == ("validation_notice", "pre_print")
    assert parse_transition("end:closed_returned_to_client", spec, "scrubs", None).kind == "end"


def test_sha_changes_only_when_the_definition_changes() -> None:
    spec = WorkflowSpec.model_validate(raw())
    same = WorkflowSpec.model_validate(copy.deepcopy(raw()))
    assert definition_sha256(spec) == definition_sha256(same)
    edited = raw()
    edited["title"] = "Edited"
    assert definition_sha256(WorkflowSpec.model_validate(edited)) != definition_sha256(spec)


def test_checklist_outcome_is_computed_by_code() -> None:
    def result(*statuses: str) -> ChecklistResult:
        items = [
            ChecklistItemResult(key=f"k{i}", status=s, note="n", sources=[])  # type: ignore[arg-type]
            for i, s in enumerate(statuses)
        ]
        return ChecklistResult(items=items, mismatches=[], summary="s")

    assert result("supported", "supported").outcome() == "all_supported"
    assert result("supported", "unknown").outcome() == "issues_found"
    assert result("contradicted").outcome() == "issues_found"
    assert result().outcome() == "issues_found"


# `delivery` is not a vendor: it routes to the vendor of the channel the firm rule picks.
VENDOR_INTEGRATIONS = sorted(k for k in INTEGRATIONS if k[0] != "delivery")


def test_every_delivery_channel_has_a_vendor() -> None:
    from app.integrations.fakes import FAKE_ADAPTERS
    from app.services.lifecycle_steps import DELIVERY_VENDORS

    for provider, operation in DELIVERY_VENDORS.values():
        assert (provider, operation) in INTEGRATIONS and provider in FAKE_ADAPTERS


@pytest.mark.parametrize("provider_operation", VENDOR_INTEGRATIONS)
def test_fake_vendors_only_return_declared_outcomes(provider_operation: tuple[str, str]) -> None:
    import asyncio

    from app.integrations.fakes import FAKE_ADAPTERS

    provider, operation = provider_operation
    adapter = FAKE_ADAPTERS[provider]
    for wanted in (*INTEGRATIONS[provider_operation].outcomes, "nonsense", None):
        got = asyncio.run(adapter.call(operation, {"fake_outcome": wanted}, idempotency_key="k"))
        assert got.outcome in INTEGRATIONS[provider_operation].outcomes


def test_intake_hold_types_must_be_defined() -> None:
    data = raw()
    del data["holds"]["media_missing"]
    intake_holds = {r["parameters"]["hold"] for r in read_rule_file(RULES_FILE)
                    if "hold" in r["parameters"]}  # fmt: skip
    found = validate_definition(
        WorkflowSpec.model_validate(data), rule_keys=RULE_KEYS, required_holds=intake_holds
    )
    assert found == ["hold type 'media_missing' is used by a firm rule but not defined here"]


def test_a_hold_can_say_where_to_continue() -> None:
    from app.lifecycle.definition import after_hold

    spec = WorkflowSpec.model_validate(raw())
    # active_duty does not route (test file: work continues) -> the explicit `then` applies
    target = parse_transition(
        "hold:active_duty then stage:pre_demand_review", spec, "scra_refresh", "scra_rescrub"
    )
    assert (target.kind, target.name) == ("hold", "active_duty")
    follow = after_hold(spec, target)
    assert (follow.stage, follow.step) == ("pre_demand_review", "scra_freshness")
    # a routing hold always wins over `then`
    routed = parse_transition(
        "hold:bankruptcy then stage:pre_demand_review", spec, "scra_refresh", "scra_rescrub"
    )
    assert after_hold(spec, routed).stage == "closing_review"
    # without `then`, a non-routing hold on the last step of a stage has nowhere to go
    data = raw()
    step(data, "scra_refresh", "scra_rescrub")["outcomes"]["active_duty"] = "hold:active_duty"
    assert any("`next` after the last step" in p for p in problems(data))

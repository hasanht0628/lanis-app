"""Document approvals without a database: classes from the rules, status transitions, and the
playbook check that a document is approved before it is mailed or filed."""

from __future__ import annotations

import json
from typing import Any

import pytest
import yaml

from app.core.config import PROJECT_ROOT
from app.core.errors import ConfigurationError, ConflictError
from app.lifecycle.catalog import DOCUMENT_APPROVAL_OUTCOMES, outcomes_for
from app.lifecycle.definition import WorkflowSpec, validate_definition
from app.lifecycle.repository import DEFINITIONS_DIR
from app.rules.repository import Rule, RuleSet, read_rule_file
from app.services.document_approvals import (
    APPROVED_ONCE,
    STATUS_AFTER,
    approval_class,
    check_transition,
    covering_rule,
    per_document_rule,
)
from tests.support.intake_fixtures import RULES_FILE

SPECS = read_rule_file(RULES_FILE)
MANIFEST = json.loads((PROJECT_ROOT / "document_templates/templates/manifest.json").read_text())
TEMPLATE_IDS = [t["id"] for t in MANIFEST["templates"]]


def rule_set(changes: dict[str, dict[str, Any]] | None = None) -> RuleSet:
    rules = {}
    for spec in SPECS:
        params = {**spec.get("parameters", {}), **(changes or {}).get(spec["rule_key"], {})}
        rules[spec["rule_key"]] = Rule(
            rule_key=spec["rule_key"],
            version=1,
            description=spec["description"],
            parameters=params,
            enforcement_type=spec.get("enforcement_type", ""),
            capability=spec["capability"],
        )
    return RuleSet(rules)


RULES = rule_set()


# ---------------------------------------------------------------- classes come from the rules


def test_every_template_has_a_class_and_only_l01_is_approved_once() -> None:
    classes = {t: approval_class(RULES, t) for t in TEMPLATE_IDS}
    assert [t for t, c in classes.items() if c == APPROVED_ONCE] == ["L01"]
    assert covering_rule(RULES, "L01") == "lifecycle.approval.pre_demand"
    # Court filings always need a per-document attorney approval (D14).
    court = [t for t in TEMPLATE_IDS if t.startswith(("C", "MID"))]
    assert {classes[t] for t in court} <= {"attorney_review", "attorney_signs"}
    # The owner's changes (2026-11-26).
    assert classes["C06"] == "attorney_signs"
    assert classes["L15"] == classes["BOA02"] == "attorney_review"
    for staff in ("L03", "L08", "L09", "L10", "L11", "L12", "L14", "L16", "L06", "L07", "AMX02"):
        assert classes[staff] == "staff_send", staff


def test_a_template_without_a_class_is_refused() -> None:
    with pytest.raises(ConfigurationError, match="no approval class"):
        approval_class(RULES, "X99")
    broken = rule_set({"documents.approval.classes": {"by_template": {"L01": "anyone"}}})
    with pytest.raises(ConfigurationError):
        approval_class(broken, "L01")


def test_approver_roles_and_types_per_class() -> None:
    assert per_document_rule(RULES, "staff_send", "L09") == (
        "documents.approval.staff_send", "document_review", ["reviewer", "attorney"],
    )  # fmt: skip
    assert per_document_rule(RULES, "attorney_review", "L02")[1:] == (
        "attorney_review",
        ["attorney"],
    )
    assert per_document_rule(RULES, "attorney_signs", "C01")[1] == "legal_filing"
    assert per_document_rule(RULES, "attorney_signs", "C06")[1] == "judgment"
    assert per_document_rule(RULES, "attorney_signs", "C22")[1] == "enforcement"
    assert per_document_rule(RULES, "attorney_signs", "L19")[1] == "attorney_review"
    # Operators never approve (the approvals trigger refuses them too).
    for cls in ("staff_send", "attorney_review", "attorney_signs"):
        assert "operator" not in per_document_rule(RULES, cls, "L09")[2]


def test_the_test_switch_is_just_a_changed_rule() -> None:
    switched = rule_set({"documents.approval.classes": {"by_template": {"L01": "attorney_review"}}})
    assert approval_class(switched, "L01") == "attorney_review"
    assert approval_class(RULES, "L01") == APPROVED_ONCE


# ---------------------------------------------------------------- status transitions


@pytest.mark.parametrize(
    ("current", "new"),
    [("draft", "review"), ("review", "approved"), ("review", "draft"), ("review", "archived"),
     ("approved", "final"), ("approved", "archived"), ("draft", "archived")],
)  # fmt: skip
def test_allowed_transitions(current: str, new: str) -> None:
    check_transition(current, new)


@pytest.mark.parametrize(
    ("current", "new"),
    [("draft", "approved"), ("draft", "final"), ("review", "final"), ("final", "archived"),
     ("archived", "draft"), ("approved", "review"), ("final", "draft")],
)  # fmt: skip
def test_refused_transitions(current: str, new: str) -> None:
    with pytest.raises(ConflictError):
        check_transition(current, new)


def test_each_decision_moves_the_document() -> None:
    assert STATUS_AFTER == {
        "approved": "approved", "changes_requested": "draft", "rejected": "archived",
    }  # fmt: skip
    for status in STATUS_AFTER.values():
        check_transition("review", status)


# ---------------------------------------------------------------- the playbook


def shipped() -> dict[str, Any]:
    return yaml.safe_load((DEFINITIONS_DIR / "collections_lifecycle.yaml").read_text())


def notice_steps(data: dict[str, Any]) -> list[dict[str, Any]]:
    return next(s for s in data["stages"] if s["key"] == "validation_notice")["steps"]


def problems(data: dict[str, Any]) -> list[str]:
    return validate_definition(WorkflowSpec.model_validate(data))


def test_document_approval_outcomes() -> None:
    assert outcomes_for("document_approval", "generate_notice") == DOCUMENT_APPROVAL_OUTCOMES
    assert problems(shipped()) == []


def test_a_playbook_cannot_mail_without_the_approval_step() -> None:
    data = shipped()
    steps = notice_steps(data)
    approve = next(s for s in steps if s["id"] == "approve_notice")
    steps.remove(approve)
    found = problems(data)
    assert any(
        "mail_notice: sends 'generate_notice' without a document_approval step" in p for p in found
    ), found


def test_the_approval_step_must_follow_its_document_step() -> None:
    data = shipped()
    steps = notice_steps(data)
    approve = next(s for s in steps if s["id"] == "approve_notice")
    approve["document_step"] = "pre_print"  # a check, not a document step
    assert any("document_step 'pre_print' must be an earlier document step" in p
               for p in problems(data))  # fmt: skip
    approve["document_step"] = "generate_notice"
    steps.remove(approve)
    steps.insert(0, approve)  # before the document exists
    assert any("approve_notice: document_step 'generate_notice' must be an earlier" in p
               for p in problems(data))  # fmt: skip


def test_an_approval_step_after_the_mail_step_does_not_count() -> None:
    data = shipped()
    steps = notice_steps(data)
    approve = next(s for s in steps if s["id"] == "approve_notice")
    steps.remove(approve)
    steps.append(approve)
    assert any("without a document_approval step" in p for p in problems(data))

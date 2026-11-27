import base64
import os

import pytest

from app.core.errors import ConfigurationError
from app.core.pii import PiiCipher
from app.rules.repository import ENFORCEMENT_FOR_OUTCOME, read_rule_file
from tests.support.intake_fixtures import RULES_FILE


def test_baseline_rules_file_is_valid() -> None:
    rules = read_rule_file(RULES_FILE)
    assert len(rules) == 61
    for rule in rules:
        if rule["rule_key"].startswith("intake."):
            assert rule["parameters"]["outcome"] in ENFORCEMENT_FOR_OUTCOME
        elif rule["rule_key"].startswith("lifecycle.approval."):
            assert rule["enforcement_type"] == "require_approval"
            assert rule["parameters"]["approver_roles"]
        assert rule["description"] and rule["capability"]


def test_lifecycle_timings_are_marked_for_attorney_confirmation() -> None:
    timed = [r for r in read_rule_file(RULES_FILE) if r.get("enforcement_type") == "deadline_check"]
    assert {r["rule_key"] for r in timed} == {
        "lifecycle.scrub.scra_max_age_pre_demand",
        "lifecycle.suit.earliest_after_notice",
        "documents.jurisdiction_timezone",
        "lifecycle.validation.period_end",
        "disputes.timely",
        "litigation.answer_period",
        "litigation.reply_to_counterclaim",
        "litigation.readiness.limitations",
        "litigation.scra_freshness",
        "litigation.service_deadline",
        "litigation.filing_confirmation",
        "litigation.judgment_wait",
    }
    for rule in timed:
        assert rule["parameters"]["needs_attorney_confirmation"] is True
        assert rule["parameters"]["source"]


def test_document_rules_are_marked_for_attorney_confirmation() -> None:
    keys = {"documents.jurisdiction_timezone", "lifecycle.validation.itemization",
            "lifecycle.validation.period_end"}  # fmt: skip
    found = [r for r in read_rule_file(RULES_FILE) if r["rule_key"] in keys]
    assert len(found) == 3
    for rule in found:
        assert rule["parameters"]["needs_attorney_confirmation"] is True
        assert rule["parameters"]["source"]


def test_placeholder_minimum_is_marked() -> None:
    minimum = next(r for r in read_rule_file(RULES_FILE) if r["rule_key"] == "intake.suit_minimum")
    assert minimum["parameters"]["placeholder"] is True


def key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def test_ssn_encryption_round_trip() -> None:
    cipher = PiiCipher(key())
    blob = cipher.encrypt("999-12-3456")
    assert b"999-12-3456" not in blob and blob.startswith(b"v1")
    assert cipher.decrypt(blob) == "999-12-3456"
    assert cipher.encrypt("999-12-3456") != blob  # random nonce per value


def test_wrong_key_cannot_decrypt() -> None:
    blob = PiiCipher(key()).encrypt("999-12-3456")
    with pytest.raises(Exception):  # noqa: B017 - cryptography raises InvalidTag
        PiiCipher(key()).decrypt(blob)


@pytest.mark.parametrize("bad", ["not base64!", base64.b64encode(b"short").decode()])
def test_bad_keys_are_rejected(bad: str) -> None:
    with pytest.raises(ConfigurationError):
        PiiCipher(bad)

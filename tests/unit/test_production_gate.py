"""The production gate (D52): outside local/test, unconfirmed rules, calendars and settings are
refused. Unit level: the refusing parameters, the flags in the shipped files, the renderer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.config import PROJECT_ROOT
from app.documents import render
from app.documents.library import read_library, sample_data
from app.documents.render import render_html
from app.documents.validation import template_set
from app.rules.repository import (
    RefusedParameters,
    UnconfirmedRuleError,
    read_rule_files,
    unconfirmed_reason,
)
from tests.support.intake_fixtures import RULES_DIR

CONFIG = PROJECT_ROOT / "document_templates" / "config"


def test_reasons() -> None:
    assert (
        unconfirmed_reason({"needs_attorney_confirmation": True}) == "needs_attorney_confirmation"
    )
    assert unconfirmed_reason({"placeholder": True}) == "placeholder"
    assert unconfirmed_reason({"needs_attorney_confirmation": False, "days": 5}) is None


def test_refused_parameters_refuse_every_use_and_name_the_rule() -> None:
    refused = RefusedParameters("litigation.answer_period@v1", "needs_attorney_confirmation")
    for use in (
        lambda: refused["count"],
        lambda: refused.get("count"),
        lambda: "count" in refused,
        lambda: list(refused),
        lambda: len(refused),
        lambda: dict(refused),
    ):
        with pytest.raises(UnconfirmedRuleError, match=r"litigation\.answer_period@v1 is marked"):
            use()


def test_every_flagged_rule_has_a_source_and_a_for_yale_item() -> None:
    flagged = [s for s in read_rule_files(RULES_DIR) if unconfirmed_reason(s["parameters"])]
    assert len(flagged) == 40
    for spec in flagged:
        params = spec["parameters"]
        assert params.get("source"), spec["rule_key"]
        assert params.get("for_yale") and all(i.startswith("O") for i in params["for_yale"])


def test_every_flagged_settings_file_names_its_for_yale_item() -> None:
    files = [CONFIG / "ohio.json", *sorted((CONFIG / "clients").glob("*.json"))]
    for path in files:
        values = json.loads(path.read_text())
        assert unconfirmed_reason(values) == "needs_attorney_confirmation", path.name
        assert values["for_yale"] and values["confirmation_source"], path.name


def test_rendering_refuses_unconfirmed_settings_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = read_library()
    parts = template_set(library, "L01", "default")
    data = sample_data(library)
    assert "Validation" in render_html(parts, data)  # local/test: allowed
    monkeypatch.setattr(render, "confirmation_enforced", lambda: True)  # production-like
    with pytest.raises(
        UnconfirmedRuleError, match="state:OH is marked needs_attorney_confirmation"
    ):
        render_html(parts, data)


def test_fixture_files_exist() -> None:
    assert Path(RULES_DIR / "calendars.yaml").is_file()

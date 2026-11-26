"""Shared intake test helpers: the NPF layout (from the seed) and rules (from the YAML file)."""

from __future__ import annotations

import importlib.util
from functools import cache
from types import ModuleType
from typing import Any

from app.core.config import PROJECT_ROOT
from app.intake.ygc import Layout
from app.rules.repository import Rule, RuleSet, enforcement_type_of, read_rule_file

RULES_DIR = PROJECT_ROOT / "rules"
RULES_FILE = RULES_DIR / "baseline_rules.yaml"


@cache
def seed_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed", PROJECT_ROOT / "scripts" / "seed.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def npf_intake_config() -> dict[str, Any]:
    client = next(c for c in seed_module().CLIENTS if c.external_client_code == "NPF")
    return dict(client.intake_config)


def npf_layout() -> Layout:
    return Layout.from_intake_config(npf_intake_config())


def baseline_rules(overrides: dict[str, dict[str, Any]] | None = None) -> RuleSet:
    """Rules straight from rules/baseline_rules.yaml (as v1), with optional parameter overrides."""
    rules = {}
    for spec in read_rule_file(RULES_FILE):
        params = {**spec["parameters"], **(overrides or {}).get(spec["rule_key"], {})}
        rules[spec["rule_key"]] = Rule(
            spec["rule_key"],
            1,
            spec["description"],
            params,
            spec.get("jurisdiction"),
            enforcement_type=enforcement_type_of(spec),
            capability=spec["capability"],
        )
    return RuleSet(rules)

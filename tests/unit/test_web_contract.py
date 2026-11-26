"""The web app's API types are generated from web/openapi.json. If the API changes without
`make web-types`, the UI would compile against a stale contract - this test catches that."""

from __future__ import annotations

import json

from app.core.config import PROJECT_ROOT, Settings
from app.main import create_app

COMMITTED = PROJECT_ROOT / "web" / "openapi.json"


def test_the_web_apps_api_contract_is_current() -> None:
    current = create_app(Settings(app_env="local")).openapi()
    committed = json.loads(COMMITTED.read_text())
    assert current == committed, "The API changed: run `make web-types` and commit the result"
    assert (PROJECT_ROOT / "web" / "src" / "api" / "schema.d.ts").is_file()

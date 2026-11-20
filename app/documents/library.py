"""Read the template package in document_templates/ and split it into versionable parts.

A *part* is one row of `document_templates`:

    L01, C04, AMX01 ...   kind=template  the entry file + every layout/partial/CSS it uses
    firm                  kind=settings  the firm's details (config/firm.json, else the example)
    state:OH              kind=settings  state constants (config/ohio.json)
    client:amex ...       kind=settings  one client's wording (config/clients/<id>.json)
    schema:case           kind=schema    the case-data JSON Schema (schema/case.schema.json)

A template part carries its layouts and partials, so each version is self-contained: a letter
can always be re-created exactly, even after a shared partial changes (which gives every template
that uses it a new version).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from jinja2 import Environment, meta

from app.core.config import PROJECT_ROOT
from app.core.errors import ConfigurationError

PACKAGE_DIR = PROJECT_ROOT / "document_templates"
STATE_FILES = {"OH": "ohio.json"}  # jurisdiction -> config file; templates see it as `ohio`
STATE_CONTEXT_NAME = {"OH": "ohio"}
DEFAULT_CLIENT_SETTINGS = "default"
FIRM_KEY = "firm"
SCHEMA_KEY = "schema:case"
SETTINGS_FILE = "settings.json"
SCHEMA_FILE = "case.schema.json"

Kind = Literal["template", "settings", "schema"]
_META = re.compile(r"\A\{#\s*meta:\s*(\{.*?\})\s*#\}", re.S)


def client_key(client_settings: str) -> str:
    return f"client:{client_settings}"


def state_key(jurisdiction: str) -> str:
    return f"state:{jurisdiction}"


@dataclass(frozen=True)
class Part:
    """One template or settings file, from disk (`version` None) or from the database."""

    key: str
    kind: Kind
    title: str
    category: str | None
    jurisdiction: str | None
    manifest: dict[str, Any]
    files: dict[str, str]
    version: int | None = None
    id: UUID | None = None

    def content_sha256(self) -> str:
        """Changes whenever anything that affects the output (or the catalog entry) changes."""
        canonical = json.dumps(
            {
                "kind": self.kind,
                "title": self.title,
                "category": self.category,
                "jurisdiction": self.jurisdiction,
                "manifest": self.manifest,
                "files": self.files,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    @property
    def label(self) -> str:
        return f"{self.key}@v{self.version}" if self.version else self.key

    # ---- template parts
    @property
    def entry(self) -> str:
        """The template's own file (relative to templates/); the rest are what it uses."""
        return str(self.manifest["path"]).removeprefix("templates/")

    @property
    def clients(self) -> list[str] | Literal["all"]:
        value = self.manifest.get("clients", "all")
        return "all" if value == "all" else list(value)

    @property
    def money_only(self) -> bool:
        return bool(self.manifest.get("money_only", False))

    # ---- settings / schema parts
    def settings(self) -> dict[str, Any]:
        return json.loads(self.files[SETTINGS_FILE])

    def schema(self) -> dict[str, Any]:
        return json.loads(self.files[SCHEMA_FILE])


@dataclass
class Library:
    """Everything in one package, read from disk."""

    root: Path
    package: dict[str, Any]  # manifest header: package, version, state, clients ...
    templates: dict[str, Part]
    settings: dict[str, Part]  # firm, state:OH, client:<id>
    schema: Part
    sample: dict[str, Any]
    scenarios: dict[str, dict[str, Any]]
    problems: list[str] = field(default_factory=list)  # found while reading
    notes: list[str] = field(default_factory=list)

    def parts(self) -> list[Part]:
        return [*self.templates.values(), *self.settings.values(), self.schema]

    def part(self, key: str) -> Part:
        found = self.templates.get(key) or self.settings.get(key)
        if found is None and key == SCHEMA_KEY:
            found = self.schema
        if found is None:
            raise ConfigurationError(f"No template or settings {key!r} in {self.root}")
        return found


def read_library(root: Path = PACKAGE_DIR) -> Library:
    """Read the package. Structural problems are collected in `Library.problems`, not raised,
    so the loader can report all of them at once (validation adds the rest)."""
    if not (root / "templates" / "manifest.json").is_file():
        raise ConfigurationError(
            f"{root}: no templates/manifest.json - is this a template package?"
        )
    problems: list[str] = []
    notes: list[str] = []
    manifest = _json(root / "templates" / "manifest.json")
    entries: list[dict[str, Any]] = manifest.get("templates", [])
    package = {k: v for k, v in manifest.items() if k != "templates"}
    jurisdiction = str(package.get("state", "OH"))

    templates: dict[str, Part] = {}
    env = Environment()
    for entry in entries:
        tid = entry.get("id")
        if not tid or tid in templates:
            problems.append(f"manifest: missing or duplicate template id {tid!r}")
            continue
        files, missing = _template_files(env, root / "templates", str(entry.get("path", "")))
        problems.extend(f"{tid}: {m}" for m in missing)
        templates[tid] = Part(
            key=tid,
            kind="template",
            title=entry.get("title", tid),
            category=entry.get("category"),
            jurisdiction=jurisdiction,
            manifest=entry,
            files=files,
        )

    settings: dict[str, Part] = {}
    firm_path = root / "config" / "firm.json"
    if not firm_path.is_file():
        firm_path = root / "config" / "firm.example.json"
        notes.append("firm: config/firm.json not found - using the EXAMPLE firm details")
    settings[FIRM_KEY] = _settings_part(root, firm_path, FIRM_KEY, "firm", None)
    state_file = STATE_FILES.get(jurisdiction)
    if state_file is None:
        problems.append(f"manifest: no state constants file for state {jurisdiction!r}")
    else:
        settings[state_key(jurisdiction)] = _settings_part(
            root, root / "config" / state_file, state_key(jurisdiction), "state", jurisdiction
        )
    for path in sorted((root / "config" / "clients").glob("*.json")):
        key = client_key(path.stem)
        settings[key] = _settings_part(root, path, key, "client", None)

    schema_path = root / "schema" / SCHEMA_FILE
    schema = Part(
        key=SCHEMA_KEY,
        kind="schema",
        title=str(_json(schema_path).get("title", "Case data")),
        category="schema",
        jurisdiction=None,
        manifest={"source": f"schema/{SCHEMA_FILE}"},
        files={SCHEMA_FILE: schema_path.read_text()},
    )
    scenarios = _json(root / "samples" / "scenarios.json")
    return Library(
        root=root,
        package=package,
        templates=templates,
        settings=settings,
        schema=schema,
        sample=_json(root / "samples" / "case.sample.json"),
        scenarios={k: v for k, v in scenarios.items() if not k.startswith("_")},
        problems=problems,
        notes=notes,
    )


def template_meta(part: Part) -> dict[str, Any] | None:
    """The `{# meta: {...} #}` header at the top of a template's own file."""
    found = _META.match(part.files.get(part.entry, ""))
    return json.loads(found.group(1)) if found else None


def merge_data(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge a scenario overlay onto case data (dicts merge, everything else replaces)."""
    out = copy.deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge_data(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def sample_data(library: Library, scenarios: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    data = library.sample
    for name in scenarios:
        if name not in library.scenarios:
            raise ConfigurationError(f"Unknown sample scenario {name!r}")
        data = merge_data(data, library.scenarios[name])
    return copy.deepcopy(data)


# ---------------------------------------------------------------- helpers


def _json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigurationError(f"Missing {path}") from None
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"{path}: invalid JSON ({exc})") from None


def _settings_part(
    root: Path, path: Path, key: str, category: str, jurisdiction: str | None
) -> Part:
    text = path.read_text()
    data = _json(path)
    return Part(
        key=key,
        kind="settings",
        title=str(data.get("name") or data.get("state") or key),
        category=category,
        jurisdiction=jurisdiction,
        manifest={"source": str(path.relative_to(root))},
        files={SETTINGS_FILE: text},
    )


def _template_files(env: Environment, base: Path, manifest_path: str) -> tuple[dict, list[str]]:
    """The entry file plus everything it extends/includes, recursively (paths under templates/)."""
    entry = manifest_path.removeprefix("templates/")
    files: dict[str, str] = {}
    missing: list[str] = []
    pending = [entry]
    while pending:
        name = pending.pop()
        if name in files:
            continue
        path = base / name
        if not path.is_file():
            missing.append(f"file not found: templates/{name}")
            continue
        source = path.read_text()
        files[name] = source
        if name.endswith(".j2"):
            for ref in meta.find_referenced_templates(env.parse(source)):
                if ref is None:
                    missing.append(f"templates/{name}: uses a dynamic template name")
                else:
                    pending.append(ref)
    return files, missing

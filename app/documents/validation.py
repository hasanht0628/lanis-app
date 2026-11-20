"""Check a whole template package before it is loaded. Nothing loads if anything fails.

Errors (block the load):
  * manifest and files disagree (missing files, unlisted templates, meta header != manifest)
  * client lists are inconsistent (unknown clients, client_templates mismatches)
  * the schema is invalid, or the sample case / any scenario does not match it
  * any template fails to render: every template x every client that may use it (sample case),
    plus every template x every scenario (default client, or its own client)

Warnings (loaded, but documents using them are refused until fixed):
  * unfilled `[Insert ...]` wording, named by client and template
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from app.core.errors import PermanentBusinessError
from app.documents.library import (
    DEFAULT_CLIENT_SETTINGS,
    FIRM_KEY,
    Library,
    client_key,
    sample_data,
    state_key,
    template_meta,
)
from app.documents.render import (
    TemplateNotApplicableError,
    TemplateNotReadyError,
    TemplateSet,
    render_html,
    schema_errors,
)

TEMPLATE_DIRS = ("letters", "court", "clients")


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    renders: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_library(library: Library) -> ValidationReport:
    report = ValidationReport(errors=list(library.problems))
    _check_manifest(library, report)
    _check_clients(library, report)
    if _check_schema(library, report):
        _check_renders(library, report)
    return report


def template_set(library: Library, template_key: str, client_settings: str) -> TemplateSet:
    template = library.part(template_key)
    return TemplateSet(
        template=template,
        firm=library.part(FIRM_KEY),
        state=library.part(state_key(template.jurisdiction or "")),
        client=library.part(client_key(client_settings)),
        schema=library.schema,
    )


# ---------------------------------------------------------------- checks


def _check_manifest(library: Library, report: ValidationReport) -> None:
    listed = set()
    for key, part in library.templates.items():
        listed.add(part.entry)
        header = template_meta(part)
        if header is None:
            report.errors.append(f"{key}: no {{# meta: ... #}} header in templates/{part.entry}")
        elif header.get("id") != key or header.get("title") != part.title:
            report.errors.append(
                f"{key}: meta header says {header.get('id')!r} / {header.get('title')!r}, "
                f"manifest says {key!r} / {part.title!r}"
            )
        if not part.manifest.get("fields"):
            report.errors.append(f"{key}: manifest lists no fields")
    base = library.root / "templates"
    for directory in TEMPLATE_DIRS:
        for path in sorted((base / directory).rglob("*.j2")):
            relative = str(path.relative_to(base))
            if relative not in listed:
                report.errors.append(f"templates/{relative}: not in the manifest")


def _check_clients(library: Library, report: ValidationReport) -> None:
    manifest_clients: dict = library.package.get("clients", {})
    files = {k.removeprefix("client:") for k in library.settings if k.startswith("client:")}
    if set(manifest_clients) != files:
        report.errors.append(
            "manifest clients and config/clients/*.json differ: "
            f"only in manifest {sorted(set(manifest_clients) - files)}, "
            f"only as files {sorted(files - set(manifest_clients))}"
        )
    if DEFAULT_CLIENT_SETTINGS not in files:
        report.errors.append("config/clients/default.json is missing")
    for client_id in sorted(files):
        settings = library.part(client_key(client_id)).settings()
        if settings.get("id") != client_id:
            report.errors.append(f"config/clients/{client_id}.json: id is {settings.get('id')!r}")
        own = sorted(t.key for t in library.templates.values()
                     if t.clients != "all" and client_id in t.clients)  # fmt: skip
        in_manifest = manifest_clients.get(client_id, {}).get("client_templates", [])
        for declared in (settings.get("client_templates", []), in_manifest):
            if sorted(declared) != own:
                report.errors.append(
                    f"{client_id}: client_templates {sorted(declared)}, "
                    f"but the templates for it are {own}"
                )
    for part in library.templates.values():
        if part.clients != "all":
            unknown = sorted(set(part.clients) - files)
            if unknown:
                report.errors.append(f"{part.key}: unknown client(s) {unknown}")


def _check_schema(library: Library, report: ValidationReport) -> bool:
    try:
        Draft202012Validator.check_schema(library.schema.schema())
    except SchemaError as exc:
        report.errors.append(f"schema/case.schema.json is not a valid JSON Schema: {exc.message}")
        return False
    for name in ["(sample)", *library.scenarios]:
        data = sample_data(library, [] if name == "(sample)" else [name])
        for problem in schema_errors(library.schema, data):
            report.errors.append(f"samples {name}: {problem}")
    return not report.errors


def _check_renders(library: Library, report: ValidationReport) -> None:
    clients = sorted(k.removeprefix("client:") for k in library.settings if k.startswith("client:"))
    placeholders: dict[tuple[str, str], set[str]] = {}
    failures: dict[str, str] = {}

    def render(key: str, client: str, scenarios: list[str]) -> None:
        label = f"{key} [{client}{'/' + '+'.join(scenarios) if scenarios else ''}]"
        try:
            parts = template_set(library, key, client)
            render_html(parts, sample_data(library, scenarios))
            report.renders += 1
        except TemplateNotReadyError as exc:
            report.renders += 1
            placeholders.setdefault((client, exc.wording), set()).add(key)
        except TemplateNotApplicableError:
            raise
        except PermanentBusinessError as exc:
            failures.setdefault(str(exc), label)

    for key, part in library.templates.items():
        own = clients if part.clients == "all" else part.clients
        for client in own:
            render(key, client, [])
        scenario_client = DEFAULT_CLIENT_SETTINGS if part.clients == "all" else part.clients[0]
        for scenario in library.scenarios:
            render(key, scenario_client, [scenario])
    for message, label in failures.items():
        report.errors.append(f"render {label}: {message}")
    for (client, wording), keys in sorted(placeholders.items()):
        report.warnings.append(
            f"client {client}: unfilled wording {wording!r} - documents refused for "
            f"{', '.join(sorted(keys))} until it is supplied"
        )


def describe(report: ValidationReport, root: Path) -> str:
    lines = [f"{root}: {report.renders} test renders, {len(report.errors)} error(s)"]
    lines += [f"  ERROR {e}" for e in report.errors]
    lines += [f"  WARNING {w}" for w in report.warnings]
    return "\n".join(lines)

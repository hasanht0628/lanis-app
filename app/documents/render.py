"""Fill one template with case data -> HTML.

Everything one document needs is a `TemplateSet`: the template part plus the firm, state, client
and schema parts. Rendering is deterministic and strict:

* the client must be allowed to use the template (manifest `clients`);
* the case data must match the case-data JSON Schema (amounts and dates arrive pre-formatted);
* any value the template uses but the data lacks is an error (StrictUndefined), never a blank;
* output that still contains an unfilled `[Insert ...]` placeholder is refused;
* templates run in Jinja2's sandbox, so a template can format data but not run code.
"""

from __future__ import annotations

import html as html_lib
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from jinja2 import DictLoader, StrictUndefined, Template, TemplateError
from jinja2.sandbox import ImmutableSandboxedEnvironment
from jsonschema import Draft202012Validator

from app.core.errors import PermanentBusinessError
from app.documents.library import STATE_CONTEXT_NAME, Part

PLACEHOLDER = re.compile(r"\[\s*insert\b[^\]]*\]?", re.I)
_COMPILED: OrderedDict[str, Template] = OrderedDict()  # content sha -> compiled template
_COMPILED_MAX = 256


class DocumentError(PermanentBusinessError):
    """Base: `public_detail` is safe to store on tasks / in workflow history (no case data)."""

    def __init__(self, message: str, public_detail: str | None = None) -> None:
        super().__init__(message)
        self.public_detail = public_detail or message


class DocumentDataError(DocumentError):
    """The case data cannot fill this template (schema mismatch or a value the template needs)."""


class TemplateNotApplicableError(DocumentError):
    """This client may not use this template (manifest `clients`)."""


class TemplateNotReadyError(DocumentError):
    """The filled document still contains wording that has to be supplied first."""

    def __init__(self, message: str, wording: str) -> None:
        super().__init__(message)
        self.wording = wording


@dataclass(frozen=True)
class TemplateSet:
    template: Part
    firm: Part
    state: Part
    client: Part
    schema: Part

    def parts(self) -> list[Part]:
        return [self.template, self.firm, self.state, self.client, self.schema]

    @property
    def client_settings(self) -> str:
        return self.client.key.removeprefix("client:")


def check_applicable(template: Part, client_settings: str) -> None:
    allowed = template.clients
    if allowed != "all" and client_settings not in allowed:
        raise TemplateNotApplicableError(
            f"{template.key} is only for {', '.join(allowed)} (not {client_settings})"
        )


def schema_errors(
    schema: Part, data: dict[str, Any], limit: int = 10, *, paths_only: bool = False
) -> list[str]:
    """Where the data breaks the schema. The full messages quote values (possibly case data);
    `paths_only` gives just the field paths, safe to store."""
    validator = Draft202012Validator(schema.schema())
    found = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    paths = [".".join(str(p) for p in e.absolute_path) or "(root)" for e in found[:limit]]
    if paths_only:
        return paths
    return [f"{path}: {e.message}" for path, e in zip(paths, found[:limit], strict=True)]


def render_html(
    parts: TemplateSet, data: dict[str, Any], *, allow_placeholders: bool = False
) -> str:
    """The filled HTML. `allow_placeholders` is for previews only, never for a real document."""
    template = parts.template
    check_applicable(template, parts.client_settings)
    problems = schema_errors(parts.schema, data)
    if problems:
        raise DocumentDataError(
            f"{template.key}: case data does not match the schema:\n  - " + "\n  - ".join(problems),
            f"{template.key}: case data does not match the schema at "
            + ", ".join(schema_errors(parts.schema, data, paths_only=True)),
        )
    context = {
        **data,
        "firm": parts.firm.settings(),
        STATE_CONTEXT_NAME.get(parts.state.jurisdiction or "", "state"): parts.state.settings(),
        "client": parts.client.settings(),
        "doc": {"id": template.key, "title": template.title, "money_only": template.money_only},
    }
    try:
        html = _compiled(template).render(**context)
    except TemplateError as exc:
        raise DocumentDataError(f"{template.key}: {type(exc).__name__}: {exc}") from None
    if not allow_placeholders:
        unfilled = PLACEHOLDER.search(html)
        if unfilled:
            wording = html_lib.unescape(unfilled.group(0))[:80]
            raise TemplateNotReadyError(
                f"{template.key} for {parts.client_settings}: unfilled wording {wording!r} - "
                "supply it in the settings and reload templates",
                wording,
            )
    return html


def _compiled(template: Part) -> Template:
    """Compile once per template version (same content -> same compiled template)."""
    digest = template.content_sha256()
    found = _COMPILED.get(digest)
    if found is None:
        env = ImmutableSandboxedEnvironment(
            loader=DictLoader(template.files), undefined=StrictUndefined, autoescape=True
        )
        found = _COMPILED[digest] = env.get_template(template.entry)
        if len(_COMPILED) > _COMPILED_MAX:
            _COMPILED.popitem(last=False)
    else:
        _COMPILED.move_to_end(digest)
    return found

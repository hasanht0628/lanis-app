"""Which case-data fields a template reads, from its own source (owner decision D8).

The manifest's `fields` lists are hand-kept and drift from the templates (docs/
case_data_decisions.md O3), so the case data builder asks the template itself: the entry file,
the layouts it extends (minus the blocks it overrides) and every partial it includes, parsed
with Jinja2 and walked for attribute paths.

Paths look like `account.last4`, `account.invoices[].amount` (inside a loop over a list) or
`served_document` (a top-level value). Render-context names (`firm`, `ohio`, `client`, `doc`)
and loop variables over literals are not case data and are left out.
"""

from __future__ import annotations

from functools import lru_cache

from jinja2 import Environment, nodes

from app.documents.library import STATE_CONTEXT_NAME, Part

# Render context (render.py adds these) + `part`, a caption variable some court templates set in
# a loop over a literal and the caption partial reads only when it `is defined`.
CONTEXT_NAMES = frozenset(
    {"firm", "client", "doc", "loop", "range", "part", *STATE_CONTEXT_NAME.values()}
)
_ENV = Environment()


def template_fields(part: Part) -> frozenset[str]:
    """Every case-data path the template can read (any branch), most specific paths only."""
    return _fields(part.content_sha256(), tuple(sorted(part.files.items())), part.entry)


@lru_cache(maxsize=256)
def _fields(_sha: str, files: tuple[tuple[str, str], ...], entry: str) -> frozenset[str]:
    sources = dict(files)
    parsed: dict[str, nodes.Template] = {}

    def parse(name: str) -> nodes.Template:
        if name not in parsed:
            parsed[name] = _ENV.parse(sources[name])
        return parsed[name]

    chain = []  # entry first, then each layout it extends
    name: str | None = entry
    while name:
        ast = parse(name)
        chain.append(ast)
        parent = next(ast.find_all(nodes.Extends), None)
        name = (
            parent.template.value if parent and isinstance(parent.template, nodes.Const) else None
        )
    overrides: dict[str, nodes.Block] = {}
    for ast in chain:  # the most derived definition of a block wins
        for block in ast.find_all(nodes.Block):
            overrides.setdefault(block.name, block)

    found: set[str] = set()

    def walk(node: nodes.Node, scope: dict[str, str | None]) -> None:
        if isinstance(node, nodes.Block) and overrides.get(node.name) is not node:
            node = overrides[node.name]
        if isinstance(node, nodes.Include) and isinstance(node.template, nodes.Const):
            for child in parse(node.template.value).body:
                walk(child, scope)
            return
        if isinstance(node, nodes.For):
            walk(node.iter, scope)
            inner = dict(scope)
            source = _resolve(_dotted(node.iter), scope)
            for target in (
                node.target.find_all(nodes.Name)
                if not isinstance(node.target, nodes.Name)
                else [node.target]
            ):
                inner[target.name] = f"{source}[]" if source else None
            for child in [*node.body, *node.else_, *([node.test] if node.test else [])]:
                walk(child, inner)
            return
        if isinstance(node, (nodes.Getattr, nodes.Getitem, nodes.Name)):
            path = _resolve(_dotted(node), scope)
            if path is not None:
                found.add(path)
                return
            if _dotted(node) is not None:  # a local / context name: nothing to record
                return
        for child in node.iter_child_nodes():
            walk(child, scope)

    for child in chain[-1].body:
        walk(child, {})
    return frozenset(
        f for f in found if not any(g != f and g.startswith((f + ".", f + "[]")) for g in found)
    )


def _dotted(node: nodes.Node) -> str | None:
    if isinstance(node, nodes.Name):
        return node.name
    if isinstance(node, nodes.Getattr):
        base = _dotted(node.node)
        return f"{base}.{node.attr}" if base else None
    if (
        isinstance(node, nodes.Getitem)
        and isinstance(node.arg, nodes.Const)
        and isinstance(node.arg.value, str)
    ):
        base = _dotted(node.node)
        return f"{base}.{node.arg.value}" if base else None
    return None


def _resolve(path: str | None, scope: dict[str, str | None]) -> str | None:
    """A dotted path in case-data terms, or None for context names and loop locals."""
    if path is None:
        return None
    head, _, rest = path.partition(".")
    if head in scope:
        base = scope[head]
        if base is None:
            return None
        return f"{base}.{rest}" if rest else base
    if head in CONTEXT_NAMES:
        return None
    return path

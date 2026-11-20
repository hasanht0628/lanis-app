"""Document templates without Docker: the shipped package, validation, fingerprints, rendering."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.documents.library import PACKAGE_DIR, Library, read_library, sample_data
from app.documents.render import (
    DocumentDataError,
    TemplateNotApplicableError,
    TemplateNotReadyError,
    render_html,
)
from app.documents.validation import template_set, validate_library


@pytest.fixture(scope="module")
def library() -> Library:
    return read_library()


@pytest.fixture
def package(tmp_path: Path) -> Path:
    """A private copy of the package to break on purpose (previews are not needed)."""
    copy = tmp_path / "pkg"
    shutil.copytree(PACKAGE_DIR, copy, ignore=shutil.ignore_patterns("previews"))
    return copy


def test_the_shipped_package_is_valid(library: Library) -> None:
    report = validate_library(library)
    assert report.errors == []
    assert report.renders > 1000
    assert len(library.templates) == 56
    assert {k for k in library.settings if not k.startswith("client:")} == {"firm", "state:OH"}
    assert len([k for k in library.settings if k.startswith("client:")]) == 15
    # The only unfilled wording: LVNV's privacy notice (warned, documents refused until supplied)
    assert len(report.warnings) == 1 and "lvnv_resurgent" in report.warnings[0]


def test_a_template_version_carries_its_layout_partials_and_css(library: Library) -> None:
    files = set(library.templates["L01"].files)
    assert "letters/L01-validation-notice.html.j2" in files
    assert {"_layouts/letter.html.j2", "_layouts/letter.css"} <= files
    assert "_partials/letter_disclosures.html.j2" in files
    assert not any(f.startswith("_layouts/pleading") for f in files)
    assert "_layouts/pleading.css" in library.templates["C01"].files


def test_a_shared_partial_change_gives_exactly_its_users_a_new_fingerprint(package: Path) -> None:
    before = read_library(package)
    partial = package / "templates" / "_partials" / "letter_signature.html.j2"
    partial.write_text(partial.read_text() + "\n")
    after = read_library(package)
    changed = {k for k, t in after.templates.items()
               if t.content_sha256() != before.templates[k].content_sha256()}  # fmt: skip
    users = {
        k for k, t in before.templates.items() if "_partials/letter_signature.html.j2" in t.files
    }
    assert changed == users and "L02" in changed and "C01" not in changed


def test_a_broken_template_stops_the_load(package: Path) -> None:
    path = package / "templates" / "letters" / "L09-paid-in-full.html.j2"
    path.write_text(
        path.read_text().replace("{% block content %}", "{% block content %}{{ nope.x }}")
    )
    report = validate_library(read_library(package))
    assert report.errors and all("L09" in e for e in report.errors)
    assert "'nope' is undefined" in report.errors[0]


def test_manifest_and_files_must_agree(package: Path) -> None:
    manifest_path = package / "templates" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    entry = next(t for t in manifest["templates"] if t["id"] == "L02")
    entry["title"] = "Something else"
    manifest["templates"] = [t for t in manifest["templates"] if t["id"] != "L03"]
    manifest_path.write_text(json.dumps(manifest))
    errors = validate_library(read_library(package)).errors
    assert any(e.startswith("L02: meta header says") for e in errors)
    assert any(
        "L03-original-creditor-information.html.j2: not in the manifest" in e for e in errors
    )


def test_samples_must_match_the_schema(package: Path) -> None:
    path = package / "samples" / "case.sample.json"
    sample = json.loads(path.read_text())
    sample["claim"]["principal"] = 4662.07  # a number, not the pre-formatted "$4,662.07"
    path.write_text(json.dumps(sample))
    errors = validate_library(read_library(package)).errors
    assert any("claim.principal" in e for e in errors)


def test_render_refuses_bad_data_wrong_client_and_unfilled_wording(library: Library) -> None:
    data = sample_data(library)
    assert "Example Law Group" in render_html(template_set(library, "L01", "default"), data)

    bad = sample_data(library)
    bad["claim"]["principal"] = 12
    with pytest.raises(DocumentDataError, match=r"claim\.principal"):
        render_html(template_set(library, "L01", "default"), bad)
    missing = sample_data(library)
    del missing["recipient"]
    with pytest.raises(DocumentDataError, match="recipient"):
        render_html(template_set(library, "L01", "default"), missing)
    with pytest.raises(TemplateNotApplicableError, match="only for amex"):
        render_html(template_set(library, "AMX01", "default"), data)
    lvnv = template_set(library, "L01", "lvnv_resurgent")
    with pytest.raises(TemplateNotReadyError, match="privacy notice"):
        render_html(lvnv, sample_data(library, ["debt_buyer"]))
    assert "[Insert" in render_html(lvnv, sample_data(library, ["debt_buyer"]),
                                    allow_placeholders=True)  # fmt: skip


def test_values_are_html_escaped_and_templates_are_sandboxed(library: Library) -> None:
    data = sample_data(library)
    data["consumer"]["name"] = "<script>x</script> & Co"
    html = render_html(template_set(library, "L01", "default"), data)
    assert "<script>x</script>" not in html and "&lt;script&gt;" in html

    from dataclasses import replace

    parts = template_set(library, "L09", "default")
    evil = dict(parts.template.files)
    probe = "{{ ''.__class__.__mro__[1].__subclasses__() }}"
    evil[parts.template.entry] = evil[parts.template.entry].replace(
        "{% block content %}", "{% block content %}" + probe
    )
    with pytest.raises(DocumentDataError, match=r"SecurityError|unsafe"):
        render_html(replace(parts, template=replace(parts.template, files=evil)), data)

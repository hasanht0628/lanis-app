"""Model-level checks that need no database."""

import re

import pytest

import app.db.models  # noqa: F401
from app.db.base import Base
from app.db.models import Document
from tests.support.scratch_db import CANONICAL_SQL


def test_exactly_the_canonical_tables() -> None:
    canonical = set(re.findall(r"^CREATE TABLE (\w+)", CANONICAL_SQL.read_text(), re.M))
    assert len(canonical) == 38  # 35 V1.2 tables + workflow_definitions (#38) + templates (#45-#46)
    assert set(Base.metadata.tables) == canonical


def test_no_law_firm_scoping_anywhere() -> None:
    columns = {c.name for t in Base.metadata.tables.values() for c in t.columns}
    assert not any("law_firm" in c for c in columns)


def test_new_document_root_references_itself() -> None:
    doc = Document.new_root(
        document_type="letter", title="t", storage_key="k", sha256="h", mime_type="application/pdf"
    )
    assert doc.id == doc.document_family_id
    assert doc.version == 1


@pytest.mark.parametrize("table", ["case_events", "audit_events"])
def test_append_only_tables_have_no_updated_at(table: str) -> None:
    assert "updated_at" not in Base.metadata.tables[table].columns

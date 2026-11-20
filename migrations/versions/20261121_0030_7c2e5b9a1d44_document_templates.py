"""document_templates + document_template_uses: versioned document templates (revision 9, #45-#47)

Tables 37 and 38. Mirrors docs/ai_law_firm_v1_2_complete_schema.sql; the function and trigger are
copied VERBATIM from it, and the equivalence test proves the migrated schema still matches.

Revision ID: 7c2e5b9a1d44
Revises: 3f1c9a7d2b10
Create Date: 2026-11-21 00:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "7c2e5b9a1d44"
down_revision: str | Sequence[str] | None = "3f1c9a7d2b10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# One statement per entry (asyncpg executes a single statement per call).
TRIGGER_SQL: list[str] = [
    """\
CREATE FUNCTION validate_document_template_v12() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE u record;
BEGIN
 IF TG_OP = 'DELETE' THEN
   RAISE EXCEPTION 'Document template versions cannot be deleted; retire them instead';
 END IF;
 IF TG_OP = 'UPDATE' THEN
   IF (to_jsonb(NEW) - 'status' - 'approved_by_user_id') IS DISTINCT FROM (to_jsonb(OLD) - 'status' - 'approved_by_user_id') THEN
     RAISE EXCEPTION 'Document template versions are immutable; load a new version instead';
   END IF;
   IF OLD.status = 'retired' AND NEW.status <> 'retired'
      OR OLD.status = 'approved' AND NEW.status = 'draft'
      OR OLD.approved_by_user_id IS NOT NULL AND NEW.approved_by_user_id IS DISTINCT FROM OLD.approved_by_user_id THEN
     RAISE EXCEPTION 'A template version can only move draft -> approved -> retired';
   END IF;
 END IF;
 IF NEW.status = 'approved' AND (TG_OP = 'INSERT' OR OLD.status = 'draft') THEN
   SELECT status, roles INTO u FROM users WHERE id = NEW.approved_by_user_id;
   IF NOT FOUND OR u.status <> 'active' OR NOT (u.roles ? 'attorney') THEN
     RAISE EXCEPTION 'Only an active attorney can approve a document template version';
   END IF;
 END IF;
 RETURN NEW;
END $$;""",
    """\
CREATE TRIGGER document_templates_validate_v12 BEFORE INSERT OR UPDATE OR DELETE ON document_templates
 FOR EACH ROW EXECUTE FUNCTION validate_document_template_v12();""",
]


def upgrade() -> None:
    op.create_table(
        "document_templates",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("template_key", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("jurisdiction", sa.Text(), nullable=True),
        sa.Column(
            "manifest",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("files", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'draft'"), nullable=False),
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version > 0", name="document_templates_version_check"),
        sa.CheckConstraint(
            "kind IN ('template','settings','schema')", name="document_templates_kind_check"
        ),
        sa.CheckConstraint(
            "status IN ('draft','approved','retired')", name="document_templates_status_check"
        ),
        sa.CheckConstraint(
            "status = 'draft' OR approved_by_user_id IS NOT NULL", name="document_templates_check"
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_user_id"], ["users.id"], name="fk_document_templates_approved_by"
        ),
        sa.PrimaryKeyConstraint("id", name="document_templates_pkey"),
        sa.UniqueConstraint(
            "template_key", "version", name="document_templates_template_key_version_key"
        ),
    )
    op.create_index(
        "uq_document_templates_current",
        "document_templates",
        ["template_key"],
        unique=True,
        postgresql_where=sa.text("status='approved'"),
    )
    op.create_table(
        "document_template_uses",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_template_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"], ["documents.id"], name="fk_document_template_uses_document_id"
        ),
        sa.ForeignKeyConstraint(
            ["document_template_id"],
            ["document_templates.id"],
            name="fk_document_template_uses_template_id",
        ),
        sa.PrimaryKeyConstraint(
            "document_id", "document_template_id", name="document_template_uses_pkey"
        ),
    )
    op.create_index(
        "idx_document_template_uses_template",
        "document_template_uses",
        ["document_template_id"],
        unique=False,
    )
    for statement in TRIGGER_SQL:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TRIGGER document_templates_validate_v12 ON document_templates")
    op.execute("DROP FUNCTION validate_document_template_v12()")
    op.drop_index("idx_document_template_uses_template", table_name="document_template_uses")
    op.drop_table("document_template_uses")
    op.drop_index(
        "uq_document_templates_current",
        table_name="document_templates",
        postgresql_where=sa.text("status='approved'"),
    )
    op.drop_table("document_templates")

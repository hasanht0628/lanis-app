"""workflow_definitions: versioned case-lifecycle definitions (revision 6, decision #38)

The 36th business table. Mirrors docs/ai_law_firm_v1_2_complete_schema.sql; the equivalence
test proves the migrated schema and the canonical SQL still match.

Revision ID: 3f1c9a7d2b10
Revises: 88849e82a0ca
Create Date: 2026-11-16 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "3f1c9a7d2b10"
down_revision: str | Sequence[str] | None = "88849e82a0ca"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workflow_definitions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workflow_key", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "definition",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("definition_sha256", sa.Text(), nullable=False),
        sa.Column("client_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'draft'"), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version > 0", name="workflow_definitions_version_check"),
        sa.CheckConstraint(
            "status IN ('draft','approved','retired')", name="workflow_definitions_status_check"
        ),
        sa.CheckConstraint(
            "effective_until IS NULL OR effective_from IS NULL OR effective_until > effective_from",
            name="workflow_definitions_check",
        ),
        sa.ForeignKeyConstraint(
            ["client_id"], ["clients.id"], name="fk_workflow_definitions_client_id"
        ),
        sa.ForeignKeyConstraint(
            ["approved_by_user_id"], ["users.id"], name="fk_workflow_definitions_approved_by"
        ),
        sa.PrimaryKeyConstraint("id", name="workflow_definitions_pkey"),
        sa.UniqueConstraint(
            "workflow_key", "version", name="workflow_definitions_workflow_key_version_key"
        ),
    )
    op.create_index(
        "idx_workflow_definitions_in_force",
        "workflow_definitions",
        ["workflow_key"],
        unique=False,
        postgresql_where=sa.text("status = 'approved'"),
    )


def downgrade() -> None:
    op.drop_index(
        "idx_workflow_definitions_in_force",
        table_name="workflow_definitions",
        postgresql_where=sa.text("status = 'approved'"),
    )
    op.drop_table("workflow_definitions")

"""Reusable column definitions for the V1.2 schema.

Every helper mirrors a pattern used repeatedly in docs/ai_law_firm_v1_2_complete_schema.sql.
Server defaults are the source of truth (raw SQL inserts get them too); `id` additionally has a
Python default so the ORM knows a row's id before flushing (needed e.g. for document families).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from sqlalchemy import CHAR, CheckConstraint, FetchedValue, ForeignKey, Numeric, Text, Uuid, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import mapped_column

UuidPk = Annotated[
    uuid.UUID,
    mapped_column(primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")),
]

# timestamptz NOT NULL DEFAULT now()
TimestampNow = Annotated[datetime, mapped_column(server_default=text("now()"))]
CreatedAt = TimestampNow
# Maintained by the set_updated_at_v12() trigger; the ORM re-reads it after each UPDATE.
UpdatedAt = Annotated[
    datetime, mapped_column(server_default=text("now()"), server_onupdate=FetchedValue())
]

# jsonb NOT NULL DEFAULT '{}' / '[]'
JsonObject = Annotated[dict[str, Any], mapped_column(JSONB, server_default=text("'{}'::jsonb"))]
JsonArray = Annotated[list[Any], mapped_column(JSONB, server_default=text("'[]'::jsonb"))]

# text[] / uuid[] NOT NULL DEFAULT empty array
TextArray = Annotated[list[str], mapped_column(ARRAY(Text), server_default=text("ARRAY[]::text[]"))]
UuidArray = Annotated[
    list[uuid.UUID], mapped_column(ARRAY(Uuid), server_default=text("ARRAY[]::uuid[]"))
]

# Money: numeric(18,2); currency: char(3) NOT NULL DEFAULT 'USD'
Money = Annotated[Decimal, mapped_column(Numeric(18, 2))]
Currency = Annotated[str, mapped_column(CHAR(3), server_default=text("'USD'"))]


def default(value: str | int | bool) -> Any:
    """server_default for a literal: default('active') -> DEFAULT 'active'."""
    if isinstance(value, bool):
        return text("true" if value else "false")
    if isinstance(value, int):
        return text(str(value))
    return text(f"'{value}'")


def fk(target: str, name: str, *, use_alter: bool = False) -> ForeignKey:
    """Named foreign key (names match the canonical SQL exactly)."""
    return ForeignKey(target, name=name, use_alter=use_alter)


def one_of(column: str, values: tuple[str, ...], name: str) -> CheckConstraint:
    """CHECK (column IN ('a','b',...))."""
    allowed = ",".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=name)

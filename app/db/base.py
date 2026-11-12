"""Declarative base for all ORM models.

The canonical schema (docs/ai_law_firm_v1_2_complete_schema.sql) relies on PostgreSQL's own
constraint names (e.g. `users_email_key`, `cases_status_check`). The naming convention below
reproduces those names so the ORM, Alembic and the canonical SQL agree exactly:

- primary keys  -> <table>_pkey                       (PostgreSQL default)
- unique        -> <table>_<col1>_<col2>_key           (PostgreSQL default)
- foreign keys  -> fk_<table>_<column>                 (canonical style; explicit names kept)
- check         -> must be named explicitly            (PostgreSQL's numbering is not derivable)
- indexes       -> ix_<table>_<columns>                (canonical indexes are named explicitly)

An explicit `name=` always wins, except for checks where the name IS the convention.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "pk": "%(table_name)s_pkey",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "ck": "%(constraint_name)s",
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    # Python type -> PostgreSQL type, matching the canonical SQL (text, timestamptz, jsonb, ...).
    type_annotation_map = {  # noqa: RUF012 (SQLAlchemy reads this class attribute)
        str: Text(),
        int: Integer(),
        bool: Boolean(),
        uuid.UUID: Uuid(),
        datetime: DateTime(timezone=True),
        date: Date(),
        Decimal: Numeric(18, 2),
        bytes: LargeBinary(),
        dict[str, Any]: JSONB(),
        list[Any]: JSONB(),
    }

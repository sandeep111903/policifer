"""Seed `fdi_platform.seed_canonical_fields` with the authoritative v2.0 canonical dictionary (93 fields).

Revision ID: 0002_seed_canonical_v2
Revises: 0001_create_fdi_core_schema
Create Date: 2026-12-30

Closes P0-1 from SPRINT_0_3_ARCHITECTURE_REVIEW.md:
- Populates `fdi_platform.seed_canonical_fields` with all 42 EXTRACTED + 11 DERIVED (53 core financial),
  16 CONTEXT, and 24 CASE_INPUT fields (93 total, 100% superset of `neutral-health-ifrs.dmn` inputs).
- Idempotent upsert (`ON CONFLICT (field_id) DO UPDATE`) with `schema_version = 2`.
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

from src.fdi_core.validation.canonical_seed import PLATFORM_CANONICAL_FIELDS

revision = "0002_seed_canonical_v2"
down_revision = "0001_create_fdi_core_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    stmt = sa.text(
        """
        INSERT INTO fdi_platform.seed_canonical_fields (
            field_id, field_class, statement_type, display_name,
            unit, default_synonyms, schema_version
        ) VALUES (
            :field_id, :field_class, :statement_type, :display_name,
            :unit, CAST(:default_synonyms AS jsonb), 2
        )
        ON CONFLICT (field_id) DO UPDATE SET
            field_class = EXCLUDED.field_class,
            statement_type = EXCLUDED.statement_type,
            display_name = EXCLUDED.display_name,
            unit = EXCLUDED.unit,
            default_synonyms = EXCLUDED.default_synonyms,
            schema_version = 2
        """
    )
    conn = op.get_bind()
    for fld in PLATFORM_CANONICAL_FIELDS:
        conn.execute(
            stmt,
            {
                "field_id": fld.field_id,
                "field_class": fld.field_class,
                "statement_type": fld.statement_type,
                "display_name": fld.display_name,
                "unit": fld.unit,
                "default_synonyms": json.dumps({"synonyms": list(fld.default_synonyms)}),
            },
        )


def downgrade() -> None:
    op.execute("DELETE FROM fdi_platform.seed_canonical_fields WHERE schema_version = 2;")

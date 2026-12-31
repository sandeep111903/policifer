"""Add approved structured jurisdiction baseline pack columns & seed NL/UK/DE packs + locked prompts.

Revision ID: 0003_baseline_pack_cols
Revises: 0002_seed_canonical_v2
Create Date: 2026-12-31

Implements the approved Sprint 5 schema extension:
- `fdi_platform.default_dmn_templates`: adds `country_code`, `primary_gaap`, `effective_from`,
  `effective_to`, `source_references`, `release_tag`, `synonym_pack` + `(country_code, primary_gaap)` index.
- `fdi_core.dmn_models`: adds source-template lineage columns `platform_template_version` and
  `platform_release_tag`.
- Seeds all 4 curated platform baseline packs (`neutral-health-ifrs`, `nl-bw2-sbr`, `uk-frs102`, `de-hgb`)
  and 3 platform-locked prompt anchors into `fdi_platform.locked_prompts`.
"""

from __future__ import annotations

import hashlib
import json

import sqlalchemy as sa
from alembic import op

from src.fdi_core.validation.baseline_packs import (
    BASELINE_PACK_SPECS,
    LOCKED_PLATFORM_PROMPTS,
)

revision = "0003_baseline_pack_cols"
down_revision = "0002_seed_canonical_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE fdi_platform.default_dmn_templates
            ADD COLUMN IF NOT EXISTS country_code CHAR(2),
            ADD COLUMN IF NOT EXISTS primary_gaap TEXT NOT NULL DEFAULT 'IFRS',
            ADD COLUMN IF NOT EXISTS effective_from DATE NOT NULL DEFAULT DATE '2026-01-01',
            ADD COLUMN IF NOT EXISTS effective_to DATE,
            ADD COLUMN IF NOT EXISTS source_references JSONB NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN IF NOT EXISTS release_tag TEXT NOT NULL DEFAULT 'v1.0.0',
            ADD COLUMN IF NOT EXISTS synonym_pack JSONB NOT NULL DEFAULT '{}'::jsonb;

        CREATE INDEX IF NOT EXISTS idx_default_dmn_country_gaap
            ON fdi_platform.default_dmn_templates (country_code, primary_gaap);

        ALTER TABLE fdi_core.dmn_models
            ADD COLUMN IF NOT EXISTS platform_template_version INTEGER,
            ADD COLUMN IF NOT EXISTS platform_release_tag TEXT;
        """
    )

    conn = op.get_bind()

    tpl_stmt = sa.text(
        """
        INSERT INTO fdi_platform.default_dmn_templates (
            template_key, version, dmn_xml, xml_sha256,
            country_code, primary_gaap, effective_from, effective_to,
            source_references, release_tag, synonym_pack
        ) VALUES (
            :template_key, :version, :dmn_xml, :xml_sha256,
            :country_code, :primary_gaap, CAST(:effective_from AS date), CAST(:effective_to AS date),
            CAST(:source_references AS jsonb), :release_tag, CAST(:synonym_pack AS jsonb)
        )
        ON CONFLICT (template_key, version) DO UPDATE SET
            dmn_xml = EXCLUDED.dmn_xml,
            xml_sha256 = EXCLUDED.xml_sha256,
            country_code = EXCLUDED.country_code,
            primary_gaap = EXCLUDED.primary_gaap,
            effective_from = EXCLUDED.effective_from,
            effective_to = EXCLUDED.effective_to,
            source_references = EXCLUDED.source_references,
            release_tag = EXCLUDED.release_tag,
            synonym_pack = EXCLUDED.synonym_pack
        """
    )
    for spec in BASELINE_PACK_SPECS:
        xml = spec.load_xml()
        sha = hashlib.sha256(xml.encode("utf-8")).hexdigest()
        conn.execute(
            tpl_stmt,
            {
                "template_key": spec.template_key,
                "version": spec.version,
                "dmn_xml": xml,
                "xml_sha256": sha,
                "country_code": spec.country_code,
                "primary_gaap": spec.primary_gaap,
                "effective_from": spec.effective_from,
                "effective_to": spec.effective_to,
                "source_references": json.dumps(list(spec.source_references)),
                "release_tag": spec.release_tag,
                "synonym_pack": json.dumps({k: list(v) for k, v in spec.synonym_pack.items()}),
            },
        )

    prompt_stmt = sa.text(
        """
        INSERT INTO fdi_platform.locked_prompts (
            prompt_key, tier, country_code, language_code, version, template_text, sha256
        ) VALUES (
            :prompt_key, :tier, :country_code, :language_code, :version, :template_text, :sha256
        )
        ON CONFLICT (prompt_key, version) DO UPDATE SET
            template_text = EXCLUDED.template_text,
            sha256 = EXCLUDED.sha256
        """
    )
    for pr in LOCKED_PLATFORM_PROMPTS:
        text = str(pr["template_text"])
        conn.execute(
            prompt_stmt,
            {
                "prompt_key": pr["prompt_key"],
                "tier": pr["tier"],
                "country_code": pr["country_code"],
                "language_code": pr["language_code"],
                "version": pr["version"],
                "template_text": text,
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            },
        )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM fdi_platform.locked_prompts
        WHERE prompt_key IN (
            'fdi.extraction.table_mapper',
            'fdi.narrative.non_advisory_brief',
            'fdi.policy_rag.citation_grounder'
        );

        DELETE FROM fdi_platform.default_dmn_templates
        WHERE template_key IN ('nl-bw2-sbr', 'uk-frs102', 'de-hgb');

        DROP INDEX IF EXISTS fdi_platform.idx_default_dmn_country_gaap;

        ALTER TABLE fdi_core.dmn_models
            DROP COLUMN IF EXISTS platform_release_tag,
            DROP COLUMN IF EXISTS platform_template_version;

        ALTER TABLE fdi_platform.default_dmn_templates
            DROP COLUMN IF EXISTS synonym_pack,
            DROP COLUMN IF EXISTS release_tag,
            DROP COLUMN IF EXISTS source_references,
            DROP COLUMN IF EXISTS effective_to,
            DROP COLUMN IF EXISTS effective_from,
            DROP COLUMN IF EXISTS primary_gaap,
            DROP COLUMN IF EXISTS country_code;
        """
    )

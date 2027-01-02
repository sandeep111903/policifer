"""Align case_ratios reference bands with Product Plan §1.4 & add prompt_registry immutability trigger.

Revision ID: 0004_neutral_ref_bands
Revises: 0003_baseline_pack_cols
Create Date: 2027-01-02

Implements Sprint 5.5 approved schema updates:
- `fdi_core.case_ratios`: updates `chk_cr_verdict` from PASS/ADVISORY/BREACH/EXEMPT to neutral
  non-verdict reference bands (`NONE`, `WITHIN_REFERENCE`, `ADVISORY_REFERENCE`,
  `OUTSIDE_REFERENCE`, `NOT_APPLICABLE_EXEMPT`, `POLICY_UNDEFINED`) per Product Plan §1.4 (G-06).
- `fdi_core.prompt_registry`: adds BEFORE UPDATE trigger preventing post-creation mutation of
  `template_text`, `sha256`, `prompt_key`, `tier`, or `version` (G-22).
"""

from __future__ import annotations

from alembic import op

revision = "0004_neutral_ref_bands"
down_revision = "0003_baseline_pack_cols"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE fdi_core.case_ratios
            DROP CONSTRAINT IF EXISTS chk_cr_verdict;

        UPDATE fdi_core.case_ratios
        SET threshold_verdict = CASE threshold_verdict
            WHEN 'PASS' THEN 'WITHIN_REFERENCE'
            WHEN 'ADVISORY' THEN 'ADVISORY_REFERENCE'
            WHEN 'BREACH' THEN 'OUTSIDE_REFERENCE'
            WHEN 'EXEMPT' THEN 'NOT_APPLICABLE_EXEMPT'
            ELSE threshold_verdict
        END
        WHERE threshold_verdict IN ('PASS', 'ADVISORY', 'BREACH', 'EXEMPT');

        ALTER TABLE fdi_core.case_ratios
            ADD CONSTRAINT chk_cr_verdict CHECK (
                threshold_verdict IN (
                    'NONE',
                    'WITHIN_REFERENCE',
                    'ADVISORY_REFERENCE',
                    'OUTSIDE_REFERENCE',
                    'NOT_APPLICABLE_EXEMPT',
                    'POLICY_UNDEFINED'
                )
            );

        CREATE OR REPLACE FUNCTION fdi_core.enforce_prompt_immutability()
        RETURNS TRIGGER AS $$
        BEGIN
            IF NEW.template_text IS DISTINCT FROM OLD.template_text
               OR NEW.sha256 IS DISTINCT FROM OLD.sha256
               OR NEW.prompt_key IS DISTINCT FROM OLD.prompt_key
               OR NEW.tier IS DISTINCT FROM OLD.tier
               OR NEW.version IS DISTINCT FROM OLD.version THEN
                RAISE EXCEPTION 'PROMPT_IMMUTABLE: template_text, sha256, prompt_key, tier, and version cannot be modified after creation; create a new version instead.'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;

        DROP TRIGGER IF EXISTS trg_prompt_registry_immutable ON fdi_core.prompt_registry;
        CREATE TRIGGER trg_prompt_registry_immutable
            BEFORE UPDATE ON fdi_core.prompt_registry
            FOR EACH ROW EXECUTE FUNCTION fdi_core.enforce_prompt_immutability();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_prompt_registry_immutable ON fdi_core.prompt_registry;
        DROP FUNCTION IF EXISTS fdi_core.enforce_prompt_immutability();

        ALTER TABLE fdi_core.case_ratios
            DROP CONSTRAINT IF EXISTS chk_cr_verdict;

        UPDATE fdi_core.case_ratios
        SET threshold_verdict = CASE threshold_verdict
            WHEN 'WITHIN_REFERENCE' THEN 'PASS'
            WHEN 'ADVISORY_REFERENCE' THEN 'ADVISORY'
            WHEN 'OUTSIDE_REFERENCE' THEN 'BREACH'
            WHEN 'NOT_APPLICABLE_EXEMPT' THEN 'EXEMPT'
            WHEN 'POLICY_UNDEFINED' THEN 'NONE'
            ELSE threshold_verdict
        END;

        ALTER TABLE fdi_core.case_ratios
            ADD CONSTRAINT chk_cr_verdict CHECK (
                threshold_verdict IN ('NONE', 'PASS', 'ADVISORY', 'BREACH', 'EXEMPT')
            );
        """
    )

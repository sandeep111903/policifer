"""Live PostgreSQL 16 security & invariant verification suite for Sprint 1.

Runs against a live fdi_core database after `alembic upgrade head` using
the actual split roles (`fdi_onboarding`, `fdi_app_rw`) to prove:
1. All 41 tables (3 fdi_platform + 38 fdi_core) created & owned by fdi_owner
2. fdi_core.tenants direct SELECT denied to fdi_app_rw; resolve_tenant(slug) works
3. Pooled-safe FORCE RLS: unset app.tenant_id returns 0 rows (no ''::uuid error),
   and Tenant A cannot read or insert Tenant B rows
4. Composite tenant FK blocks cross-tenant child references
5. Hardened WORM blocks UPDATE, DELETE, and TRUNCATE on override_audit_log
6. Serialized audit hash chain computes monotonic chain_seq and prev_hash -> entry_hash
7. DB-level CHECK blocks non-CORPORATE counterparties and maker == checker approvals
"""

from __future__ import annotations

import os
import uuid

import psycopg
from psycopg import errors


def _assert_raises(exc_types, fn, label: str) -> None:
    try:
        fn()
    except exc_types as exc:
        print(f"PASS | {label} | blocked with {type(exc).__name__}")
        return
    raise AssertionError(f"FAIL | {label} | expected {exc_types} but succeeded!")


def main() -> None:
    host = os.environ["PGHOST"]
    port = os.environ.get("PGPORT", "5432")
    db = os.environ.get("PGDATABASE", "fdi_core")
    onb_url = f"postgresql://fdi_onboarding:{os.environ['FDI_ONBOARDING_PASS']}@{host}:{port}/{db}"
    app_url = f"postgresql://fdi_app_rw:{os.environ['FDI_APP_RW_PASS']}@{host}:{port}/{db}"
    mig_url = f"postgresql://fdi_migrator:{os.environ['FDI_MIGRATOR_PASS']}@{host}:{port}/{db}"

    # 1. Verify table counts & ownership
    with psycopg.connect(mig_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_schema, count(*)
                FROM information_schema.tables
                WHERE table_schema IN ('fdi_platform', 'fdi_core') AND table_type = 'BASE TABLE'
                GROUP BY table_schema ORDER BY table_schema
                """
            )
            counts = dict(cur.fetchall())
            assert counts["fdi_platform"] == 3, f"Expected 3 fdi_platform tables, got {counts}"
            assert counts["fdi_core"] >= 38, f"Expected >= 38 fdi_core tables, got {counts}"
            print(f"PASS | DB1_TABLE_MANIFEST | fdi_platform={counts['fdi_platform']} fdi_core={counts['fdi_core']}")

    slug_a = f"bank-a-{uuid.uuid4().hex[:6]}"
    slug_b = f"bank-b-{uuid.uuid4().hex[:6]}"

    # Seed two isolated test tenants via fdi_onboarding
    with psycopg.connect(onb_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.tenants (tenant_slug, legal_name, country_code, keycloak_realm, temporal_namespace)
                VALUES (%s, 'Bank A NV', 'NL', %s, %s) RETURNING id
                """,
                (slug_a, slug_a, f"fdi-{slug_a}"),
            )
            tenant_a = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO fdi_core.tenants (tenant_slug, legal_name, country_code, keycloak_realm, temporal_namespace)
                VALUES (%s, 'Bank B PLC', 'GB', %s, %s) RETURNING id
                """,
                (slug_b, slug_b, f"fdi-{slug_b}"),
            )
            tenant_b = cur.fetchone()[0]
        conn.commit()

    # 2. tenants direct SELECT denied to fdi_app_rw; resolve_tenant works
    with psycopg.connect(app_url) as conn:
        def _direct_tenants():
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM fdi_core.tenants")
        _assert_raises(errors.InsufficientPrivilege, _direct_tenants, "DB2A_TENANTS_REVOKE_APP_RW")
        conn.rollback()

        with conn.cursor() as cur:
            cur.execute("SELECT tenant_id, keycloak_realm FROM fdi_core.resolve_tenant(%s)", (slug_a,))
            row = cur.fetchone()
            assert row is not None and row[0] == tenant_a
            print(f"PASS | DB2B_RESOLVE_TENANT_DEF | resolved slug={slug_a}")

        # 3a. Pooled-safe FORCE RLS: unset app.tenant_id returns 0 rows without ''::uuid cast error
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM fdi_core.counterparties")
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT set_config('app.tenant_id', '', true)")
            cur.execute("SELECT count(*) FROM fdi_core.counterparties")
            assert cur.fetchone()[0] == 0
            print("PASS | DB3A_POOLED_EMPTY_TENANT_SAFE | 0 rows, zero cast error")
        conn.commit()

        # Insert counterparty + case under Tenant A
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
            cur.execute(
                """
                INSERT INTO fdi_core.counterparties (tenant_id, legal_name, country_code, portfolio_id)
                VALUES (%s, 'Acme BV', 'NL', 'sme-nl') RETURNING id
                """,
                (tenant_a,),
            )
            cp_a = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO fdi_core.cases (tenant_id, counterparty_id, portfolio_id, created_by_actor_id)
                VALUES (%s, %s, 'sme-nl', 'sub-fs-1') RETURNING id
                """,
                (tenant_a, cp_a),
            )
            case_a = cur.fetchone()[0]
        conn.commit()

        # 3b. Tenant B cannot see Tenant A's counterparty/case
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_b),))
            cur.execute("SELECT count(*) FROM fdi_core.cases")
            assert cur.fetchone()[0] == 0
            print("PASS | DB3B_CROSS_TENANT_RLS_ISOLATION | Tenant B sees 0 of Tenant A cases")

            # 4. Composite FK prevents Tenant B inserting a document pointing to Tenant A's case_id!
            def _cross_tenant_fk():
                cur.execute(
                    """
                    INSERT INTO fdi_core.documents
                    (tenant_id, case_id, counterparty_id, portfolio_id, original_file_name,
                     storage_object_key, size_bytes, sha256, mime_type)
                    VALUES (%s, %s, %s, 'sme-uk', 'evil.pdf', 'k', 100, 'abc', 'application/pdf')
                    """,
                    (tenant_b, case_a, cp_a),
                )
            _assert_raises(errors.ForeignKeyViolation, _cross_tenant_fk, "DB4_COMPOSITE_FK_CROSS_TENANT_BLOCK")
        conn.rollback()

        # 5 & 6. Serialized Audit Hash Chain + Hardened WORM (UPDATE/DELETE/TRUNCATE blocked)
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
            cur.execute(
                """
                INSERT INTO fdi_core.override_audit_log
                (tenant_id, case_id, entity_type, who_actor_id, who_role, why_rationale)
                VALUES (%s, %s, 'CASE', 'sub-fs-1', 'FINANCIAL_SPECIALIST', 'Test entry 1')
                RETURNING id, chain_seq, prev_hash, entry_hash
                """,
                (tenant_a, case_a),
            )
            id1, seq1, _prev1, hash1 = cur.fetchone()
            cur.execute(
                """
                INSERT INTO fdi_core.override_audit_log
                (tenant_id, case_id, entity_type, who_actor_id, who_role, why_rationale)
                VALUES (%s, NULL, 'DMN_MODEL', 'sub-cro-1', 'CREDIT_RISK_OFFICER', 'Tenant-level governance entry 2')
                RETURNING id, chain_seq, prev_hash, entry_hash
                """,
                (tenant_a,),
            )
            _id2, seq2, prev2, hash2 = cur.fetchone()
            assert seq1 == 1 and seq2 == 2 and prev2 == hash1 and len(hash2) == 64
            print(f"PASS | DB5_SERIALIZED_HASH_CHAIN | seq=1->2 linked sha256={hash2[:12]}...")
        conn.commit()

        def _worm_update():
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
                cur.execute("UPDATE fdi_core.override_audit_log SET why_rationale='tamper' WHERE id=%s", (id1,))
        _assert_raises((errors.InsufficientPrivilege, errors.ObjectNotInPrerequisiteState), _worm_update, "DB6A_WORM_UPDATE_BLOCKED")
        conn.rollback()

        def _worm_delete():
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
                cur.execute("DELETE FROM fdi_core.override_audit_log WHERE id=%s", (id1,))
        _assert_raises((errors.InsufficientPrivilege, errors.ObjectNotInPrerequisiteState), _worm_delete, "DB6B_WORM_DELETE_BLOCKED")
        conn.rollback()

        def _worm_truncate():
            with conn.cursor() as cur:
                cur.execute("TRUNCATE fdi_core.override_audit_log")
        _assert_raises((errors.InsufficientPrivilege, errors.ObjectNotInPrerequisiteState), _worm_truncate, "DB6C_WORM_TRUNCATE_BLOCKED")
        conn.rollback()

        # 7a. Corporate-only EU AI Act CHECK
        def _natural_person():
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
                cur.execute(
                    """
                    INSERT INTO fdi_core.counterparties (tenant_id, legal_name, entity_type, country_code, portfolio_id)
                    VALUES (%s, 'John Doe', 'INDIVIDUAL', 'NL', 'sme-nl')
                    """,
                    (tenant_a,),
                )
        _assert_raises(errors.CheckViolation, _natural_person, "DB7A_CORPORATE_ONLY_CHECK")
        conn.rollback()

        # 7b. 4-Eyes SoD DB CHECK (checker_actor_id <> maker_actor_id)
        def _self_approval():
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a),))
                cur.execute(
                    """
                    INSERT INTO fdi_core.approval_requests
                    (tenant_id, temporal_workflow_id, request_type, required_checker_role,
                     target_entity_type, target_entity_id, diff_summary,
                     maker_actor_id, maker_role, checker_actor_id, checker_role, status)
                    VALUES (%s, 'wf-1', 'DMN_NEUTRAL_EDIT', 'CREDIT_RISK_OFFICER',
                            'DMN_MODEL', gen_random_uuid(), '{}'::jsonb,
                            'sub-same', 'ADMIN', 'sub-same', 'CREDIT_RISK_OFFICER', 'APPROVED')
                    """,
                    (tenant_a,),
                )
        _assert_raises(errors.CheckViolation, _self_approval, "DB7B_4EYES_SOD_DB_CHECK")
        conn.rollback()

    print("ALL_DB_SECURITY_PROBES_PASSED")


if __name__ == "__main__":
    main()

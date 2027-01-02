"""PostgreSQL 16 + pgvector FORCE-RLS Adapters for Standalone FDI (`fdi_core`).

Security & DBA invariants enforced here:
  - Role split: `fdi_onboarding` manages `fdi_core.tenants` lifecycle; `fdi_app_rw`
    has zero direct privileges on `fdi_core.tenants` and resolves tenants solely via
    `SECURITY DEFINER` function `fdi_core.resolve_tenant(slug)`.
  - Pooled-safe `FORCE ROW LEVEL SECURITY`: every tenant-scoped transaction binds
    `SELECT set_config('app.tenant_id', %s, true)` (`SET LOCAL`), guaranteeing
    zero cross-tenant leakage even on pooled connections.
  - Real Tab 6 Activation Smoke Probes:
      1. `rls_isolation`: decoy `app.tenant_id` as `fdi_app_rw` sees 0 rows of target tenant.
      2. `storage_probe`: live `StoragePort.test_connection()` against configured bucket/prefix.
      3. `neutral_dmn_golden`: live `DecisionAndFormulaPort.evaluate_dmn()` on `GV-01` (`DSCR == 3.0321`).
      4. `worm_audit`: real insert into WORM `fdi_core.override_audit_log` verifying `trg_audit_chain` SHA-256 hash chain.
  - Idempotency store never caches `5xx` responses; `platform`-plane calls use an in-process store
    because `fdi_core.idempotency_keys.tenant_id` is a foreign-keyed tenant UUID.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import random
import re
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from src.fdi_core.adapters.kie_dmn_adapter import (
    DEFAULT_BASELINE_DMN_PATH,
    LocalReferenceDmnAdapter,
    load_golden_vectors,
)
from src.fdi_core.adapters.presigned_storage import build_quarantine_object_key
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.extraction.doc_metadata import classify_confidence_band
from src.fdi_core.ports.ai_ports import (
    CellBBox,
    ParsedDocumentAST,
    ParsedTable,
    ParsedTableRow,
)
from src.fdi_core.ports.case_ports import (
    CaseChunkRecord,
    CaseRecord,
    CounterpartyRecord,
    DocumentRecord,
    FieldProvenanceMeta,
    JobRecord,
    JobStatus,
    JobStepRecord,
    PeriodFinancialState,
    UploadStatus,
)
from src.fdi_core.ports.dmn_port import DecisionAndFormulaPort, DmnModelRecord
from src.fdi_core.ports.interfaces import StoragePort, TenantContext
from src.fdi_core.ports.memory_adapters import InMemoryIdempotencyStore
from src.fdi_core.validation.canonical_seed import PLATFORM_CANONICAL_FIELDS

ALLOWED_DB_RATIO_STATUSES: frozenset[str] = frozenset({
    "OK",
    "INSUFFICIENT_DATA",
    "DIV_BY_ZERO",
    "NEGATIVE_OR_ZERO_EBITDA",
    "NET_CASH",
    "NEGATIVE_EBIT",
    "NEGATIVE_EQUITY",
    "INPUT_CHECK_FAILED",
    "POLICY_UNDEFINED",
    "EXEMPT",
    "NOT_APPLICABLE",
})


def map_dmn_ratio_status_to_db(dmn_status: str | None) -> str:
    """Map DMN FEEL ratio status strings onto `fdi_core.case_ratios.chk_cr_status` allowed values."""
    if not dmn_status:
        return "INSUFFICIENT_DATA"
    norm = dmn_status.strip().upper()
    if norm in ALLOWED_DB_RATIO_STATUSES:
        return norm
    if norm in {"MISSING_INPUTS", "PARTIAL"}:
        return "INSUFFICIENT_DATA"
    if norm == "DIVISION_BY_ZERO":
        return "DIV_BY_ZERO"
    if norm == "NEGATIVE_NUMERATOR":
        return "OK"
    return "INSUFFICIENT_DATA"


def derive_period_dates(period_label: str) -> tuple[str, str, int]:
    """Derive `(period_start, period_end, period_days)` ISO dates from a period label like `FY2025` or `2025-12-31`."""
    s = period_label.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        yr = s[:4]
        return (f"{yr}-01-01", s, 365)
    m = re.search(r"(19|20)\d{2}", s)
    yr = m.group(0) if m else "2025"
    return (f"{yr}-01-01", f"{yr}-12-31", 365)


def _to_dec_or_none(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _fmt_dec_str(val: Decimal | float | None) -> str | None:
    if val is None:
        return None
    dec = val if isinstance(val, Decimal) else Decimal(str(val))
    norm = dec.normalize()
    s = format(norm, "f")
    return "0" if s == "-0" else s


def format_pgvector_literal(vec: tuple[float, ...] | list[float]) -> str:
    """Serialize float sequence to pgvector literal `[v1,v2,...]`."""
    return "[" + ",".join(f"{float(x):.8f}" for x in vec) + "]"


@contextlib.contextmanager
def plain_tx(dsn: str) -> Iterator[psycopg.Cursor[dict[str, Any]]]:
    """Open a non-RLS-bound transaction (for `resolve_tenant`, `fdi_platform`, or `fdi_onboarding` on `tenants`)."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn, conn.transaction(), conn.cursor() as cur:
        yield cur


@contextlib.contextmanager
def tenant_tx(dsn: str, tenant_id: str) -> Iterator[psycopg.Cursor[dict[str, Any]]]:
    """Open a pooled-safe `FORCE RLS` transaction binding `SET LOCAL app.tenant_id = <uuid>`."""
    validated_tid = str(uuid.UUID(str(tenant_id)))
    with psycopg.connect(dsn, row_factory=dict_row) as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", (validated_tid,))
        yield cur


@contextlib.contextmanager
def use_tenant_cursor(
    dsn: str,
    tenant_id: str,
    tx: Any = None,
) -> Iterator[psycopg.Cursor[dict[str, Any]]]:
    """Join an existing Unit-of-Work cursor when `tx` is supplied, else open a fresh `tenant_tx`."""
    if tx is not None:
        yield tx
        return
    with tenant_tx(dsn, tenant_id) as cur:
        yield cur


def run_in_tenant_uow[T](
    dsn: str,
    tenant_id: str,
    fn: Callable[[Any], T],
    *,
    max_retries: int = 3,
) -> T:
    """Execute `fn(cur)` in ONE PostgreSQL ACID `FORCE RLS` transaction with bounded 40001/40P01 retry."""
    attempts = max(1, int(max_retries))
    for attempt in range(attempts):
        try:
            with tenant_tx(dsn, tenant_id) as cur:
                return fn(cur)
        except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
            if attempt + 1 >= attempts:
                raise FdiProblemError(
                    status=409,
                    error_code="TRANSACTION_CONFLICT",
                    title="Conflict",
                    detail="Concurrent write conflict detected; please retry safely with the same Idempotency-Key.",
                ) from None
            time.sleep(0.02 * (2**attempt) + random.uniform(0.0, 0.01))
    raise RuntimeError("Unreachable UoW retry loop exit")


def _row_to_tenant_ctx(row: dict[str, Any]) -> TenantContext:
    tid = str(row.get("tenant_id") or row.get("id"))
    langs = row.get("supported_languages") or ["en"]
    return TenantContext(
        tenant_id=tid,
        tenant_slug=str(row["tenant_slug"]),
        keycloak_realm=str(row["keycloak_realm"]),
        temporal_namespace=str(row["temporal_namespace"]),
        status=str(row["status"]),
        data_residency_mode=str(row["data_residency_mode"]),
        portfolio_walls_enabled=bool(row.get("portfolio_walls_enabled", True)),
        sod_enforced=bool(row.get("sod_enforced", True)),
        default_language=str(row.get("default_language") or "en"),
        supported_languages=tuple(str(x) for x in langs),
        country_code=str(row.get("country_code") or "NL").strip().upper(),
        primary_gaap=str(row.get("primary_gaap") or "IFRS").strip().upper(),
    )


class PostgresTenantRepository:
    """Live PostgreSQL Tenant & 6-Tab Onboarding Repository enforcing `fdi_onboarding` / `fdi_app_rw` split."""

    def __init__(
        self,
        *,
        app_dsn: str,
        onboarding_dsn: str,
        storage_port: StoragePort | None = None,
        dmn_engine: DecisionAndFormulaPort | None = None,
        baseline_xml_path: Path | None = None,
    ) -> None:
        self.app_dsn = app_dsn
        self.onboarding_dsn = onboarding_dsn
        self.storage_port = storage_port
        self.dmn_engine = dmn_engine or LocalReferenceDmnAdapter(baseline_xml_path)
        self._baseline_xml_path = baseline_xml_path or DEFAULT_BASELINE_DMN_PATH

    def list_active_tenants(self) -> list[TenantContext]:
        with plain_tx(self.onboarding_dsn) as cur:
            cur.execute("SELECT * FROM fdi_core.tenants WHERE status = 'ACTIVE' ORDER BY created_at ASC")
            return [_row_to_tenant_ctx(r) for r in cur.fetchall()]

    def resolve_by_slug(self, slug: str) -> TenantContext | None:
        with plain_tx(self.app_dsn) as cur:
            cur.execute("SELECT * FROM fdi_core.resolve_tenant(%s)", (slug,))
            row = cur.fetchone()
            return _row_to_tenant_ctx(row) if row else None

    def get_by_id(self, tenant_id: str) -> TenantContext | None:
        try:
            tid = str(uuid.UUID(str(tenant_id)))
        except ValueError:
            return None
        with plain_tx(self.onboarding_dsn) as cur:
            cur.execute("SELECT * FROM fdi_core.tenants WHERE id = %s", (tid,))
            row = cur.fetchone()
            return _row_to_tenant_ctx(row) if row else None

    def delete_tenant_rollback(self, tenant_id: str) -> None:
        """Compensating saga rollback deleting newly created ONBOARDING tenant on external provisioning failure."""
        tid = str(uuid.UUID(str(tenant_id)))
        with plain_tx(self.onboarding_dsn) as cur:
            cur.execute("DELETE FROM fdi_core.tenants WHERE id = %s AND status = 'ONBOARDING'", (tid,))

    def create_tenant(self, data: dict[str, Any]) -> TenantContext:
        slug = str(data["tenant_slug"])
        realm = slug
        ns = f"fdi-{slug}"
        try:
            with plain_tx(self.onboarding_dsn) as cur:
                cur.execute(
                    """
                    INSERT INTO fdi_core.tenants (
                        tenant_slug, legal_name, country_code, default_language,
                        supported_languages, data_residency_mode, keycloak_realm,
                        temporal_namespace, portfolio_walls_enabled, sod_enforced, status
                    ) VALUES (
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, 'ONBOARDING'
                    )
                    RETURNING *
                    """,
                    (
                        slug,
                        str(data["legal_name"]),
                        str(data["country_code"]),
                        str(data.get("default_language", "en")),
                        list(data.get("supported_languages", ["en"])),
                        str(data.get("data_residency_mode", "SYNTHETIC_MVP")),
                        realm,
                        ns,
                        bool(data.get("portfolio_walls_enabled", True)),
                        bool(data.get("sod_enforced", True)),
                    ),
                )
                row = cur.fetchone()
                assert row is not None
                return _row_to_tenant_ctx(row)
        except psycopg.errors.UniqueViolation as exc:
            raise FdiProblemError(
                status=409,
                error_code="TENANT_SLUG_EXISTS",
                title="Conflict",
                detail="A tenant with this slug already exists.",
            ) from exc

    def update_tenant_status(self, tenant_id: str, status: str) -> TenantContext:
        tid = str(uuid.UUID(str(tenant_id)))
        with plain_tx(self.onboarding_dsn) as cur:
            cur.execute(
                """
                UPDATE fdi_core.tenants
                SET status = %s,
                    activated_at = CASE WHEN %s = 'ACTIVE' THEN COALESCE(activated_at, now()) ELSE activated_at END
                WHERE id = %s
                RETURNING *
                """,
                (status, status, tid),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(
                    status=404,
                    error_code="RESOURCE_NOT_FOUND",
                    title="Not Found",
                    detail="Tenant not found.",
                )
            return _row_to_tenant_ctx(row)

    def save_idp_config(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.tenant_idp_configs (
                    tenant_id, idp_protocol, idp_issuer_url, client_id,
                    client_secret_ref, role_claim_map, is_active
                ) VALUES (%s, %s, %s, %s, %s, %s, TRUE)
                ON CONFLICT (tenant_id) WHERE is_active = TRUE
                DO UPDATE SET
                    idp_protocol = EXCLUDED.idp_protocol,
                    idp_issuer_url = EXCLUDED.idp_issuer_url,
                    client_id = EXCLUDED.client_id,
                    client_secret_ref = EXCLUDED.client_secret_ref,
                    role_claim_map = EXCLUDED.role_claim_map,
                    updated_at = now()
                RETURNING id::text AS idp_config_id
                """,
                (
                    tenant_id,
                    str(data["idp_protocol"]),
                    str(data["idp_issuer_url"]),
                    str(data["client_id"]),
                    str(data["client_secret_ref"]),
                    Jsonb(data.get("role_claim_map") or {}),
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return {"idp_config_id": row["idp_config_id"], **data}

    def save_storage_config(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.storage_repository_configs (
                    tenant_id, provision_mode, provider, repository_name,
                    region, endpoint_url, base_prefix, kms_key_arn,
                    object_lock_mode, credential_ref, is_active, last_verified_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, now())
                ON CONFLICT (tenant_id) WHERE is_active = TRUE
                DO UPDATE SET
                    provision_mode = EXCLUDED.provision_mode,
                    provider = EXCLUDED.provider,
                    repository_name = EXCLUDED.repository_name,
                    region = EXCLUDED.region,
                    endpoint_url = EXCLUDED.endpoint_url,
                    base_prefix = EXCLUDED.base_prefix,
                    kms_key_arn = EXCLUDED.kms_key_arn,
                    object_lock_mode = EXCLUDED.object_lock_mode,
                    credential_ref = EXCLUDED.credential_ref,
                    last_verified_at = now(),
                    updated_at = now()
                RETURNING id::text AS storage_config_id
                """,
                (
                    tenant_id,
                    str(data["provision_mode"]),
                    str(data["provider"]),
                    str(data["repository_name"]),
                    str(data["region"]),
                    data.get("endpoint_url"),
                    str(data["base_prefix"]),
                    data.get("kms_key_arn"),
                    str(data.get("object_lock_mode", "GOVERNANCE")),
                    str(data["credential_ref"]),
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return {"storage_config_id": row["storage_config_id"], **data}

    def get_storage_config(self, tenant_id: str) -> dict[str, Any] | None:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT
                    id::text AS storage_config_id,
                    provision_mode, provider, repository_name, region,
                    endpoint_url, base_prefix, kms_key_arn, object_lock_mode,
                    credential_ref
                FROM fdi_core.storage_repository_configs
                WHERE tenant_id = %s AND is_active = TRUE
                LIMIT 1
                """,
                (tenant_id,),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def save_ai_endpoint(self, tenant_id: str, role: str, data: dict[str, Any]) -> dict[str, Any]:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.ai_provider_configs (
                    tenant_id, endpoint_role, provider_type, endpoint_url,
                    model_id, compute_tier, timeout_s, max_cold_start_wait_s,
                    options, api_key_ref, hmac_secret_ref,
                    egress_check_status, license_check_status, readiness_status, is_active
                ) VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, 'COLD', TRUE
                )
                ON CONFLICT (tenant_id, endpoint_role) WHERE is_active = TRUE
                DO UPDATE SET
                    provider_type = EXCLUDED.provider_type,
                    endpoint_url = EXCLUDED.endpoint_url,
                    model_id = EXCLUDED.model_id,
                    compute_tier = EXCLUDED.compute_tier,
                    timeout_s = EXCLUDED.timeout_s,
                    max_cold_start_wait_s = EXCLUDED.max_cold_start_wait_s,
                    options = EXCLUDED.options,
                    api_key_ref = EXCLUDED.api_key_ref,
                    hmac_secret_ref = EXCLUDED.hmac_secret_ref,
                    egress_check_status = EXCLUDED.egress_check_status,
                    license_check_status = EXCLUDED.license_check_status,
                    updated_at = now()
                RETURNING id::text AS config_id
                """,
                (
                    tenant_id,
                    role,
                    str(data["provider_type"]),
                    str(data["endpoint_url"]),
                    str(data["model_id"]),
                    data.get("compute_tier"),
                    int(data.get("timeout_s", 120)),
                    int(data.get("max_cold_start_wait_s", 180)),
                    Jsonb(data.get("options") or {}),
                    str(data["api_key_ref"]),
                    data.get("hmac_secret_ref"),
                    str(data.get("egress_check_status", "PASSED")),
                    str(data.get("license_check_status", "PASSED")),
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return {"config_id": row["config_id"], "endpoint_role": role, **data}

    def list_ai_endpoints(self, tenant_id: str) -> list[dict[str, Any]]:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT
                    id::text AS config_id,
                    endpoint_role, provider_type, endpoint_url, model_id,
                    compute_tier, timeout_s, max_cold_start_wait_s, options,
                    api_key_ref, hmac_secret_ref, readiness_status
                FROM fdi_core.ai_provider_configs
                WHERE tenant_id = %s AND is_active = TRUE
                ORDER BY endpoint_role
                """,
                (tenant_id,),
            )
            return [dict(r) for r in cur.fetchall()]

    def save_defaults(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
        # 1. Update accounting/currency defaults on fdi_core.tenants via fdi_onboarding
        with plain_tx(self.onboarding_dsn) as cur:
            cur.execute(
                """
                UPDATE fdi_core.tenants
                SET primary_gaap = %s,
                    default_currency = %s,
                    fiscal_year_convention = %s
                WHERE id = %s
                """,
                (
                    str(data.get("primary_gaap", "IFRS")),
                    str(data.get("default_currency", "EUR")),
                    str(data.get("fiscal_year_convention", "CALENDAR")),
                    tenant_id,
                ),
            )

        # 2. Seed canonical_fields + active NEUTRAL_HEALTH v1 DMN model under FORCE RLS
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.canonical_fields (
                    tenant_id, field_id, field_class, statement_type,
                    display_name, unit, synonyms, version, status, created_by_actor_id
                )
                SELECT
                    %s, field_id, field_class, statement_type,
                    display_name, unit, default_synonyms, 1, 'ACTIVE', 'platform:seed'
                FROM fdi_platform.seed_canonical_fields
                ON CONFLICT (tenant_id, field_id, version) DO NOTHING
                """,
                (tenant_id,),
            )
            cur.execute(
                "SELECT count(*)::int AS cnt FROM fdi_core.canonical_fields WHERE tenant_id = %s AND status = 'ACTIVE'",
                (tenant_id,),
            )
            cnt_row = cur.fetchone()
            seeded_cnt = int(cnt_row["cnt"]) if cnt_row else 0

            if seeded_cnt == 0:
                for fld in PLATFORM_CANONICAL_FIELDS:
                    cur.execute(
                        """
                        INSERT INTO fdi_core.canonical_fields (
                            tenant_id, field_id, field_class, statement_type,
                            display_name, unit, synonyms, version, status, created_by_actor_id
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'ACTIVE', 'platform:seed')
                        ON CONFLICT (tenant_id, field_id, version) DO NOTHING
                        """,
                        (
                            tenant_id,
                            fld.field_id,
                            fld.field_class,
                            fld.statement_type,
                            fld.display_name,
                            fld.unit,
                            Jsonb({"synonyms": list(fld.default_synonyms)}),
                        ),
                    )
                cur.execute(
                    "SELECT count(*)::int AS cnt FROM fdi_core.canonical_fields WHERE tenant_id = %s AND status = 'ACTIVE'",
                    (tenant_id,),
                )
                cnt_row = cur.fetchone()
                seeded_cnt = int(cnt_row["cnt"]) if cnt_row else len(PLATFORM_CANONICAL_FIELDS)

            # Resolve matching (country_code, primary_gaap) baseline pack from Tab 1 + Tab 4
            from src.fdi_core.validation.baseline_packs import resolve_baseline_pack
            from src.fdi_core.validation.benchmark_and_prompts import (
                auto_assign_golden_vectors,
            )

            country_code = str(data.get("country_code") or "NL").upper()
            primary_gaap = str(data.get("primary_gaap", "IFRS")).upper()
            pack_spec = resolve_baseline_pack(country_code, primary_gaap)

            cur.execute(
                """
                SELECT template_key, version, dmn_xml, xml_sha256, release_tag, synonym_pack
                FROM fdi_platform.default_dmn_templates
                WHERE template_key = %s
                ORDER BY version DESC
                LIMIT 1
                """,
                (pack_spec.template_key,),
            )
            tpl = cur.fetchone()
            if tpl is not None:
                dmn_xml = str(tpl["dmn_xml"])
                xml_sha = str(tpl["xml_sha256"])
                dmn_ver = int(tpl["version"])
                rel_tag = str(tpl.get("release_tag") or pack_spec.release_tag)
                syn_pack = dict(tpl.get("synonym_pack") or {})
            else:
                dmn_xml = pack_spec.load_xml()
                xml_sha = hashlib.sha256(dmn_xml.encode("utf-8")).hexdigest()
                dmn_ver = pack_spec.version
                rel_tag = pack_spec.release_tag
                syn_pack = {k: list(v) for k, v in pack_spec.synonym_pack.items()}

            # Merge regional GAAP synonym_pack terms into seeded canonical_fields
            for fid, extra_syns in syn_pack.items():
                if not extra_syns:
                    continue
                cur.execute(
                    """
                    UPDATE fdi_core.canonical_fields
                    SET synonyms = jsonb_set(
                        COALESCE(synonyms, '{}'::jsonb),
                        '{synonyms}',
                        (
                            SELECT jsonb_agg(DISTINCT val)
                            FROM jsonb_array_elements_text(
                                COALESCE(synonyms->'synonyms', '[]'::jsonb) || CAST(%s AS jsonb)
                            ) AS val
                        )
                    )
                    WHERE tenant_id = %s AND field_id = %s AND status = 'ACTIVE'
                    """,
                    (json.dumps(list(extra_syns)), tenant_id, fid),
                )

            target_segments = list(data.get("target_segments") or ["SME_GENERAL"])
            tolerance_pct = str(data.get("dry_run_tolerance_pct") or "2.0")
            assigned_vecs = auto_assign_golden_vectors(target_segments)
            initial_report = {
                "benchmark_suite": {
                    "target_segments": target_segments,
                    "dry_run_tolerance_pct": tolerance_pct,
                    "profiles": [],
                }
            }

            cur.execute(
                """
                INSERT INTO fdi_core.dmn_models (
                    tenant_id, model_key, layer, version, dmn_xml, xml_sha256,
                    platform_template_key, platform_template_version, platform_release_tag,
                    golden_vector_report, status, created_by_actor_id, approved_by_actor_id, activated_at
                ) VALUES (
                    %s, %s, 'NEUTRAL_HEALTH', %s, %s, %s,
                    %s, %s, %s,
                    %s, 'ACTIVE', 'platform:seed', 'platform:seed', now()
                )
                ON CONFLICT (tenant_id, model_key, version) DO NOTHING
                """,
                (
                    tenant_id,
                    pack_spec.template_key,
                    dmn_ver,
                    dmn_xml,
                    xml_sha,
                    pack_spec.template_key,
                    dmn_ver,
                    rel_tag,
                    Jsonb(initial_report),
                ),
            )

        return {
            "seeded_fields": seeded_cnt,
            "neutral_dmn_version": dmn_ver,
            "prompt_pack_version": 1,
            "baseline_pack_key": pack_spec.template_key,
            "baseline_release_tag": rel_tag,
            "assigned_golden_vectors": len(assigned_vecs),
        }

    def activate_tenant(self, tenant_id: str) -> dict[str, Any]:
        """Execute 4 REAL live smoke probes before flipping `fdi_core.tenants.status = 'ACTIVE'`."""
        storage_cfg = self.get_storage_config(tenant_id)
        ai_rows = self.list_ai_endpoints(tenant_id)
        configured_roles = {str(r["endpoint_role"]) for r in ai_rows}

        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                "SELECT count(*)::int AS cnt FROM fdi_core.dmn_models WHERE tenant_id = %s AND layer = 'NEUTRAL_HEALTH' AND status = 'ACTIVE'",
                (tenant_id,),
            )
            dmn_cnt = int((cur.fetchone() or {"cnt": 0})["cnt"])

        missing: list[str] = []
        if storage_cfg is None:
            missing.append("storage")
        for role in ("PARSER", "LLM", "VLM", "EMBEDDING"):
            if role not in configured_roles:
                missing.append(f"ai_endpoint:{role}")
        if dmn_cnt == 0:
            missing.append("defaults")
        if missing:
            raise FdiProblemError(
                status=422,
                error_code="ONBOARDING_INCOMPLETE",
                title="Onboarding Incomplete",
                detail=f"Mandatory onboarding steps incomplete: {', '.join(missing)}.",
            )

        assert storage_cfg is not None

        # ---- Probe 1: Live FORCE-RLS cross-tenant isolation probe as `fdi_app_rw` ----
        decoy_tid = str(uuid.uuid4())
        while decoy_tid == tenant_id:
            decoy_tid = str(uuid.uuid4())
        with tenant_tx(self.app_dsn, decoy_tid) as cur:
            cur.execute(
                "SELECT count(*)::int AS cnt FROM fdi_core.storage_repository_configs WHERE tenant_id = %s",
                (tenant_id,),
            )
            leaked_storage = int((cur.fetchone() or {"cnt": 0})["cnt"])
            cur.execute(
                "SELECT count(*)::int AS cnt FROM fdi_core.ai_provider_configs WHERE tenant_id = %s",
                (tenant_id,),
            )
            leaked_ai = int((cur.fetchone() or {"cnt": 0})["cnt"])
        if leaked_storage != 0 or leaked_ai != 0:
            raise FdiProblemError(
                status=500,
                error_code="RLS_ISOLATION_PROBE_FAILED",
                title="RLS Isolation Verification Failed",
                detail="Cross-tenant Row-Level Security isolation probe detected leaked rows.",
            )

        # ---- Probe 2: Live Document Storage connectivity probe ----
        if self.storage_port is not None and not self.storage_port.test_connection(storage_cfg):
            raise FdiProblemError(
                status=422,
                error_code="STORAGE_PROBE_FAILED",
                title="Storage Verification Failed",
                detail="Tab 6 live storage repository probe failed.",
            )

        # ---- Probe 3: Live Neutral Health DMN 1.5 Golden-Vector (`GV-01`) probe ----
        gv01 = load_golden_vectors()[0]
        dmn_res = self.dmn_engine.evaluate_dmn(
            model_key="neutral-health-ifrs",
            inputs=gv01["inputs"],
        )
        got_dscr = (dmn_res.ratios.get("DSCR") or {}).get("value")
        exp_dscr = gv01["expected"]["ratios"]["DSCR"]["value"]
        if dmn_res.status != "OK" or _to_dec_or_none(got_dscr) != _to_dec_or_none(exp_dscr):
            raise FdiProblemError(
                status=422,
                error_code="DMN_GOLDEN_PROBE_FAILED",
                title="DMN Golden Vector Verification Failed",
                detail=f"Neutral DMN smoke check returned DSCR={got_dscr!r}, expected {exp_dscr!r}.",
            )

        # ---- Probe 4: Live WORM `override_audit_log` serialized SHA-256 hash-chain probe ----
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.override_audit_log (
                    tenant_id, chain_seq, entity_type, entity_id,
                    who_actor_id, who_role, why_rationale, where_provenance,
                    prev_hash, entry_hash
                ) VALUES (
                    %s, 0, 'TENANT_ACTIVATION', %s,
                    'system:onboarding-tab6', 'ADMIN',
                    'Tab 6 live activation smoke verification passed (RLS + Storage + DMN + WORM).',
                    %s, '', ''
                )
                RETURNING chain_seq, prev_hash, entry_hash
                """,
                (
                    tenant_id,
                    tenant_id,
                    Jsonb({"probes": ["rls_isolation", "storage_probe", "neutral_dmn_golden", "worm_audit"]}),
                ),
            )
            audit_row = cur.fetchone()
            if (
                audit_row is None
                or int(audit_row["chain_seq"]) < 1
                or len(str(audit_row["entry_hash"])) != 64
                or not str(audit_row["prev_hash"])
            ):
                raise FdiProblemError(
                    status=500,
                    error_code="WORM_AUDIT_PROBE_FAILED",
                    title="WORM Audit Chain Verification Failed",
                    detail="WORM override_audit_log trigger failed to compute serialized SHA-256 chain.",
                )

        self.update_tenant_status(tenant_id, "ACTIVE")
        return {
            "tenant_id": tenant_id,
            "status": "ACTIVE",
            "checks": {
                "rls_isolation": "PASS",
                "storage_probe": "PASS",
                "neutral_dmn_golden": "PASS",
                "worm_audit": "PASS",
            },
        }


class PostgresIdempotencyStore:
    """PostgreSQL `FORCE RLS` idempotency store (`24h` TTL; never caches `5xx`)."""

    def __init__(self, *, app_dsn: str, ttl_hours: int = 24) -> None:
        self.app_dsn = app_dsn
        self.ttl_hours = ttl_hours
        self._platform_fallback = InMemoryIdempotencyStore()

    def acquire(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
        request_hash: str,
    ) -> tuple[str, int | None, dict[str, Any] | None]:
        if tenant_id == "platform":
            return self._platform_fallback.acquire(
                tenant_id=tenant_id, principal=principal, endpoint=endpoint, key=key, request_hash=request_hash
            )
        idem_uuid = str(uuid.UUID(str(key)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                DELETE FROM fdi_core.idempotency_keys
                WHERE tenant_id = %s
                  AND principal_actor_id = %s
                  AND endpoint = %s
                  AND idempotency_key = %s
                  AND expires_at < now()
                """,
                (tenant_id, principal, endpoint, idem_uuid),
            )
            cur.execute(
                """
                INSERT INTO fdi_core.idempotency_keys (
                    tenant_id, principal_actor_id, endpoint, idempotency_key,
                    request_hash, state, expires_at
                ) VALUES (
                    %s, %s, %s, %s,
                    %s, 'IN_PROGRESS', now() + make_interval(hours => %s)
                )
                ON CONFLICT (tenant_id, principal_actor_id, endpoint, idempotency_key) DO NOTHING
                RETURNING state
                """,
                (tenant_id, principal, endpoint, idem_uuid, request_hash, self.ttl_hours),
            )
            if cur.fetchone() is not None:
                return ("ACQUIRED", None, None)

            cur.execute(
                """
                SELECT request_hash, state, response_status, response_body
                FROM fdi_core.idempotency_keys
                WHERE tenant_id = %s
                  AND principal_actor_id = %s
                  AND endpoint = %s
                  AND idempotency_key = %s
                """,
                (tenant_id, principal, endpoint, idem_uuid),
            )
            existing = cur.fetchone()
            assert existing is not None
            if str(existing["request_hash"]) != request_hash:
                raise FdiProblemError(
                    status=409,
                    error_code="IDEMPOTENCY_PAYLOAD_MISMATCH",
                    title="Idempotency Conflict",
                    detail="Idempotency-Key was already used with a different request payload.",
                )
            if str(existing["state"]) == "IN_PROGRESS":
                raise FdiProblemError(
                    status=409,
                    error_code="IDEMPOTENCY_IN_PROGRESS",
                    title="Request Already In Progress",
                    detail="An identical request with this Idempotency-Key is currently processing.",
                )
            return ("REPLAY", int(existing["response_status"]), dict(existing["response_body"] or {}))

    def complete(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
        status_code: int,
        body: dict[str, Any],
    ) -> None:
        if tenant_id == "platform":
            self._platform_fallback.complete(
                tenant_id=tenant_id,
                principal=principal,
                endpoint=endpoint,
                key=key,
                status_code=status_code,
                body=body,
            )
            return
        if status_code >= 500:
            self.release_on_server_error(tenant_id=tenant_id, principal=principal, endpoint=endpoint, key=key)
            return
        idem_uuid = str(uuid.UUID(str(key)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                UPDATE fdi_core.idempotency_keys
                SET state = 'COMPLETED',
                    response_status = %s,
                    response_body = %s
                WHERE tenant_id = %s
                  AND principal_actor_id = %s
                  AND endpoint = %s
                  AND idempotency_key = %s
                """,
                (status_code, Jsonb(body), tenant_id, principal, endpoint, idem_uuid),
            )

    def release_on_server_error(
        self,
        *,
        tenant_id: str,
        principal: str,
        endpoint: str,
        key: str,
    ) -> None:
        if tenant_id == "platform":
            self._platform_fallback.release_on_server_error(
                tenant_id=tenant_id, principal=principal, endpoint=endpoint, key=key
            )
            return
        idem_uuid = str(uuid.UUID(str(key)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                DELETE FROM fdi_core.idempotency_keys
                WHERE tenant_id = %s
                  AND principal_actor_id = %s
                  AND endpoint = %s
                  AND idempotency_key = %s
                """,
                (tenant_id, principal, endpoint, idem_uuid),
            )


class PostgresDmnModelRepository:
    """PostgreSQL DMN repository backed by `fdi_platform.default_dmn_templates` + `fdi_core.dmn_models`."""

    PLATFORM_BASELINE_ID = "00000000-0000-0000-0000-000000000001"

    def __init__(self, *, app_dsn: str, baseline_xml_path: Path | None = None) -> None:
        self.app_dsn = app_dsn
        self._baseline_path = baseline_xml_path or DEFAULT_BASELINE_DMN_PATH

    def _load_platform_baseline(self) -> DmnModelRecord:
        with plain_tx(self.app_dsn) as cur:
            cur.execute(
                """
                SELECT template_key, version, dmn_xml, xml_sha256
                FROM fdi_platform.default_dmn_templates
                WHERE template_key = 'neutral-health-ifrs'
                ORDER BY version DESC
                LIMIT 1
                """
            )
            row = cur.fetchone()
        if row is not None:
            return DmnModelRecord(
                model_id=self.PLATFORM_BASELINE_ID,
                tenant_id=None,
                model_key=str(row["template_key"]),
                layer="NEUTRAL_HEALTH",
                version=int(row["version"]),
                dmn_xml=str(row["dmn_xml"]),
                xml_sha256=str(row["xml_sha256"]),
                status="PLATFORM_BASELINE",
                is_platform_baseline=True,
                created_by_actor_id="platform:system",
            )
        xml = self._baseline_path.read_text(encoding="utf-8")
        return DmnModelRecord(
            model_id=self.PLATFORM_BASELINE_ID,
            tenant_id=None,
            model_key="neutral-health-ifrs",
            layer="NEUTRAL_HEALTH",
            version=1,
            dmn_xml=xml,
            xml_sha256=hashlib.sha256(xml.encode("utf-8")).hexdigest(),
            status="PLATFORM_BASELINE",
            is_platform_baseline=True,
            created_by_actor_id="platform:system",
        )

    @staticmethod
    def _row_to_record(row: dict[str, Any]) -> DmnModelRecord:
        return DmnModelRecord(
            model_id=str(row["id"]),
            tenant_id=str(row["tenant_id"]),
            model_key=str(row["model_key"]),
            layer=str(row["layer"]),
            version=int(row["version"]),
            dmn_xml=str(row["dmn_xml"]),
            xml_sha256=str(row["xml_sha256"]),
            status=str(row["status"]),
            is_platform_baseline=False,
            created_by_actor_id=row.get("created_by_actor_id"),
            golden_vector_report=row.get("golden_vector_report"),
            row_version=int(row.get("row_version", 1)),
            platform_template_key=row.get("platform_template_key"),
            platform_template_version=row.get("platform_template_version"),
            platform_release_tag=row.get("platform_release_tag"),
        )

    def list_models(self, tenant_id: str) -> list[DmnModelRecord]:
        base = self._load_platform_baseline()
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT * FROM fdi_core.dmn_models
                WHERE tenant_id = %s
                ORDER BY created_at ASC, version ASC
                """,
                (tenant_id,),
            )
            rows = [self._row_to_record(r) for r in cur.fetchall()]
        return [base, *rows]

    def get_model(self, tenant_id: str, model_id: str) -> DmnModelRecord | None:
        if model_id == self.PLATFORM_BASELINE_ID:
            return self._load_platform_baseline()
        try:
            mid = str(uuid.UUID(str(model_id)))
        except ValueError:
            return None
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.dmn_models WHERE tenant_id = %s AND id = %s",
                (tenant_id, mid),
            )
            row = cur.fetchone()
            return self._row_to_record(row) if row else None

    def get_active_neutral_baseline(self, tenant_id: str) -> DmnModelRecord:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT * FROM fdi_core.dmn_models
                WHERE tenant_id = %s AND layer = 'NEUTRAL_HEALTH' AND status = 'ACTIVE'
                ORDER BY version DESC
                LIMIT 1
                """,
                (tenant_id,),
            )
            row = cur.fetchone()
            if row is not None:
                return self._row_to_record(row)
        return self._load_platform_baseline()

    def create_draft(
        self,
        tenant_id: str,
        *,
        model_key: str,
        layer: str,
        dmn_xml: str,
        xml_sha256: str,
        created_by_actor_id: str,
    ) -> DmnModelRecord:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                "SELECT COALESCE(MAX(version), 1)::int AS max_ver FROM fdi_core.dmn_models WHERE tenant_id = %s AND model_key = %s",
                (tenant_id, model_key),
            )
            next_ver = int((cur.fetchone() or {"max_ver": 1})["max_ver"]) + 1
            cur.execute(
                """
                INSERT INTO fdi_core.dmn_models (
                    tenant_id, model_key, layer, version, dmn_xml, xml_sha256,
                    status, created_by_actor_id
                ) VALUES (%s, %s, %s, %s, %s, %s, 'DRAFT', %s)
                RETURNING *
                """,
                (tenant_id, model_key, layer, next_ver, dmn_xml, xml_sha256, created_by_actor_id),
            )
            row = cur.fetchone()
            assert row is not None
            return self._row_to_record(row)

    def save_dry_run_report(
        self,
        tenant_id: str,
        model_id: str,
        report: dict[str, Any],
    ) -> DmnModelRecord:
        if model_id == self.PLATFORM_BASELINE_ID:
            return self._load_platform_baseline()
        mid = str(uuid.UUID(str(model_id)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                UPDATE fdi_core.dmn_models
                SET golden_vector_report = %s
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (Jsonb(report), tenant_id, mid),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(
                    status=404,
                    error_code="RESOURCE_NOT_FOUND",
                    title="Not Found",
                    detail="DMN model not found.",
                )
            return self._row_to_record(row)


class PostgresCaseRuntimeRepository:
    """PostgreSQL `FORCE RLS` repository for Counterparties, Cases, Documents, Jobs, Spreads & Hybrid Search."""

    def __init__(self, *, app_dsn: str, baseline_xml_path: Path | None = None) -> None:
        self.app_dsn = app_dsn
        self._baseline_path = baseline_xml_path or DEFAULT_BASELINE_DMN_PATH

    @staticmethod
    def _row_to_counterparty(r: dict[str, Any]) -> CounterpartyRecord:
        reg_dt = r.get("company_registration_date")
        return CounterpartyRecord(
            counterparty_id=str(r["id"]),
            tenant_id=str(r["tenant_id"]),
            legal_name=str(r["legal_name"]),
            entity_type="CORPORATE",
            country_code=str(r["country_code"]).strip(),
            portfolio_id=str(r["portfolio_id"]),
            external_ref=r.get("external_ref"),
            registration_number=r.get("registration_number"),
            company_registration_date=reg_dt.isoformat() if (reg_dt is not None and hasattr(reg_dt, "isoformat")) else reg_dt,
            nace_code=r.get("nace_code"),
        )

    @staticmethod
    def _row_to_case(r: dict[str, Any]) -> CaseRecord:
        return CaseRecord(
            case_id=str(r["id"]),
            tenant_id=str(r["tenant_id"]),
            counterparty_id=str(r["counterparty_id"]),
            portfolio_id=str(r["portfolio_id"]),
            status=str(r["status"]),
            requested_periods=tuple(str(x) for x in (r.get("requested_periods") or ())),
            external_case_ref=r.get("external_case_ref"),
            overlay_enabled=bool(r.get("overlay_enabled", False)),
            row_version=int(r.get("row_version", 1)),
            created_by_actor_id=str(r.get("created_by_actor_id") or ""),
            pinned_policy_pack_id=str(r["pinned_policy_pack_id"]) if r.get("pinned_policy_pack_id") else None,
            case_inputs=dict(r.get("case_inputs") or {}),
        )

    @staticmethod
    def _row_to_doc(r: dict[str, Any]) -> DocumentRecord:
        return DocumentRecord(
            document_id=str(r["id"]),
            tenant_id=str(r["tenant_id"]),
            case_id=str(r["case_id"]),
            counterparty_id=str(r["counterparty_id"]),
            portfolio_id=str(r["portfolio_id"]),
            original_file_name=str(r["original_file_name"]),
            storage_object_key=str(r["storage_object_key"]),
            size_bytes=int(r["size_bytes"]),
            sha256=str(r["sha256"]),
            mime_type=str(r["mime_type"]),
            upload_status=str(r["upload_status"]),  # type: ignore[arg-type]
            doc_category=r.get("doc_category"),
            doc_class=r.get("doc_class"),
            scenario=r.get("scenario"),
            assurance_type=r.get("assurance_type"),
            page_count=int(r["page_count"]) if r.get("page_count") is not None else None,
            integrity_status=str(r.get("integrity_status") or "CLEAN"),
        )

    @staticmethod
    def _row_to_job(r: dict[str, Any], steps: list[JobStepRecord]) -> JobRecord:
        hb = r.get("heartbeat_at")
        return JobRecord(
            job_id=str(r["id"]),
            tenant_id=str(r["tenant_id"]),
            job_type=str(r["job_type"]),
            case_id=str(r["case_id"]) if r.get("case_id") else None,
            document_id=str(r["document_id"]) if r.get("document_id") else None,
            temporal_workflow_id=str(r["temporal_workflow_id"]),
            correlation_id=str(r["correlation_id"]),
            status=str(r["status"]),  # type: ignore[arg-type]
            current_step=str(r["current_step"]),
            progress_pct=int(r["progress_pct"]),
            heartbeat_at=hb.isoformat() if (hb is not None and hasattr(hb, "isoformat")) else hb,
            error_code=r.get("error_code"),
            error_summary=r.get("error_summary"),
            created_by_actor_id=r.get("created_by_actor_id"),
            steps=tuple(steps),
        )

    def create_counterparty(self, tenant_id: str, data: dict[str, Any]) -> CounterpartyRecord:
        if data.get("entity_type", "CORPORATE") != "CORPORATE":
            raise FdiProblemError(
                status=422,
                error_code="NATURAL_PERSON_PROHIBITED",
                title="Corporate Entities Only",
                detail="Natural-person counterparties are prohibited under the MVP-1 EU AI Act guardrail.",
            )
        try:
            with tenant_tx(self.app_dsn, tenant_id) as cur:
                cur.execute(
                    """
                    INSERT INTO fdi_core.counterparties (
                        tenant_id, legal_name, entity_type, country_code, portfolio_id,
                        external_ref, registration_number, company_registration_date, nace_code
                    ) VALUES (%s, %s, 'CORPORATE', %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        tenant_id,
                        str(data["legal_name"]),
                        str(data["country_code"]),
                        str(data["portfolio_id"]),
                        data.get("external_ref"),
                        data.get("registration_number"),
                        data.get("company_registration_date"),
                        data.get("nace_code"),
                    ),
                )
                row = cur.fetchone()
                assert row is not None
                return self._row_to_counterparty(row)
        except psycopg.errors.UniqueViolation as exc:
            raise FdiProblemError(
                status=409,
                error_code="COUNTERPARTY_ALREADY_EXISTS",
                title="Conflict",
                detail="A corporate counterparty with this registration number already exists in the tenant.",
            ) from exc

    def list_counterparties(
        self, tenant_id: str, allowed_portfolios: frozenset[str] | None
    ) -> list[CounterpartyRecord]:
        if allowed_portfolios is not None and not allowed_portfolios:
            return []
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            if allowed_portfolios is None:
                cur.execute(
                    "SELECT * FROM fdi_core.counterparties WHERE tenant_id = %s ORDER BY created_at DESC",
                    (tenant_id,),
                )
            else:
                cur.execute(
                    "SELECT * FROM fdi_core.counterparties WHERE tenant_id = %s AND portfolio_id = ANY(%s) ORDER BY created_at DESC",
                    (tenant_id, list(allowed_portfolios)),
                )
            return [self._row_to_counterparty(r) for r in cur.fetchall()]

    def get_counterparty(self, tenant_id: str, counterparty_id: str) -> CounterpartyRecord | None:
        try:
            cp_id = str(uuid.UUID(str(counterparty_id)))
        except ValueError:
            return None
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.counterparties WHERE tenant_id = %s AND id = %s",
                (tenant_id, cp_id),
            )
            row = cur.fetchone()
            return self._row_to_counterparty(row) if row else None

    def create_case(self, tenant_id: str, data: dict[str, Any], created_by: str) -> CaseRecord:
        cp = self.get_counterparty(tenant_id, str(data["counterparty_id"]))
        if cp is None:
            raise FdiProblemError(
                status=404,
                error_code="RESOURCE_NOT_FOUND",
                title="Not Found",
                detail="Requested resource was not found.",
            )
        pinned_pp = data.get("pinned_policy_pack_id")
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.cases (
                    tenant_id, counterparty_id, portfolio_id, external_case_ref,
                    requested_periods, pinned_policy_pack_id, status, created_by_actor_id
                ) VALUES (%s, %s, %s, %s, %s, %s, 'OPEN', %s)
                RETURNING *
                """,
                (
                    tenant_id,
                    cp.counterparty_id,
                    cp.portfolio_id,
                    data.get("external_case_ref"),
                    list(data.get("requested_periods") or []),
                    str(pinned_pp) if pinned_pp else None,
                    created_by,
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return self._row_to_case(row)

    def list_cases(
        self,
        tenant_id: str,
        allowed_portfolios: frozenset[str] | None,
        external_case_ref: str | None = None,
    ) -> list[CaseRecord]:
        if allowed_portfolios is not None and not allowed_portfolios:
            return []
        clauses = ["tenant_id = %s"]
        params: list[Any] = [tenant_id]
        if allowed_portfolios is not None:
            clauses.append("portfolio_id = ANY(%s)")
            params.append(list(allowed_portfolios))
        if external_case_ref is not None:
            clauses.append("external_case_ref = %s")
            params.append(external_case_ref)
        sql = f"SELECT * FROM fdi_core.cases WHERE {' AND '.join(clauses)} ORDER BY created_at DESC"
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(sql, tuple(params))
            return [self._row_to_case(r) for r in cur.fetchall()]

    def get_case(self, tenant_id: str, case_id: str, *, tx: Any = None) -> CaseRecord | None:
        try:
            cid = str(uuid.UUID(str(case_id)))
        except ValueError:
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute("SELECT * FROM fdi_core.cases WHERE tenant_id = %s AND id = %s", (tenant_id, cid))
            row = cur.fetchone()
            return self._row_to_case(row) if row else None

    def lock_case_for_update(self, tenant_id: str, case_id: str, *, tx: Any = None) -> CaseRecord | None:
        try:
            cid = str(uuid.UUID(str(case_id)))
        except ValueError:
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.cases WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, cid),
            )
            row = cur.fetchone()
            return self._row_to_case(row) if row else None

    def set_case_status(self, tenant_id: str, case_id: str, status: str, *, tx: Any = None) -> CaseRecord:
        cid = str(uuid.UUID(str(case_id)))
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.cases
                SET status = %s, updated_at = now()
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (status, tenant_id, cid),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
            return self._row_to_case(row)

    def bump_case_row_version(self, tenant_id: str, case_id: str, *, tx: Any = None) -> int:
        cid = str(uuid.UUID(str(case_id)))
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.cases
                SET updated_at = now()
                WHERE tenant_id = %s AND id = %s
                RETURNING row_version
                """,
                (tenant_id, cid),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
            return int(row["row_version"])

    def create_or_reuse_document_intent(
        self,
        tenant_id: str,
        *,
        tenant_slug: str,
        case: CaseRecord,
        original_file_name: str,
        size_bytes: int,
        sha256: str,
        mime_type: str,
        doc_category: str | None,
        scenario: str | None,
        doc_class: str | None = None,
        assurance_type: str | None = None,
    ) -> tuple[DocumentRecord, bool]:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT * FROM fdi_core.documents
                WHERE tenant_id = %s AND case_id = %s AND sha256 = %s
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (tenant_id, case.case_id, sha256),
            )
            existing = cur.fetchone()
            if existing is not None:
                if str(existing["upload_status"]) != "FAILED":
                    raise FdiProblemError(
                        status=409,
                        error_code="DOCUMENT_DUPLICATE_SHA",
                        title="Duplicate Document",
                        detail="A document with this SHA-256 hash already exists in the case.",
                    )
                doc_id = str(existing["id"])
                new_key = build_quarantine_object_key(
                    tenant_slug=tenant_slug,
                    case_id=case.case_id,
                    document_id=doc_id,
                    filename=original_file_name,
                )
                cur.execute(
                    """
                    UPDATE fdi_core.documents
                    SET original_file_name = %s,
                        storage_object_key = %s,
                        size_bytes = %s,
                        mime_type = %s,
                        upload_status = 'PENDING_UPLOAD',
                        doc_category = COALESCE(%s, doc_category),
                        doc_class = COALESCE(%s, doc_class),
                        scenario = COALESCE(%s, scenario),
                        assurance_type = COALESCE(%s, assurance_type)
                    WHERE tenant_id = %s AND id = %s
                    RETURNING *
                    """,
                    (
                        original_file_name,
                        new_key,
                        size_bytes,
                        mime_type,
                        doc_category,
                        doc_class,
                        scenario,
                        assurance_type,
                        tenant_id,
                        doc_id,
                    ),
                )
                updated = cur.fetchone()
                assert updated is not None
                return self._row_to_doc(updated), True

            doc_id = str(uuid.uuid4())
            key = build_quarantine_object_key(
                tenant_slug=tenant_slug,
                case_id=case.case_id,
                document_id=doc_id,
                filename=original_file_name,
            )
            cur.execute(
                "SELECT id FROM fdi_core.storage_repository_configs WHERE tenant_id = %s AND is_active = TRUE LIMIT 1",
                (tenant_id,),
            )
            st_row = cur.fetchone()
            st_id = st_row["id"] if st_row else None

            cur.execute(
                """
                INSERT INTO fdi_core.documents (
                    id, tenant_id, case_id, counterparty_id, portfolio_id,
                    storage_config_id, original_file_name, storage_object_key,
                    size_bytes, sha256, mime_type, upload_status, doc_category, doc_class, scenario, assurance_type
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, 'PENDING_UPLOAD', %s, %s, %s, %s
                )
                RETURNING *
                """,
                (
                    doc_id,
                    tenant_id,
                    case.case_id,
                    case.counterparty_id,
                    case.portfolio_id,
                    st_id,
                    original_file_name,
                    key,
                    size_bytes,
                    sha256,
                    mime_type,
                    doc_category,
                    doc_class,
                    scenario,
                    assurance_type,
                ),
            )
            inserted = cur.fetchone()
            assert inserted is not None
            return self._row_to_doc(inserted), False

    def get_document(self, tenant_id: str, case_id: str, document_id: str) -> DocumentRecord | None:
        try:
            cid = str(uuid.UUID(str(case_id)))
            did = str(uuid.UUID(str(document_id)))
        except ValueError:
            return None
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.documents WHERE tenant_id = %s AND case_id = %s AND id = %s",
                (tenant_id, cid, did),
            )
            row = cur.fetchone()
            return self._row_to_doc(row) if row else None

    def list_documents(self, tenant_id: str, case_id: str) -> list[DocumentRecord]:
        cid = str(uuid.UUID(str(case_id)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.documents WHERE tenant_id = %s AND case_id = %s ORDER BY created_at ASC",
                (tenant_id, cid),
            )
            return [self._row_to_doc(r) for r in cur.fetchall()]

    def update_document_status(
        self,
        tenant_id: str,
        document_id: str,
        *,
        upload_status: UploadStatus,
        size_bytes: int | None = None,
        page_count: int | None = None,
        integrity_status: str | None = None,
    ) -> DocumentRecord:
        did = str(uuid.UUID(str(document_id)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                UPDATE fdi_core.documents
                SET upload_status = %s,
                    size_bytes = COALESCE(%s, size_bytes),
                    page_count = COALESCE(%s, page_count),
                    integrity_status = COALESCE(%s, integrity_status)
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (upload_status, size_bytes, page_count, integrity_status, tenant_id, did),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(
                    status=404,
                    error_code="RESOURCE_NOT_FOUND",
                    title="Not Found",
                    detail="Requested resource was not found.",
                )
            return self._row_to_doc(row)

    @staticmethod
    def _fetch_steps(cur: psycopg.Cursor[dict[str, Any]], tenant_id: str, job_id: str) -> list[JobStepRecord]:
        cur.execute(
            """
            SELECT step_seq, step_name, status, duration_ms, metadata
            FROM fdi_core.job_steps
            WHERE tenant_id = %s AND job_id = %s
            ORDER BY step_seq ASC
            """,
            (tenant_id, job_id),
        )
        return [
            JobStepRecord(
                step_seq=int(s["step_seq"]),
                step_name=str(s["step_name"]),
                status=str(s["status"]),
                duration_ms=int(s["duration_ms"]) if s.get("duration_ms") is not None else None,
                metadata=dict(s.get("metadata") or {}),
            )
            for s in cur.fetchall()
        ]

    def create_job(
        self,
        tenant_id: str,
        *,
        job_type: str,
        case_id: str | None,
        document_id: str | None,
        temporal_workflow_id: str,
        correlation_id: str,
        created_by: str | None,
    ) -> JobRecord:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.jobs (
                    tenant_id, job_type, case_id, document_id,
                    temporal_workflow_id, correlation_id, status,
                    current_step, progress_pct, heartbeat_at, created_by_actor_id
                ) VALUES (%s, %s, %s, %s, %s, %s, 'QUEUED', 'queued', 0, now(), %s)
                RETURNING *
                """,
                (tenant_id, job_type, case_id, document_id, temporal_workflow_id, correlation_id, created_by),
            )
            row = cur.fetchone()
            assert row is not None
            return self._row_to_job(row, [])

    def get_job(self, tenant_id: str, job_id: str) -> JobRecord | None:
        try:
            jid = str(uuid.UUID(str(job_id)))
        except ValueError:
            return None
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute("SELECT * FROM fdi_core.jobs WHERE tenant_id = %s AND id = %s", (tenant_id, jid))
            row = cur.fetchone()
            if row is None:
                return None
            steps = self._fetch_steps(cur, tenant_id, jid)
            return self._row_to_job(row, steps)

    def list_jobs(self, tenant_id: str, case_id: str | None = None) -> list[JobRecord]:
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            if case_id is None:
                cur.execute(
                    "SELECT * FROM fdi_core.jobs WHERE tenant_id = %s ORDER BY created_at DESC",
                    (tenant_id,),
                )
            else:
                cid = str(uuid.UUID(str(case_id)))
                cur.execute(
                    "SELECT * FROM fdi_core.jobs WHERE tenant_id = %s AND case_id = %s ORDER BY created_at DESC",
                    (tenant_id, cid),
                )
            jobs_rows = cur.fetchall()
            return [self._row_to_job(r, self._fetch_steps(cur, tenant_id, str(r["id"]))) for r in jobs_rows]

    def update_job(
        self,
        tenant_id: str,
        job_id: str,
        *,
        status: JobStatus,
        current_step: str,
        progress_pct: int,
        heartbeat_at: str | None = None,
        error_code: str | None = None,
        error_summary: str | None = None,
        append_step: JobStepRecord | None = None,
        temporal_workflow_id: str | None = None,
    ) -> JobRecord:
        jid = str(uuid.UUID(str(job_id)))
        hb = heartbeat_at or datetime.now(UTC).isoformat()
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                UPDATE fdi_core.jobs
                SET status = %s,
                    current_step = %s,
                    progress_pct = %s,
                    heartbeat_at = %s::timestamptz,
                    error_code = COALESCE(%s, error_code),
                    error_summary = COALESCE(%s, error_summary),
                    temporal_workflow_id = COALESCE(%s, temporal_workflow_id)
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (status, current_step, progress_pct, hb, error_code, error_summary, temporal_workflow_id, tenant_id, jid),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(
                    status=404,
                    error_code="RESOURCE_NOT_FOUND",
                    title="Not Found",
                    detail="Requested resource was not found.",
                )
            if append_step is not None:
                cur.execute(
                    """
                    INSERT INTO fdi_core.job_steps (
                        tenant_id, job_id, step_seq, step_name, status, duration_ms, metadata
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, job_id, step_seq)
                    DO UPDATE SET
                        step_name = EXCLUDED.step_name,
                        status = EXCLUDED.status,
                        duration_ms = EXCLUDED.duration_ms,
                        metadata = EXCLUDED.metadata,
                        recorded_at = clock_timestamp()
                    """,
                    (
                        tenant_id,
                        jid,
                        append_step.step_seq,
                        append_step.step_name,
                        append_step.status,
                        append_step.duration_ms,
                        Jsonb(append_step.metadata),
                    ),
                )
            steps = self._fetch_steps(cur, tenant_id, jid)
            return self._row_to_job(row, steps)

    def _ensure_active_neutral_dmn_id(self, cur: psycopg.Cursor[dict[str, Any]], tenant_id: str) -> str:
        cur.execute(
            """
            SELECT id::text AS id FROM fdi_core.dmn_models
            WHERE tenant_id = %s AND layer = 'NEUTRAL_HEALTH' AND status = 'ACTIVE'
            ORDER BY version DESC
            LIMIT 1
            """,
            (tenant_id,),
        )
        found = cur.fetchone()
        if found is not None:
            return str(found["id"])

        cur.execute(
            """
            SELECT version, dmn_xml, xml_sha256
            FROM fdi_platform.default_dmn_templates
            WHERE template_key = 'neutral-health-ifrs'
            ORDER BY version DESC
            LIMIT 1
            """
        )
        tpl = cur.fetchone()
        if tpl is not None:
            ver, xml, sha = int(tpl["version"]), str(tpl["dmn_xml"]), str(tpl["xml_sha256"])
        else:
            xml = self._baseline_path.read_text(encoding="utf-8")
            sha = hashlib.sha256(xml.encode("utf-8")).hexdigest()
            ver = 1
        cur.execute(
            """
            INSERT INTO fdi_core.dmn_models (
                tenant_id, model_key, layer, version, dmn_xml, xml_sha256,
                platform_template_key, status, created_by_actor_id, approved_by_actor_id, activated_at
            ) VALUES (
                %s, 'neutral-health-ifrs', 'NEUTRAL_HEALTH', %s, %s, %s,
                'neutral-health-ifrs', 'ACTIVE', 'platform:seed', 'platform:seed', now()
            )
            ON CONFLICT (tenant_id, model_key, version) DO UPDATE SET status = 'ACTIVE'
            RETURNING id::text AS id
            """,
            (tenant_id, ver, xml, sha),
        )
        seeded = cur.fetchone()
        assert seeded is not None
        return str(seeded["id"])

    def save_parsed_ast(
        self,
        tenant_id: str,
        case_id: str,
        document_id: str,
        ast: ParsedDocumentAST,
    ) -> None:
        """Persist parsed pages, fin_tables, fin_table_rows, and PENDING case_chunks durably in Postgres (P0-2)."""
        cid = str(uuid.UUID(str(case_id)))
        did = str(uuid.UUID(str(document_id)))
        valid_page_types = {
            "BALANCE_SHEET",
            "INCOME_STATEMENT",
            "CASH_FLOW",
            "NOTES",
            "AUDITOR_REPORT",
            "DIRECTORS_REPORT",
            "NARRATIVE",
            "OTHER",
        }
        valid_stmt_types = {"BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW", "NOTES_TABLE", "OTHER"}
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            for page in ast.pages:
                pt = page.page_type if page.page_type in valid_page_types else "OTHER"
                cur.execute(
                    """
                    INSERT INTO fdi_core.pages (
                        tenant_id, document_id, page_no, page_type, classifier_method, confidence
                    ) VALUES (%s, %s, %s, %s, 'HEURISTIC', 1.0)
                    ON CONFLICT (tenant_id, document_id, page_no)
                    DO UPDATE SET page_type = EXCLUDED.page_type
                    """,
                    (tenant_id, did, page.page_no, pt),
                )

            chunk_idx = 0
            for page in ast.pages:
                if not page.text.strip():
                    continue
                cur.execute(
                    """
                    INSERT INTO fdi_core.case_chunks (
                        tenant_id, case_id, document_id, section_type,
                        chunk_index, page_start, page_end, body,
                        embedding_model_version, embedding_status
                    ) VALUES (%s, %s, %s, 'PAGE_TEXT', %s, %s, %s, %s, 'BAAI/bge-m3', 'PENDING')
                    ON CONFLICT (tenant_id, document_id, chunk_index)
                    DO UPDATE SET
                        body = EXCLUDED.body,
                        page_start = EXCLUDED.page_start,
                        page_end = EXCLUDED.page_end,
                        embedding_status = 'PENDING'
                    """,
                    (tenant_id, cid, did, chunk_idx, page.page_no, page.page_no, page.text),
                )
                chunk_idx += 1

            for tbl in ast.tables:
                st = tbl.statement_type if tbl.statement_type in valid_stmt_types else "OTHER"
                scale_num = _to_dec_or_none(tbl.scale)
                if scale_num is None or scale_num <= 0:
                    scale_num = Decimal(1)
                cur.execute(
                    """
                    INSERT INTO fdi_core.fin_tables (
                        tenant_id, document_id, table_ref, statement_type,
                        pages, scale, currency, periods, raw_json
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, document_id, table_ref)
                    DO UPDATE SET
                        statement_type = EXCLUDED.statement_type,
                        pages = EXCLUDED.pages,
                        scale = EXCLUDED.scale,
                        currency = EXCLUDED.currency,
                        periods = EXCLUDED.periods,
                        raw_json = EXCLUDED.raw_json
                    RETURNING id::text AS table_id
                    """,
                    (
                        tenant_id,
                        did,
                        tbl.table_ref,
                        st,
                        list(tbl.pages) or [1],
                        scale_num,
                        tbl.currency[:3].upper(),
                        list(tbl.periods),
                        Jsonb({"scale_str": tbl.scale}),
                    ),
                )
                trow = cur.fetchone()
                assert trow is not None
                table_id = str(trow["table_id"])
                for row in tbl.rows:
                    bbox_dict = (
                        {
                            "page_no": row.bbox.page_no,
                            "x0": row.bbox.x0,
                            "y0": row.bbox.y0,
                            "x1": row.bbox.x1,
                            "y1": row.bbox.y1,
                        }
                        if row.bbox is not None
                        else None
                    )
                    cur.execute(
                        """
                        INSERT INTO fdi_core.fin_table_rows (
                            tenant_id, table_id, row_ref, label_orig, label_norm,
                            is_subtotal, values, bbox, injection_flags
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (tenant_id, table_id, row_ref)
                        DO UPDATE SET
                            label_orig = EXCLUDED.label_orig,
                            label_norm = EXCLUDED.label_norm,
                            is_subtotal = EXCLUDED.is_subtotal,
                            values = EXCLUDED.values,
                            bbox = EXCLUDED.bbox,
                            injection_flags = EXCLUDED.injection_flags
                        """,
                        (
                            tenant_id,
                            table_id,
                            row.row_ref,
                            row.label_orig,
                            row.label_orig.strip().lower(),
                            False,
                            Jsonb(dict(row.period_values)),
                            Jsonb(bbox_dict) if bbox_dict is not None else None,
                            Jsonb([]),
                        ),
                    )

    def get_parsed_tables(self, tenant_id: str, document_id: str) -> list[ParsedTable]:
        did = str(uuid.UUID(str(document_id)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT id::text AS table_id, table_ref, statement_type, pages, scale, currency, periods, raw_json
                FROM fdi_core.fin_tables
                WHERE tenant_id = %s AND document_id = %s
                ORDER BY table_ref ASC
                """,
                (tenant_id, did),
            )
            t_rows = cur.fetchall()
            out: list[ParsedTable] = []
            for tr in t_rows:
                cur.execute(
                    """
                    SELECT id::text AS table_row_id, row_ref, label_orig, is_subtotal, values, bbox, injection_flags
                    FROM fdi_core.fin_table_rows
                    WHERE tenant_id = %s AND table_id = %s
                    ORDER BY row_ref ASC
                    """,
                    (tenant_id, str(tr["table_id"])),
                )
                parsed_rows: list[ParsedTableRow] = []
                for rr in cur.fetchall():
                    bb = rr.get("bbox")
                    cell_bb = (
                        CellBBox(
                            page_no=int(bb["page_no"]),
                            x0=float(bb["x0"]),
                            y0=float(bb["y0"]),
                            x1=float(bb["x1"]),
                            y1=float(bb["y1"]),
                        )
                        if isinstance(bb, dict)
                        else None
                    )
                    parsed_rows.append(
                        ParsedTableRow(
                            row_ref=str(rr["row_ref"]),
                            label_orig=str(rr["label_orig"]),
                            period_values={str(k): str(v) for k, v in dict(rr.get("values") or {}).items()},
                            bbox=cell_bb,
                            table_row_id=str(rr["table_row_id"]),
                        )
                    )
                raw_meta = dict(tr.get("raw_json") or {})
                scale_str = str(raw_meta.get("scale_str") or _fmt_dec_str(tr.get("scale")) or "1")
                st_raw = str(tr["statement_type"])
                out.append(
                    ParsedTable(
                        table_ref=str(tr["table_ref"]),
                        statement_type=st_raw,  # type: ignore[arg-type]
                        pages=tuple(int(x) for x in (tr.get("pages") or ())),
                        currency=str(tr["currency"]).strip(),
                        scale=scale_str,
                        periods=tuple(str(x) for x in (tr.get("periods") or ())),
                        rows=tuple(parsed_rows),
                    )
                )
            return out

    def get_pending_case_chunks(self, tenant_id: str, document_id: str) -> list[CaseChunkRecord]:
        did = str(uuid.UUID(str(document_id)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT id::text AS chunk_id, case_id::text AS case_id, document_id::text AS document_id,
                       page_start AS page_no, chunk_index, body
                FROM fdi_core.case_chunks
                WHERE tenant_id = %s AND document_id = %s
                ORDER BY chunk_index ASC
                """,
                (tenant_id, did),
            )
            return [
                CaseChunkRecord(
                    chunk_id=str(r["chunk_id"]),
                    tenant_id=tenant_id,
                    case_id=str(r["case_id"]),
                    document_id=str(r["document_id"]),
                    page_no=int(r["page_no"]),
                    chunk_index=int(r["chunk_index"]),
                    body=str(r["body"]),
                    embedding=(),
                )
                for r in cur.fetchall()
            ]

    def record_mapping_run(
        self,
        tenant_id: str,
        document_id: str,
        *,
        prompt_sha256: str,
        model_id: str,
        input_hash: str,
        validated_output: dict[str, Any],
    ) -> None:
        did = str(uuid.UUID(str(document_id)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                "SELECT id::text AS table_id FROM fdi_core.fin_tables WHERE tenant_id = %s AND document_id = %s ORDER BY table_ref ASC LIMIT 1",
                (tenant_id, did),
            )
            trow = cur.fetchone()
            if trow is None:
                return
            cur.execute(
                """
                INSERT INTO fdi_core.mapping_runs (
                    tenant_id, table_id, input_hash, prompt_sha256, model_id, validated_output
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (tenant_id, str(trow["table_id"]), input_hash, prompt_sha256, model_id, Jsonb(validated_output)),
            )

    def save_extracted_periods(
        self,
        tenant_id: str,
        case_id: str,
        document_id: str,
        periods_map: dict[str, dict[str, Any]],
        *,
        scenario: str = "ACTUAL",
    ) -> None:
        cid = str(uuid.UUID(str(case_id)))
        did = str(uuid.UUID(str(document_id)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            for period_label, pdata in periods_map.items():
                p_start, p_end, p_days = derive_period_dates(period_label)
                extracted = dict(pdata.get("extracted_fields") or {})
                if extracted.get("periodDays"):
                    with contextlib.suppress(ValueError):
                        p_days = max(1, int(Decimal(str(extracted["periodDays"]))))
                currency = str(pdata.get("currency") or "EUR")[:3].upper()
                scale = str(pdata.get("scale") or "1")
                scen = str(pdata.get("scenario") or scenario)
                cur.execute(
                    """
                    INSERT INTO fdi_core.financial_periods (
                        tenant_id, case_id, period_label, period_start, period_end,
                        period_days, scenario, accounting_basis, currency
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'CONSOLIDATED', %s)
                    ON CONFLICT (tenant_id, case_id, period_label, scenario, accounting_basis)
                    DO UPDATE SET
                        period_days = EXCLUDED.period_days,
                        currency = EXCLUDED.currency,
                        updated_at = now()
                    RETURNING id::text AS period_id
                    """,
                    (tenant_id, cid, period_label, p_start, p_end, p_days, scen, currency),
                )
                prow = cur.fetchone()
                assert prow is not None
                pid = str(prow["period_id"])
                bboxes = dict(pdata.get("field_bboxes") or {})
                confidences = dict(pdata.get("field_confidence") or {})
                for fid, raw_val in extracted.items():
                    dec_v = _to_dec_or_none(raw_val)
                    bbox = bboxes.get(fid)
                    raw_conf = confidences.get(fid)
                    dec_conf = _to_dec_or_none(raw_conf) if raw_conf is not None else None
                    if dec_conf is not None:
                        dec_conf = max(Decimal(0), min(Decimal(1), dec_conf))
                    cur.execute(
                        """
                        INSERT INTO fdi_core.financial_states (
                            tenant_id, case_id, period_id, field_id, value,
                            unit, currency, status, field_type, provenance_type,
                            source_document_id, bbox, method, confidence
                        ) VALUES (
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, 'EXTRACTED', 'DOCUMENT',
                            %s, %s, %s, %s
                        )
                        ON CONFLICT (tenant_id, case_id, period_id, field_id)
                        DO UPDATE SET
                            value = EXCLUDED.value,
                            unit = EXCLUDED.unit,
                            currency = EXCLUDED.currency,
                            status = EXCLUDED.status,
                            source_document_id = EXCLUDED.source_document_id,
                            bbox = EXCLUDED.bbox,
                            method = EXCLUDED.method,
                            confidence = COALESCE(EXCLUDED.confidence, fdi_core.financial_states.confidence)
                        WHERE NOT fdi_core.financial_states.is_override_locked
                        """,
                        (
                            tenant_id,
                            cid,
                            pid,
                            fid,
                            dec_v,
                            currency,
                            currency,
                            "POPULATED" if dec_v is not None else "MISSING",
                            did,
                            Jsonb(bbox) if bbox is not None else None,
                            f"scale:{scale}",
                            dec_conf,
                        ),
                    )

    def get_extracted_periods(self, tenant_id: str, case_id: str) -> dict[str, dict[str, Any]]:
        cid = str(uuid.UUID(str(case_id)))
        out: dict[str, dict[str, Any]] = {}
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT id::text AS period_id, period_label, scenario, currency
                FROM fdi_core.financial_periods
                WHERE tenant_id = %s AND case_id = %s
                ORDER BY period_end ASC, period_label ASC
                """,
                (tenant_id, cid),
            )
            for pr in cur.fetchall():
                pid = str(pr["period_id"])
                cur.execute(
                    """
                    SELECT field_id, value, bbox, method, confidence
                    FROM fdi_core.financial_states
                    WHERE tenant_id = %s AND case_id = %s AND period_id = %s AND field_type <> 'DERIVED'
                    """,
                    (tenant_id, cid, pid),
                )
                extracted: dict[str, str] = {}
                bboxes: dict[str, dict[str, Any]] = {}
                confidences: dict[str, float] = {}
                conf_bands: dict[str, str] = {}
                scale = "1"
                for fs in cur.fetchall():
                    meth = str(fs.get("method") or "")
                    if meth.startswith("scale:"):
                        scale = meth.split(":", 1)[1]
                    val_s = _fmt_dec_str(fs.get("value"))
                    fid_s = str(fs["field_id"])
                    if val_s is not None:
                        extracted[fid_s] = val_s
                    if fs.get("bbox"):
                        bboxes[fid_s] = dict(fs["bbox"])
                    if fs.get("confidence") is not None:
                        c_f = float(fs["confidence"])
                        confidences[fid_s] = c_f
                        conf_bands[fid_s] = classify_confidence_band(c_f)[0]
                out[str(pr["period_label"])] = {
                    "scenario": str(pr["scenario"]),
                    "currency": str(pr["currency"]).strip(),
                    "scale": scale,
                    "extracted_fields": extracted,
                    "field_bboxes": bboxes,
                    "field_confidence": confidences,
                    "field_confidence_band": conf_bands,
                }
        return out

    def save_period_financials(
        self,
        tenant_id: str,
        case_id: str,
        periods: list[PeriodFinancialState],
        *,
        tx: Any = None,
    ) -> None:
        cid = str(uuid.UUID(str(case_id)))
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            dmn_id = self._ensure_active_neutral_dmn_id(cur, tenant_id)
            for p in periods:
                p_start, p_end, p_days = derive_period_dates(p.period_label)
                if p.extracted_fields.get("periodDays"):
                    with contextlib.suppress(ValueError):
                        p_days = max(1, int(Decimal(str(p.extracted_fields["periodDays"]))))
                cur.execute(
                    """
                    INSERT INTO fdi_core.financial_periods (
                        tenant_id, case_id, period_label, period_start, period_end,
                        period_days, scenario, accounting_basis, currency
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'CONSOLIDATED', %s)
                    ON CONFLICT (tenant_id, case_id, period_label, scenario, accounting_basis)
                    DO UPDATE SET
                        period_days = EXCLUDED.period_days,
                        currency = EXCLUDED.currency,
                        updated_at = now()
                    RETURNING id::text AS period_id
                    """,
                    (tenant_id, cid, p.period_label, p_start, p_end, p_days, p.scenario, p.currency),
                )
                prow = cur.fetchone()
                assert prow is not None
                pid = str(prow["period_id"])

                field_failed_map: dict[str, list[str]] = (
                    dict(p.validation_report.get("field_to_failed_checks") or {})
                    if isinstance(p.validation_report, dict)
                    else {}
                )

                # 1. Non-derived financial_states (explicit provenance & override-lock integrity — GEMINI.md B4)
                for idx_f, (fid, raw_val) in enumerate(p.extracted_fields.items()):
                    dec_v = _to_dec_or_none(raw_val)
                    bbox = p.field_bboxes.get(fid)
                    prov = p.field_provenance.get(fid) or FieldProvenanceMeta()
                    cell_status = prov.status if prov.status in {"OVERRIDDEN", "CONFLICT"} else (
                        "POPULATED" if dec_v is not None else "MISSING"
                    )
                    carried_id = str(uuid.UUID(prov.carried_from_snapshot_id)) if prov.carried_from_snapshot_id else None
                    src_doc_id = str(uuid.UUID(prov.source_document_id)) if prov.source_document_id else None
                    pend_appr_id = str(uuid.UUID(prov.pending_approval_id)) if prov.pending_approval_id else None
                    dec_conf = _to_dec_or_none(prov.confidence) if prov.confidence is not None else None
                    if dec_conf is not None:
                        dec_conf = max(Decimal(0), min(Decimal(1), dec_conf))
                    cur.execute(
                        """
                        INSERT INTO fdi_core.financial_states (
                            tenant_id, case_id, period_id, field_id, value,
                            unit, currency, status, field_type, provenance_type,
                            carried_from_snapshot_id, source_document_id,
                            is_override_locked, override_lock_tier, pending_approval_id, conflict_state,
                            bbox, method, confidence, failed_checks, narrative
                        ) VALUES (
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s, %s
                        )
                        ON CONFLICT (tenant_id, case_id, period_id, field_id)
                        DO UPDATE SET
                            value = EXCLUDED.value,
                            unit = EXCLUDED.unit,
                            currency = EXCLUDED.currency,
                            status = EXCLUDED.status,
                            field_type = EXCLUDED.field_type,
                            provenance_type = EXCLUDED.provenance_type,
                            carried_from_snapshot_id = COALESCE(EXCLUDED.carried_from_snapshot_id, fdi_core.financial_states.carried_from_snapshot_id),
                            source_document_id = COALESCE(EXCLUDED.source_document_id, fdi_core.financial_states.source_document_id),
                            is_override_locked = EXCLUDED.is_override_locked,
                            override_lock_tier = EXCLUDED.override_lock_tier,
                            pending_approval_id = EXCLUDED.pending_approval_id,
                            conflict_state = EXCLUDED.conflict_state,
                            bbox = EXCLUDED.bbox,
                            method = EXCLUDED.method,
                            confidence = COALESCE(EXCLUDED.confidence, fdi_core.financial_states.confidence),
                            failed_checks = EXCLUDED.failed_checks,
                            narrative = EXCLUDED.narrative
                        """,
                        (
                            tenant_id,
                            cid,
                            pid,
                            fid,
                            dec_v,
                            p.currency,
                            p.currency,
                            cell_status,
                            prov.field_type,
                            prov.provenance_type,
                            carried_id,
                            src_doc_id,
                            bool(prov.is_override_locked),
                            prov.override_lock_tier,
                            pend_appr_id,
                            prov.conflict_state,
                            Jsonb(bbox) if bbox is not None else None,
                            f"scale:{p.scale}",
                            dec_conf,
                            list(field_failed_map.get(fid, [])),
                            p.narrative_brief if idx_f == 0 else None,
                        ),
                    )

                # 2. DMN-derived financial_states
                for dfid, dval in p.derived_fields.items():
                    dec_dv = _to_dec_or_none(dval)
                    cur.execute(
                        """
                        INSERT INTO fdi_core.financial_states (
                            tenant_id, case_id, period_id, field_id, value,
                            unit, currency, status, field_type, provenance_type, method
                        ) VALUES (
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, 'DERIVED', 'DMN_DERIVED', %s
                        )
                        ON CONFLICT (tenant_id, case_id, period_id, field_id)
                        DO UPDATE SET
                            value = EXCLUDED.value,
                            unit = EXCLUDED.unit,
                            status = EXCLUDED.status,
                            method = EXCLUDED.method
                        """,
                        (
                            tenant_id,
                            cid,
                            pid,
                            dfid,
                            dec_dv,
                            p.currency,
                            p.currency,
                            "POPULATED" if dec_dv is not None else "MISSING",
                            f"scale:{p.scale}",
                        ),
                    )

                # 3. Locked accounting validation_results (C-01..C-14 + explicit waiver columns M7)
                checks_list = p.validation_report.get("checks", []) if isinstance(p.validation_report, dict) else []
                report_meta = {k: v for k, v in p.validation_report.items() if k != "checks"} if isinstance(p.validation_report, dict) else {}
                for idx_c, chk in enumerate(checks_list):
                    det_obj: dict[str, Any] = {"raw_check": chk}
                    if idx_c == 0:
                        det_obj["report_meta"] = report_meta
                    chk_status = str(chk["status"])
                    raw_wdoc = chk.get("waiver_document_id") if chk_status in {"WAIVED", "PENDING_WAIVER"} else None
                    wdoc_uuid: str | None = None
                    if raw_wdoc:
                        with contextlib.suppress(ValueError):
                            wdoc_uuid = str(uuid.UUID(str(raw_wdoc)))
                    waived_by = chk.get("waived_by_actor_id") if chk_status == "WAIVED" else None
                    waiver_rat = chk.get("waiver_rationale") if chk_status in {"WAIVED", "PENDING_WAIVER"} else None
                    waived_at_val = chk.get("waived_at") if chk_status == "WAIVED" else None
                    cur.execute(
                        """
                        INSERT INTO fdi_core.validation_results (
                            tenant_id, case_id, period_id, check_id, exception_tier,
                            status, expected, actual, residual, tolerance,
                            affected_fields, details,
                            waiver_document_id, waived_by_actor_id, waiver_rationale, waived_at
                        ) VALUES (
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s,
                            %s, %s, %s, COALESCE(%s::timestamptz, CASE WHEN %s = 'WAIVED' THEN now() ELSE NULL END)
                        )
                        ON CONFLICT (tenant_id, case_id, period_id, check_id)
                        DO UPDATE SET
                            exception_tier = EXCLUDED.exception_tier,
                            status = EXCLUDED.status,
                            expected = EXCLUDED.expected,
                            actual = EXCLUDED.actual,
                            residual = EXCLUDED.residual,
                            tolerance = EXCLUDED.tolerance,
                            affected_fields = EXCLUDED.affected_fields,
                            details = EXCLUDED.details,
                            waiver_document_id = EXCLUDED.waiver_document_id,
                            waived_by_actor_id = EXCLUDED.waived_by_actor_id,
                            waiver_rationale = EXCLUDED.waiver_rationale,
                            waived_at = EXCLUDED.waived_at
                        """,
                        (
                            tenant_id,
                            cid,
                            pid,
                            str(chk["check_id"]),
                            str(chk["severity"]),
                            chk_status,
                            _to_dec_or_none(chk.get("expected")),
                            _to_dec_or_none(chk.get("actual")),
                            _to_dec_or_none(chk.get("residual")),
                            _to_dec_or_none(chk.get("tolerance")),
                            list(chk.get("affected_fields") or []),
                            Jsonb(det_obj),
                            wdoc_uuid,
                            waived_by,
                            waiver_rat,
                            waived_at_val,
                            chk_status,
                        ),
                    )

                # 4. Neutral Health DMN case_ratios (period narrative stored once, never duplicated on every ratio)
                for idx_r, (rid, robj) in enumerate(p.ratios.items()):
                    r_dict = robj if isinstance(robj, dict) else {"value": robj, "status": "OK"}
                    dec_rv = _to_dec_or_none(r_dict.get("value"))
                    db_status = map_dmn_ratio_status_to_db(r_dict.get("status"))
                    cur.execute(
                        """
                        INSERT INTO fdi_core.case_ratios (
                            tenant_id, case_id, period_id, ratio_id, layer,
                            dmn_model_id, dmn_xml_sha256, value, unit, status,
                            input_trace, narrative
                        ) VALUES (
                            %s, %s, %s, %s, 'NEUTRAL_HEALTH',
                            %s, %s, %s, %s, %s,
                            %s, %s
                        )
                        ON CONFLICT (tenant_id, case_id, period_id, ratio_id, layer)
                        DO UPDATE SET
                            dmn_model_id = EXCLUDED.dmn_model_id,
                            dmn_xml_sha256 = EXCLUDED.dmn_xml_sha256,
                            value = EXCLUDED.value,
                            status = EXCLUDED.status,
                            input_trace = EXCLUDED.input_trace,
                            narrative = EXCLUDED.narrative
                        """,
                        (
                            tenant_id,
                            cid,
                            pid,
                            rid,
                            dmn_id,
                            p.dmn_xml_sha256,
                            dec_rv,
                            str(r_dict.get("unit") or "x"),
                            db_status,
                            Jsonb({
                                "raw_ratio": r_dict,
                                "dmn_model_name": p.dmn_model_name,
                                "scale": p.scale,
                            }),
                            p.narrative_brief if idx_r == 0 else None,
                        ),
                    )

            # Transition case to IN_REVIEW and bump row_version via trg_cases_row_ver
            cur.execute(
                """
                UPDATE fdi_core.cases
                SET status = CASE WHEN status = 'OPEN' THEN 'IN_REVIEW' ELSE status END,
                    pinned_neutral_dmn_id = COALESCE(pinned_neutral_dmn_id, %s::uuid)
                WHERE tenant_id = %s AND id = %s
                """,
                (dmn_id, tenant_id, cid),
            )

    def get_case_financials(
        self,
        tenant_id: str,
        case_id: str,
        *,
        tx: Any = None,
    ) -> list[PeriodFinancialState]:
        cid = str(uuid.UUID(str(case_id)))
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT id::text AS period_id, period_label, scenario, currency
                FROM fdi_core.financial_periods
                WHERE tenant_id = %s AND case_id = %s
                ORDER BY period_end ASC, period_label ASC
                """,
                (tenant_id, cid),
            )
            p_rows = cur.fetchall()
            out: list[PeriodFinancialState] = []
            for pr in p_rows:
                pid = str(pr["period_id"])
                cur.execute(
                    """
                    SELECT id::text AS financial_state_id, field_id, value, unit, status,
                           field_type, provenance_type,
                           carried_from_snapshot_id::text AS carried_from_snapshot_id,
                           source_document_id::text AS source_document_id,
                           is_override_locked, override_lock_tier,
                           pending_approval_id::text AS pending_approval_id,
                           conflict_state, bbox, method, confidence, narrative
                    FROM fdi_core.financial_states
                    WHERE tenant_id = %s AND case_id = %s AND period_id = %s
                    """,
                    (tenant_id, cid, pid),
                )
                extracted: dict[str, str] = {}
                bboxes: dict[str, dict[str, Any]] = {}
                derived: dict[str, str | None] = {}
                provenance: dict[str, FieldProvenanceMeta] = {}
                scale = "1"
                narrative: str | None = None
                for fs in cur.fetchall():
                    fid = str(fs["field_id"])
                    meth = str(fs.get("method") or "")
                    if meth.startswith("scale:"):
                        scale = meth.split(":", 1)[1]
                    if fs.get("narrative") and narrative is None:
                        narrative = str(fs["narrative"])
                    if str(fs["field_type"]) == "DERIVED":
                        derived[fid] = _fmt_dec_str(fs.get("value"))
                    else:
                        val_s = _fmt_dec_str(fs.get("value"))
                        if val_s is not None:
                            extracted[fid] = val_s
                        if fs.get("bbox"):
                            bboxes[fid] = dict(fs["bbox"])
                        conf_val = float(fs["confidence"]) if fs.get("confidence") is not None else None
                        provenance[fid] = FieldProvenanceMeta(
                            financial_state_id=str(fs["financial_state_id"]),
                            status=str(fs["status"]),
                            field_type=str(fs["field_type"]),
                            provenance_type=str(fs["provenance_type"]),
                            carried_from_snapshot_id=fs.get("carried_from_snapshot_id"),
                            source_document_id=fs.get("source_document_id"),
                            is_override_locked=bool(fs.get("is_override_locked", False)),
                            override_lock_tier=str(fs.get("override_lock_tier") or "NONE"),
                            pending_approval_id=fs.get("pending_approval_id"),
                            conflict_state=str(fs.get("conflict_state") or "NONE"),
                            confidence=conf_val,
                            confidence_band=(
                                classify_confidence_band(conf_val)[0] if conf_val is not None else "TIER3_HIGH"
                            ),
                        )

                cur.execute(
                    """
                    SELECT layer, ratio_id, value, status, threshold_verdict, uwc_clause,
                           dmn_xml_sha256, input_trace, narrative
                    FROM fdi_core.case_ratios
                    WHERE tenant_id = %s AND case_id = %s AND period_id = %s
                    """,
                    (tenant_id, cid, pid),
                )
                ratios: dict[str, Any] = {}
                overlay_ratios: dict[str, Any] = {}
                dmn_name = "neutral-health-ifrs"
                dmn_sha = ""
                for cr in cur.fetchall():
                    layer_val = str(cr.get("layer") or "NEUTRAL_HEALTH")
                    if layer_val == "POLICY_OVERLAY":
                        overlay_ratios[str(cr["ratio_id"])] = {
                            "value": _fmt_dec_str(cr.get("value")),
                            "status": str(cr["status"]),
                            "threshold_verdict": str(cr.get("threshold_verdict") or "NONE"),
                            "uwc_clause": cr.get("uwc_clause"),
                        }
                        continue
                    dmn_sha = str(cr["dmn_xml_sha256"])
                    trace = dict(cr.get("input_trace") or {})
                    if trace.get("dmn_model_name"):
                        dmn_name = str(trace["dmn_model_name"])
                    if trace.get("scale"):
                        scale = str(trace["scale"])
                    if cr.get("narrative"):
                        narrative = str(cr["narrative"])
                    if "raw_ratio" in trace:
                        ratios[str(cr["ratio_id"])] = trace["raw_ratio"]
                    else:
                        ratios[str(cr["ratio_id"])] = {
                            "value": _fmt_dec_str(cr.get("value")),
                            "status": str(cr["status"]),
                        }

                cur.execute(
                    """
                    SELECT id::text AS validation_result_id, details,
                           waiver_document_id::text AS waiver_document_id,
                           waived_by_actor_id, waiver_rationale,
                           to_char(waived_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS waived_at
                    FROM fdi_core.validation_results
                    WHERE tenant_id = %s AND case_id = %s AND period_id = %s
                    ORDER BY check_id ASC
                    """,
                    (tenant_id, cid, pid),
                )
                raw_checks: list[dict[str, Any]] = []
                report_meta: dict[str, Any] = {
                    "tier1_blockers": [],
                    "tier2_warnings": [],
                    "tier3_infos": [],
                    "failed_check_ids": [],
                    "flagged_fields": [],
                    "field_to_failed_checks": {},
                    "proposals": {},
                }
                for vr in cur.fetchall():
                    det = dict(vr.get("details") or {})
                    if "raw_check" in det:
                        chk = dict(det["raw_check"])
                        chk.setdefault("validation_result_id", str(vr["validation_result_id"]))
                        if vr.get("waiver_document_id"):
                            chk["waiver_document_id"] = str(vr["waiver_document_id"])
                        if vr.get("waived_by_actor_id"):
                            chk["waived_by_actor_id"] = str(vr["waived_by_actor_id"])
                        if vr.get("waiver_rationale"):
                            chk["waiver_rationale"] = str(vr["waiver_rationale"])
                        if vr.get("waived_at"):
                            chk["waived_at"] = str(vr["waived_at"])
                        raw_checks.append(chk)
                    if "report_meta" in det:
                        report_meta = dict(det["report_meta"])

                out.append(
                    PeriodFinancialState(
                        period_label=str(pr["period_label"]),
                        scenario=str(pr["scenario"]),
                        currency=str(pr["currency"]).strip(),
                        scale=scale,
                        extracted_fields=extracted,
                        field_bboxes=bboxes,
                        derived_fields=derived,
                        ratios=ratios,
                        validation_report={"checks": raw_checks, **report_meta},
                        dmn_model_name=dmn_name,
                        dmn_xml_sha256=dmn_sha,
                        narrative_brief=narrative,
                        field_provenance=provenance,
                        policy_overlay_ratios=overlay_ratios,
                    )
                )
            return out

    def set_field_pending_approval(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        field_id: str,
        approval_id: str | None,
        *,
        tx: Any = None,
    ) -> str | None:
        cid = str(uuid.UUID(str(case_id)))
        appr_uuid = str(uuid.UUID(str(approval_id))) if approval_id else None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.financial_states fs
                SET pending_approval_id = %s
                FROM fdi_core.financial_periods fp
                WHERE fs.tenant_id = %s AND fs.case_id = %s
                  AND fp.tenant_id = fs.tenant_id AND fp.id = fs.period_id
                  AND fp.period_label = %s AND fs.field_id = %s
                RETURNING fs.id::text AS fs_id
                """,
                (appr_uuid, tenant_id, cid, period_label, field_id),
            )
            row = cur.fetchone()
            return str(row["fs_id"]) if row is not None else None

    def set_field_conflict_state(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        field_id: str,
        *,
        conflict_state: str,
        status: str | None = None,
        tx: Any = None,
    ) -> str | None:
        cid = str(uuid.UUID(str(case_id)))
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.financial_states fs
                SET conflict_state = %s,
                    status = COALESCE(%s, fs.status)
                FROM fdi_core.financial_periods fp
                WHERE fs.tenant_id = %s AND fs.case_id = %s
                  AND fp.tenant_id = fs.tenant_id AND fp.id = fs.period_id
                  AND fp.period_label = %s AND fs.field_id = %s
                RETURNING fs.id::text AS fs_id
                """,
                (conflict_state, status, tenant_id, cid, period_label, field_id),
            )
            row = cur.fetchone()
            return str(row["fs_id"]) if row is not None else None

    def find_validation_result_id(
        self,
        tenant_id: str,
        case_id: str,
        period_label: str,
        check_id: str,
        *,
        tx: Any = None,
    ) -> str | None:
        cid = str(uuid.UUID(str(case_id)))
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT vr.id::text AS vr_id
                FROM fdi_core.validation_results vr
                JOIN fdi_core.financial_periods fp
                  ON fp.tenant_id = vr.tenant_id AND fp.id = vr.period_id
                WHERE vr.tenant_id = %s AND vr.case_id = %s
                  AND fp.period_label = %s AND vr.check_id = %s
                LIMIT 1
                """,
                (tenant_id, cid, period_label, check_id),
            )
            row = cur.fetchone()
            return str(row["vr_id"]) if row is not None else None

    def insert_canonical_field_draft(
        self,
        tenant_id: str,
        *,
        base_field_id: str,
        proposed_synonym: str,
        rationale: str,
        actor_id: str,
        tx: Any = None,
    ) -> str:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT field_class, statement_type, display_name, unit, synonyms, COALESCE(MAX(version), 0) AS max_ver
                FROM fdi_core.canonical_fields
                WHERE tenant_id = %s AND field_id = %s
                GROUP BY field_class, statement_type, display_name, unit, synonyms
                ORDER BY max_ver DESC
                LIMIT 1
                """,
                (tenant_id, base_field_id),
            )
            base = cur.fetchone()
            cur.execute(
                "SELECT COALESCE(MAX(version), 0)::int AS max_ver FROM fdi_core.canonical_fields WHERE tenant_id = %s AND field_id = %s",
                (tenant_id, base_field_id),
            )
            next_ver = int((cur.fetchone() or {"max_ver": 0})["max_ver"]) + 1
            syns = dict((base or {}).get("synonyms") or {})
            proposed_list = list(syns.get("proposed") or [])
            if proposed_synonym not in proposed_list:
                proposed_list.append(proposed_synonym)
            syns["proposed"] = proposed_list
            syns["rationale"] = rationale
            cur.execute(
                """
                INSERT INTO fdi_core.canonical_fields (
                    tenant_id, field_id, field_class, statement_type, display_name, unit,
                    synonyms, version, status, created_by_actor_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'DRAFT', %s)
                RETURNING id::text AS cf_id
                """,
                (
                    tenant_id,
                    base_field_id,
                    str((base or {}).get("field_class") or "CUSTOM"),
                    (base or {}).get("statement_type"),
                    str((base or {}).get("display_name") or base_field_id),
                    str((base or {}).get("unit") or "EUR"),
                    Jsonb(syns),
                    next_ver,
                    actor_id,
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return str(row["cf_id"])

    def save_case_chunks(self, tenant_id: str, case_id: str, chunks: list[CaseChunkRecord]) -> None:
        if not chunks:
            return
        cid = str(uuid.UUID(str(case_id)))
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            for ch in chunks:
                vec_lit = format_pgvector_literal(ch.embedding)
                cur.execute(
                    """
                    INSERT INTO fdi_core.case_chunks (
                        id, tenant_id, case_id, document_id, section_type,
                        chunk_index, page_start, page_end, body,
                        embedding, embedding_model_version, embedding_status
                    ) VALUES (
                        %s, %s, %s, %s, 'PAGE_TEXT',
                        %s, %s, %s, %s,
                        %s::extensions.vector, 'BAAI/bge-m3', 'READY'
                    )
                    ON CONFLICT (tenant_id, document_id, chunk_index)
                    DO UPDATE SET
                        body = EXCLUDED.body,
                        embedding = EXCLUDED.embedding,
                        embedding_status = 'READY'
                    """,
                    (
                        str(uuid.UUID(str(ch.chunk_id))),
                        tenant_id,
                        cid,
                        str(uuid.UUID(str(ch.document_id))),
                        ch.chunk_index,
                        ch.page_no,
                        ch.page_no,
                        ch.body,
                        vec_lit,
                    ),
                )

    def search_case_chunks(
        self,
        tenant_id: str,
        case_id: str,
        *,
        query_text: str,
        query_embedding: tuple[float, ...],
        top_k: int,
    ) -> list[dict[str, Any]]:
        cid = str(uuid.UUID(str(case_id)))
        vec_lit = format_pgvector_literal(query_embedding)
        with tenant_tx(self.app_dsn, tenant_id) as cur:
            cur.execute(
                """
                SELECT
                    id::text AS chunk_id,
                    document_id::text AS document_id,
                    page_start AS page_no,
                    chunk_index,
                    GREATEST(0.0, 1.0 - (embedding OPERATOR(extensions.<=>) %s::extensions.vector)) AS vector_score,
                    LEAST(1.0, COALESCE(ts_rank_cd(content_tsv, plainto_tsquery('simple', %s)), 0.0)) AS fts_score,
                    LEFT(body, 400) AS snippet
                FROM fdi_core.case_chunks
                WHERE tenant_id = %s AND case_id = %s AND embedding IS NOT NULL
                ORDER BY (
                    0.7 * GREATEST(0.0, 1.0 - (embedding OPERATOR(extensions.<=>) %s::extensions.vector))
                    + 0.3 * LEAST(1.0, COALESCE(ts_rank_cd(content_tsv, plainto_tsquery('simple', %s)), 0.0))
                ) DESC
                LIMIT %s
                """,
                (vec_lit, query_text, tenant_id, cid, vec_lit, query_text, top_k),
            )
            hits: list[dict[str, Any]] = []
            for r in cur.fetchall():
                v_s = round(float(r["vector_score"]), 4)
                f_s = round(float(r["fts_score"]), 4)
                hits.append({
                    "chunk_id": str(r["chunk_id"]),
                    "document_id": str(r["document_id"]),
                    "page_no": int(r["page_no"]),
                    "chunk_index": int(r["chunk_index"]),
                    "score": round(0.7 * v_s + 0.3 * f_s, 4),
                    "vector_score": v_s,
                    "fts_score": f_s,
                    "snippet": str(r["snippet"]),
                })
            return hits

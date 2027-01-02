"""PostgreSQL 16 FORCE-RLS Governance Repository implementing `GovernanceRepositoryPort` with ACID UoW."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from psycopg.types.json import Jsonb

from src.fdi_core.adapters.postgres_repos import (
    plain_tx,
    use_tenant_cursor,
)
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.dmn_port import DmnModelRecord
from src.fdi_core.ports.governance_ports import (
    KpiEventRecord,
    PlatformTemplateRecord,
    PolicyPackRecord,
    PolicyRagChunkRecord,
    PolicyRagHitRecord,
    PromptEvalRecord,
    PromptRegistryRecord,
)
from src.fdi_core.validation.baseline_packs import BASELINE_PACK_SPECS
from src.fdi_core.validation.benchmark_and_prompts import deterministic_hash_embedding


def _as_uuid(val: str) -> str:
    return str(uuid.UUID(str(val)))


def _vec_literal(vec: tuple[float, ...]) -> str:
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


_ALLOWED_RATIO_STATUSES = frozenset({
    "OK", "INSUFFICIENT_DATA", "DIV_BY_ZERO", "NEGATIVE_OR_ZERO_EBITDA",
    "NET_CASH", "NEGATIVE_EBIT", "NEGATIVE_EQUITY", "INPUT_CHECK_FAILED",
    "POLICY_UNDEFINED", "EXEMPT", "NOT_APPLICABLE",
})
_ALLOWED_VERDICTS = frozenset({
    "NONE",
    "WITHIN_REFERENCE",
    "ADVISORY_REFERENCE",
    "OUTSIDE_REFERENCE",
    "NOT_APPLICABLE_EXEMPT",
    "POLICY_UNDEFINED",
})
_LEGACY_VERDICT_MAP = {
    "PASS": "WITHIN_REFERENCE",
    "ADVISORY": "ADVISORY_REFERENCE",
    "BREACH": "OUTSIDE_REFERENCE",
    "EXEMPT": "NOT_APPLICABLE_EXEMPT",
    "NOT_APPLICABLE": "NOT_APPLICABLE_EXEMPT",
}


def _normalize_ratio_status(raw: str | None) -> str:
    mapping = {
        "MISSING_INPUTS": "INSUFFICIENT_DATA",
        "DIVISION_BY_ZERO": "DIV_BY_ZERO",
        "PARTIAL": "INSUFFICIENT_DATA",
        "NEGATIVE_NUMERATOR": "NEGATIVE_OR_ZERO_EBITDA",
    }
    s = mapping.get(str(raw or "INSUFFICIENT_DATA"), str(raw or "INSUFFICIENT_DATA"))
    return s if s in _ALLOWED_RATIO_STATUSES else "POLICY_UNDEFINED"


def _normalize_verdict(raw: str | None) -> str:
    v = str(raw or "NONE").upper()
    v = _LEGACY_VERDICT_MAP.get(v, v)
    return v if v in _ALLOWED_VERDICTS else "NONE"


class PostgresGovernanceRepository:
    """Live PostgreSQL 16 FORCE-RLS implementation of `GovernanceRepositoryPort`."""

    def __init__(self, *, app_dsn: str) -> None:
        self.app_dsn = app_dsn

    # ------------------------------------------------------------------
    # Platform Baseline Packs (fdi_platform.default_dmn_templates)
    # ------------------------------------------------------------------

    @staticmethod
    def _tpl_row(row: dict[str, Any]) -> PlatformTemplateRecord:
        return PlatformTemplateRecord(
            template_key=str(row["template_key"]),
            version=int(row["version"]),
            release_tag=str(row.get("release_tag") or "v1.0.0"),
            country_code=str(row["country_code"]).strip() if row.get("country_code") else None,
            primary_gaap=str(row.get("primary_gaap") or "IFRS"),
            effective_from=str(row.get("effective_from") or "2026-01-01"),
            effective_to=str(row["effective_to"]) if row.get("effective_to") else None,
            dmn_xml=str(row["dmn_xml"]),
            xml_sha256=str(row["xml_sha256"]),
            source_references=list(row.get("source_references") or []),
            synonym_pack=dict(row.get("synonym_pack") or {}),
        )

    def list_platform_templates(self) -> list[PlatformTemplateRecord]:
        with plain_tx(self.app_dsn) as cur:
            cur.execute(
                """
                SELECT template_key, version, release_tag, country_code, primary_gaap,
                       effective_from, effective_to, dmn_xml, xml_sha256,
                       source_references, synonym_pack
                FROM fdi_platform.default_dmn_templates
                ORDER BY template_key ASC, version ASC
                """
            )
            rows = cur.fetchall()
        if rows:
            return [self._tpl_row(r) for r in rows]
        return [
            PlatformTemplateRecord(
                template_key=s.template_key,
                version=s.version,
                release_tag=s.release_tag,
                country_code=s.country_code,
                primary_gaap=s.primary_gaap,
                effective_from=s.effective_from,
                effective_to=s.effective_to,
                dmn_xml=s.load_xml(),
                xml_sha256=s.xml_sha256(),
                source_references=list(s.source_references),
                synonym_pack={k: list(v) for k, v in s.synonym_pack.items()},
            )
            for s in BASELINE_PACK_SPECS
        ]

    def get_platform_template(
        self, template_key: str, *, version: int | None = None
    ) -> PlatformTemplateRecord | None:
        with plain_tx(self.app_dsn) as cur:
            if version is not None:
                cur.execute(
                    """
                    SELECT template_key, version, release_tag, country_code, primary_gaap,
                           effective_from, effective_to, dmn_xml, xml_sha256,
                           source_references, synonym_pack
                    FROM fdi_platform.default_dmn_templates
                    WHERE template_key = %s AND version = %s
                    """,
                    (template_key, version),
                )
            else:
                cur.execute(
                    """
                    SELECT template_key, version, release_tag, country_code, primary_gaap,
                           effective_from, effective_to, dmn_xml, xml_sha256,
                           source_references, synonym_pack
                    FROM fdi_platform.default_dmn_templates
                    WHERE template_key = %s
                    ORDER BY version DESC
                    LIMIT 1
                    """,
                    (template_key,),
                )
            row = cur.fetchone()
        return self._tpl_row(row) if row else None

    @staticmethod
    def _dmn_row(row: dict[str, Any]) -> DmnModelRecord:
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

    def create_dmn_draft_with_lineage(
        self,
        tenant_id: str,
        *,
        model_key: str,
        layer: str,
        dmn_xml: str,
        xml_sha256: str,
        created_by_actor_id: str,
        platform_template_key: str | None = None,
        platform_template_version: int | None = None,
        platform_release_tag: str | None = None,
        tx: Any = None,
    ) -> DmnModelRecord:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT COALESCE(MAX(version), 1)::int AS max_ver FROM fdi_core.dmn_models WHERE tenant_id = %s AND model_key = %s",
                (tenant_id, model_key),
            )
            next_ver = int((cur.fetchone() or {"max_ver": 1})["max_ver"]) + 1
            cur.execute(
                """
                INSERT INTO fdi_core.dmn_models (
                    tenant_id, model_key, layer, version, dmn_xml, xml_sha256,
                    platform_template_key, platform_template_version, platform_release_tag,
                    status, created_by_actor_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'DRAFT', %s)
                RETURNING *
                """,
                (
                    tenant_id,
                    model_key,
                    layer,
                    next_ver,
                    dmn_xml,
                    xml_sha256,
                    platform_template_key,
                    platform_template_version,
                    platform_release_tag,
                    created_by_actor_id,
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return self._dmn_row(row)

    def set_dmn_model_status(
        self,
        tenant_id: str,
        model_id: str,
        *,
        status: str,
        approved_by_actor_id: str | None = None,
        tx: Any = None,
    ) -> DmnModelRecord:
        mid = _as_uuid(model_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                UPDATE fdi_core.dmn_models
                SET status = %s,
                    approved_by_actor_id = COALESCE(%s, approved_by_actor_id)
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (status, approved_by_actor_id, tenant_id, mid),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="DMN model not found.")
            return self._dmn_row(row)

    def activate_dmn_model(
        self,
        tenant_id: str,
        model_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> DmnModelRecord:
        mid = _as_uuid(model_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.dmn_models WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, mid),
            )
            target = cur.fetchone()
            if target is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="DMN model not found.")

            # Carry forward benchmark_suite from outgoing active NEUTRAL_HEALTH model if present
            carried_suite: dict[str, Any] | None = None
            if target["layer"] == "NEUTRAL_HEALTH":
                cur.execute(
                    """
                    SELECT golden_vector_report FROM fdi_core.dmn_models
                    WHERE tenant_id = %s AND layer = 'NEUTRAL_HEALTH' AND status = 'ACTIVE' AND id <> %s
                    ORDER BY version DESC LIMIT 1
                    """,
                    (tenant_id, mid),
                )
                prev_row = cur.fetchone()
                if prev_row and isinstance(prev_row.get("golden_vector_report"), dict):
                    carried_suite = prev_row["golden_vector_report"].get("benchmark_suite")

            cur.execute(
                """
                UPDATE fdi_core.dmn_models
                SET status = 'RETIRED'
                WHERE tenant_id = %s AND layer = %s AND status = 'ACTIVE' AND id <> %s
                """,
                (tenant_id, target["layer"], mid),
            )
            merged_report = dict(target.get("golden_vector_report") or {})
            if carried_suite is not None and "benchmark_suite" not in merged_report:
                merged_report["benchmark_suite"] = carried_suite

            cur.execute(
                """
                UPDATE fdi_core.dmn_models
                SET status = 'ACTIVE',
                    approved_by_actor_id = %s,
                    activated_at = now(),
                    golden_vector_report = %s
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (approved_by_actor_id, Jsonb(merged_report) if merged_report else None, tenant_id, mid),
            )
            row = cur.fetchone()
            assert row is not None
            return self._dmn_row(row)

    def get_active_policy_overlay_dmn(
        self, tenant_id: str, *, policy_pack_id: str | None = None, tx: Any = None
    ) -> DmnModelRecord | None:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            if policy_pack_id:
                cur.execute(
                    """
                    SELECT dm.*
                    FROM fdi_core.policy_packs pp
                    JOIN fdi_core.dmn_models dm
                      ON dm.tenant_id = pp.tenant_id AND dm.id = pp.dmn_model_id
                    WHERE pp.tenant_id = %s AND pp.id = %s AND pp.status = 'ACTIVE'
                    """,
                    (tenant_id, _as_uuid(policy_pack_id)),
                )
                row = cur.fetchone()
                if row is not None:
                    return self._dmn_row(row)
                return None
            cur.execute(
                """
                SELECT * FROM fdi_core.dmn_models
                WHERE tenant_id = %s AND layer = 'POLICY_OVERLAY' AND status = 'ACTIVE'
                ORDER BY version DESC LIMIT 1
                """,
                (tenant_id,),
            )
            row = cur.fetchone()
            return self._dmn_row(row) if row else None

    # ------------------------------------------------------------------
    # Configurable Benchmark Suite (§9D) — stored inside FORCE-RLS active NEUTRAL_HEALTH golden_vector_report
    # ------------------------------------------------------------------

    def get_benchmark_suite(self, tenant_id: str, *, tx: Any = None) -> dict[str, Any]:
        default = {"target_segments": ["SME_GENERAL"], "dry_run_tolerance_pct": "2.0", "profiles": []}
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT golden_vector_report FROM fdi_core.dmn_models
                WHERE tenant_id = %s AND layer = 'NEUTRAL_HEALTH' AND status = 'ACTIVE'
                ORDER BY version DESC LIMIT 1
                """,
                (tenant_id,),
            )
            row = cur.fetchone()
        if row and isinstance(row.get("golden_vector_report"), dict):
            suite = row["golden_vector_report"].get("benchmark_suite")
            if isinstance(suite, dict):
                return {
                    "target_segments": list(suite.get("target_segments") or ["SME_GENERAL"]),
                    "dry_run_tolerance_pct": str(suite.get("dry_run_tolerance_pct") or "2.0"),
                    "profiles": list(suite.get("profiles") or []),
                }
        return default

    def save_benchmark_suite(self, tenant_id: str, suite: dict[str, Any], *, tx: Any = None) -> dict[str, Any]:
        normalized = {
            "target_segments": list(suite.get("target_segments") or ["SME_GENERAL"]),
            "dry_run_tolerance_pct": str(suite.get("dry_run_tolerance_pct") or "2.0"),
            "profiles": list(suite.get("profiles") or []),
        }
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT id, golden_vector_report FROM fdi_core.dmn_models
                WHERE tenant_id = %s AND layer = 'NEUTRAL_HEALTH' AND status = 'ACTIVE'
                ORDER BY version DESC LIMIT 1 FOR UPDATE
                """,
                (tenant_id,),
            )
            row = cur.fetchone()
            if row is not None:
                merged = dict(row.get("golden_vector_report") or {})
                merged["benchmark_suite"] = normalized
                cur.execute(
                    "UPDATE fdi_core.dmn_models SET golden_vector_report = %s WHERE tenant_id = %s AND id = %s",
                    (Jsonb(merged), tenant_id, row["id"]),
                )
        return normalized

    # ------------------------------------------------------------------
    # Policy Packs & Policy RAG (vector(1024) HNSW + FTS Hybrid)
    # ------------------------------------------------------------------

    @staticmethod
    def _pp_row(row: dict[str, Any]) -> PolicyPackRecord:
        return PolicyPackRecord(
            policy_pack_id=str(row["id"]),
            tenant_id=str(row["tenant_id"]),
            pack_code=str(row["pack_code"]),
            version=int(row["version"]),
            document_language=str(row["document_language"]),
            effective_from=str(row["effective_from"]) if row.get("effective_from") else None,
            dmn_model_id=str(row["dmn_model_id"]) if row.get("dmn_model_id") else None,
            source_document_uris=list(row.get("source_document_uris") or []),
            status=str(row["status"]),
            row_version=int(row.get("row_version", 1)),
            created_by_actor_id=row.get("created_by_actor_id"),
            approved_by_actor_id=row.get("approved_by_actor_id"),
            chunk_count=int(row.get("chunk_count") or 0),
        )

    def create_policy_pack(
        self,
        tenant_id: str,
        *,
        pack_code: str,
        document_language: str,
        effective_from: str | None,
        dmn_model_id: str | None,
        source_document_uris: list[dict[str, Any]],
        created_by_actor_id: str,
        tx: Any = None,
    ) -> PolicyPackRecord:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT COALESCE(MAX(version), 0)::int AS max_ver FROM fdi_core.policy_packs WHERE tenant_id = %s AND pack_code = %s",
                (tenant_id, pack_code),
            )
            next_ver = int((cur.fetchone() or {"max_ver": 0})["max_ver"]) + 1
            cur.execute(
                """
                INSERT INTO fdi_core.policy_packs (
                    tenant_id, pack_code, version, document_language, effective_from,
                    dmn_model_id, source_document_uris, status, created_by_actor_id
                ) VALUES (%s, %s, %s, %s, CAST(%s AS date), %s, %s, 'DRAFT', %s)
                RETURNING *, 0 AS chunk_count
                """,
                (
                    tenant_id,
                    pack_code,
                    next_ver,
                    document_language,
                    effective_from,
                    _as_uuid(dmn_model_id) if dmn_model_id else None,
                    Jsonb(source_document_uris),
                    created_by_actor_id,
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return self._pp_row(row)

    def get_policy_pack(self, tenant_id: str, policy_pack_id: str, *, tx: Any = None) -> PolicyPackRecord | None:
        try:
            pid = _as_uuid(policy_pack_id)
        except ValueError:
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT pp.*,
                       (SELECT count(*)::int FROM fdi_core.policy_rag_chunks c
                        WHERE c.tenant_id = pp.tenant_id AND c.policy_pack_id = pp.id) AS chunk_count
                FROM fdi_core.policy_packs pp
                WHERE pp.tenant_id = %s AND pp.id = %s
                """,
                (tenant_id, pid),
            )
            row = cur.fetchone()
            return self._pp_row(row) if row else None

    def list_policy_packs(self, tenant_id: str, *, tx: Any = None) -> list[PolicyPackRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT pp.*,
                       (SELECT count(*)::int FROM fdi_core.policy_rag_chunks c
                        WHERE c.tenant_id = pp.tenant_id AND c.policy_pack_id = pp.id) AS chunk_count
                FROM fdi_core.policy_packs pp
                WHERE pp.tenant_id = %s
                ORDER BY pp.pack_code ASC, pp.version ASC
                """,
                (tenant_id,),
            )
            return [self._pp_row(r) for r in cur.fetchall()]

    def get_active_policy_pack(self, tenant_id: str, *, tx: Any = None) -> PolicyPackRecord | None:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                SELECT pp.*,
                       (SELECT count(*)::int FROM fdi_core.policy_rag_chunks c
                        WHERE c.tenant_id = pp.tenant_id AND c.policy_pack_id = pp.id) AS chunk_count
                FROM fdi_core.policy_packs pp
                WHERE pp.tenant_id = %s AND pp.status = 'ACTIVE'
                ORDER BY pp.activated_at DESC NULLS LAST, pp.version DESC
                LIMIT 1
                """,
                (tenant_id,),
            )
            row = cur.fetchone()
            return self._pp_row(row) if row else None

    def update_policy_pack_dmn_and_uris(
        self,
        tenant_id: str,
        policy_pack_id: str,
        *,
        dmn_model_id: str | None = None,
        source_document_uris: list[dict[str, Any]] | None = None,
        status: str | None = None,
        tx: Any = None,
    ) -> PolicyPackRecord:
        pid = _as_uuid(policy_pack_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT status FROM fdi_core.policy_packs WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, pid),
            )
            existing = cur.fetchone()
            if existing is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Policy pack not found.")
            if (dmn_model_id is not None or source_document_uris is not None) and str(existing["status"]) != "DRAFT":
                raise FdiProblemError(
                    status=409,
                    error_code="POLICY_PACK_IMMUTABLE",
                    title="Policy Pack Immutable",
                    detail=f"Policy pack in status '{existing['status']}' cannot be modified; create a new version instead.",
                )
            cur.execute(
                """
                UPDATE fdi_core.policy_packs
                SET dmn_model_id = COALESCE(%s, dmn_model_id),
                    source_document_uris = COALESCE(%s, source_document_uris),
                    status = COALESCE(%s, status)
                WHERE tenant_id = %s AND id = %s
                RETURNING id
                """,
                (
                    _as_uuid(dmn_model_id) if dmn_model_id else None,
                    Jsonb(source_document_uris) if source_document_uris is not None else None,
                    status,
                    tenant_id,
                    pid,
                ),
            )
        rec = self.get_policy_pack(tenant_id, policy_pack_id, tx=tx)
        assert rec is not None
        return rec

    def activate_policy_pack(
        self,
        tenant_id: str,
        policy_pack_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> PolicyPackRecord:
        pid = _as_uuid(policy_pack_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.policy_packs WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, pid),
            )
            target = cur.fetchone()
            if target is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Policy pack not found.")
            cur.execute(
                """
                UPDATE fdi_core.policy_packs
                SET status = 'RETIRED'
                WHERE tenant_id = %s AND pack_code = %s AND status = 'ACTIVE' AND id <> %s
                """,
                (tenant_id, target["pack_code"], pid),
            )
            cur.execute(
                """
                UPDATE fdi_core.policy_packs
                SET status = 'ACTIVE', approved_by_actor_id = %s, activated_at = now()
                WHERE tenant_id = %s AND id = %s
                """,
                (approved_by_actor_id, tenant_id, pid),
            )
            if target.get("dmn_model_id"):
                self.activate_dmn_model(
                    tenant_id,
                    str(target["dmn_model_id"]),
                    approved_by_actor_id=approved_by_actor_id,
                    tx=cur,
                )
        rec = self.get_policy_pack(tenant_id, policy_pack_id, tx=tx)
        assert rec is not None
        return rec

    def replace_policy_rag_chunks(
        self,
        tenant_id: str,
        policy_pack_id: str,
        chunks: list[PolicyRagChunkRecord],
        *,
        tx: Any = None,
    ) -> int:
        pid = _as_uuid(policy_pack_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "DELETE FROM fdi_core.policy_rag_chunks WHERE tenant_id = %s AND policy_pack_id = %s",
                (tenant_id, pid),
            )
            for c in chunks:
                emb_lit = _vec_literal(c.embedding) if c.embedding is not None else None
                cur.execute(
                    """
                    INSERT INTO fdi_core.policy_rag_chunks (
                        tenant_id, policy_pack_id, source_file_name, document_language,
                        section_path, page_no, chunk_index, body, embedding, embedding_model_version
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, CAST(%s AS extensions.vector(1024)), %s
                    )
                    """,
                    (
                        tenant_id,
                        pid,
                        c.source_file_name,
                        c.document_language,
                        c.section_path,
                        c.page_no,
                        c.chunk_index,
                        c.body,
                        emb_lit,
                        c.embedding_model_version,
                    ),
                )
        return len(chunks)

    def search_policy_rag_chunks(
        self,
        tenant_id: str,
        *,
        query: str,
        query_embedding: tuple[float, ...] | None = None,
        policy_pack_id: str | None = None,
        document_language: str | None = None,
        top_k: int = 10,
    ) -> list[PolicyRagHitRecord]:
        q_emb = _vec_literal(query_embedding or deterministic_hash_embedding(query))
        clauses = ["tenant_id = %s"]
        params: list[Any] = [q_emb, query, tenant_id]
        if policy_pack_id:
            clauses.append("policy_pack_id = %s")
            params.append(_as_uuid(policy_pack_id))
        if document_language:
            clauses.append("lower(document_language) = lower(%s)")
            params.append(document_language)
        where_sql = " AND ".join(clauses)
        params.append(top_k)

        with use_tenant_cursor(self.app_dsn, tenant_id, None) as cur:
            cur.execute(
                f"""
                SELECT
                    id::text AS chunk_id,
                    policy_pack_id::text AS policy_pack_id,
                    source_file_name,
                    document_language,
                    section_path,
                    page_no,
                    chunk_index,
                    body,
                    CASE WHEN embedding IS NOT NULL
                         THEN GREATEST(0.0, 1.0 - (embedding OPERATOR(extensions.<=>) CAST(%s AS extensions.vector(1024))))
                         ELSE 0.0 END AS vector_score,
                    ts_rank_cd(content_tsv, plainto_tsquery('simple', %s)) AS fts_score
                FROM fdi_core.policy_rag_chunks
                WHERE {where_sql}
                ORDER BY (0.55 * CASE WHEN embedding IS NOT NULL
                                      THEN GREATEST(0.0, 1.0 - (embedding OPERATOR(extensions.<=>) CAST(%s AS extensions.vector(1024))))
                                      ELSE 0.0 END
                        + 0.45 * LEAST(1.0, ts_rank_cd(content_tsv, plainto_tsquery('simple', %s)))) DESC,
                         page_no ASC NULLS LAST,
                         chunk_index ASC
                LIMIT %s
                """,
                (params[0], params[1], *params[2:-1], q_emb, query, params[-1]),
            )
            rows = cur.fetchall()

        hits: list[PolicyRagHitRecord] = []
        for r in rows:
            vs = float(r.get("vector_score") or 0.0)
            fs = min(1.0, float(r.get("fts_score") or 0.0))
            hits.append(
                PolicyRagHitRecord(
                    chunk_id=str(r["chunk_id"]),
                    policy_pack_id=str(r["policy_pack_id"]),
                    source_file_name=str(r["source_file_name"]),
                    document_language=str(r["document_language"]),
                    section_path=r.get("section_path"),
                    page_no=int(r["page_no"]) if r.get("page_no") is not None else None,
                    chunk_index=int(r["chunk_index"]),
                    score=round(0.55 * vs + 0.45 * fs, 6),
                    vector_score=round(vs, 6),
                    fts_score=round(fs, 6),
                    snippet=str(r["body"])[:500],
                )
            )
        return hits

    # ------------------------------------------------------------------
    # Case Overlay State & Case Overlay Ratios
    # ------------------------------------------------------------------

    def update_case_overlay_state(
        self,
        tenant_id: str,
        case_id: str,
        *,
        overlay_enabled: bool,
        pinned_policy_pack_id: str | None = None,
        case_inputs: dict[str, Any] | None = None,
        expected_row_version: int | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        cid = _as_uuid(case_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT id, row_version, case_inputs FROM fdi_core.cases WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, cid),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
            if expected_row_version is not None and int(row["row_version"]) != expected_row_version:
                raise FdiProblemError(
                    status=412,
                    error_code="PRECONDITION_FAILED",
                    title="Precondition Failed",
                    detail=f"Case version mismatch: expected {expected_row_version}, current {row['row_version']}.",
                )
            merged_inputs = dict(row.get("case_inputs") or {})
            if case_inputs:
                merged_inputs.update(case_inputs)
            cur.execute(
                """
                UPDATE fdi_core.cases
                SET overlay_enabled = %s,
                    pinned_policy_pack_id = %s,
                    case_inputs = %s,
                    overlay_recalculated_at = CASE WHEN %s THEN now() ELSE overlay_recalculated_at END
                WHERE tenant_id = %s AND id = %s
                RETURNING id::text AS case_id, row_version, overlay_enabled, pinned_policy_pack_id::text AS pinned_policy_pack_id, case_inputs
                """,
                (
                    overlay_enabled,
                    _as_uuid(pinned_policy_pack_id) if (overlay_enabled and pinned_policy_pack_id) else None,
                    Jsonb(merged_inputs),
                    overlay_enabled,
                    tenant_id,
                    cid,
                ),
            )
            updated = cur.fetchone()
            assert updated is not None
            return dict(updated)

    def save_policy_overlay_ratios(
        self,
        tenant_id: str,
        case_id: str,
        *,
        period_ratios: dict[str, dict[str, Any]],
        dmn_model_id: str,
        dmn_xml_sha256: str,
        tx: Any = None,
    ) -> int:
        cid = _as_uuid(case_id)
        mid = _as_uuid(dmn_model_id)
        saved = 0
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT id::text AS period_id, period_label FROM fdi_core.financial_periods WHERE tenant_id = %s AND case_id = %s",
                (tenant_id, cid),
            )
            period_map = {str(r["period_label"]): str(r["period_id"]) for r in cur.fetchall()}
            for plabel, ratios in period_ratios.items():
                pid = period_map.get(plabel)
                if not pid:
                    continue
                for ratio_id, robj in ratios.items():
                    val = Decimal(str(robj["value"])) if robj.get("value") is not None else None
                    cur.execute(
                        """
                        INSERT INTO fdi_core.case_ratios (
                            tenant_id, case_id, period_id, ratio_id, layer,
                            dmn_model_id, dmn_xml_sha256, value, status, threshold_verdict, uwc_clause
                        ) VALUES (%s, %s, %s, %s, 'POLICY_OVERLAY', %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (tenant_id, case_id, period_id, ratio_id, layer) DO UPDATE SET
                            dmn_model_id = EXCLUDED.dmn_model_id,
                            dmn_xml_sha256 = EXCLUDED.dmn_xml_sha256,
                            value = EXCLUDED.value,
                            status = EXCLUDED.status,
                            threshold_verdict = EXCLUDED.threshold_verdict,
                            uwc_clause = EXCLUDED.uwc_clause,
                            updated_at = now()
                        """,
                        (
                            tenant_id,
                            cid,
                            pid,
                            ratio_id,
                            mid,
                            dmn_xml_sha256,
                            val,
                            _normalize_ratio_status(robj.get("status")),
                            _normalize_verdict(robj.get("threshold_verdict")),
                            robj.get("uwc_clause"),
                        ),
                    )
                    saved += 1
        return saved

    # ------------------------------------------------------------------
    # Prompt Registry & Eval Runs
    # ------------------------------------------------------------------

    def list_locked_prompts(self) -> list[PromptRegistryRecord]:
        with plain_tx(self.app_dsn) as cur:
            cur.execute(
                """
                SELECT prompt_key, tier, version, template_text, sha256
                FROM fdi_platform.locked_prompts
                ORDER BY prompt_key ASC, version ASC
                """
            )
            rows = cur.fetchall()
        return [
            PromptRegistryRecord(
                prompt_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"locked:{r['prompt_key']}:{r['version']}")),
                tenant_id=None,
                prompt_key=str(r["prompt_key"]),
                tier=str(r["tier"]),
                version=int(r["version"]),
                template_text=str(r["template_text"]),
                sha256=str(r["sha256"]),
                status="PLATFORM_LOCKED",
            )
            for r in rows
        ]

    @staticmethod
    def _prompt_row(row: dict[str, Any], latest_eval: dict[str, Any] | None = None) -> PromptRegistryRecord:
        return PromptRegistryRecord(
            prompt_id=str(row["id"]),
            tenant_id=str(row["tenant_id"]),
            prompt_key=str(row["prompt_key"]),
            tier=str(row["tier"]),
            version=int(row["version"]),
            template_text=str(row["template_text"]),
            sha256=str(row["sha256"]),
            status=str(row["status"]),
            row_version=int(row.get("row_version", 1)),
            created_by_actor_id=row.get("created_by_actor_id"),
            approved_by_actor_id=row.get("approved_by_actor_id"),
            latest_eval=latest_eval,
        )

    def _latest_eval_for(self, cur: Any, tenant_id: str, prompt_id: str) -> dict[str, Any] | None:
        cur.execute(
            """
            SELECT id::text AS eval_id, golden_precision, golden_recall, redteam_passed, report, created_at
            FROM fdi_core.prompt_eval_runs
            WHERE tenant_id = %s AND prompt_id = %s
            ORDER BY created_at DESC LIMIT 1
            """,
            (tenant_id, prompt_id),
        )
        ev = cur.fetchone()
        if ev is None:
            return None
        return {
            "eval_id": str(ev["eval_id"]),
            "golden_precision": f"{Decimal(str(ev['golden_precision'])):.4f}" if ev.get("golden_precision") is not None else "0.0000",
            "golden_recall": f"{Decimal(str(ev['golden_recall'])):.4f}" if ev.get("golden_recall") is not None else "0.0000",
            "redteam_passed": bool(ev["redteam_passed"]),
            "report": dict(ev.get("report") or {}),
            "created_at": ev["created_at"].isoformat(),
        }

    def list_tenant_prompts(self, tenant_id: str, *, tx: Any = None) -> list[PromptRegistryRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.prompt_registry WHERE tenant_id = %s ORDER BY prompt_key ASC, version ASC",
                (tenant_id,),
            )
            rows = cur.fetchall()
            return [self._prompt_row(r, self._latest_eval_for(cur, tenant_id, str(r["id"]))) for r in rows]

    def get_prompt(self, tenant_id: str, prompt_id: str, *, tx: Any = None) -> PromptRegistryRecord | None:
        try:
            pid = _as_uuid(prompt_id)
        except ValueError:
            return None
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.prompt_registry WHERE tenant_id = %s AND id = %s",
                (tenant_id, pid),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return self._prompt_row(row, self._latest_eval_for(cur, tenant_id, pid))

    def create_prompt_draft(
        self,
        tenant_id: str,
        *,
        prompt_key: str,
        tier: str,
        template_text: str,
        sha256: str,
        created_by_actor_id: str,
        tx: Any = None,
    ) -> PromptRegistryRecord:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT COALESCE(MAX(version), 0)::int AS max_ver FROM fdi_core.prompt_registry WHERE tenant_id = %s AND prompt_key = %s",
                (tenant_id, prompt_key),
            )
            next_ver = int((cur.fetchone() or {"max_ver": 0})["max_ver"]) + 1
            cur.execute(
                """
                INSERT INTO fdi_core.prompt_registry (
                    tenant_id, prompt_key, tier, version, template_text, sha256, status, created_by_actor_id
                ) VALUES (%s, %s, %s, %s, %s, %s, 'DRAFT', %s)
                RETURNING *
                """,
                (tenant_id, prompt_key, tier, next_ver, template_text, sha256, created_by_actor_id),
            )
            row = cur.fetchone()
            assert row is not None
            return self._prompt_row(row, None)

    def save_prompt_eval(
        self,
        tenant_id: str,
        *,
        prompt_id: str,
        golden_precision: str,
        golden_recall: str,
        redteam_passed: bool,
        report: dict[str, Any],
        tx: Any = None,
    ) -> PromptEvalRecord:
        pid = _as_uuid(prompt_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.prompt_eval_runs (
                    tenant_id, prompt_id, golden_precision, golden_recall, redteam_passed, report
                ) VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id::text AS eval_id, created_at
                """,
                (tenant_id, pid, Decimal(golden_precision), Decimal(golden_recall), redteam_passed, Jsonb(report)),
            )
            row = cur.fetchone()
            assert row is not None
            return PromptEvalRecord(
                eval_id=str(row["eval_id"]),
                tenant_id=tenant_id,
                prompt_id=pid,
                golden_precision=golden_precision,
                golden_recall=golden_recall,
                redteam_passed=redteam_passed,
                report=dict(report),
                created_at=row["created_at"].isoformat(),
            )

    def set_prompt_status(
        self,
        tenant_id: str,
        prompt_id: str,
        *,
        status: str,
        tx: Any = None,
    ) -> PromptRegistryRecord:
        pid = _as_uuid(prompt_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "UPDATE fdi_core.prompt_registry SET status = %s WHERE tenant_id = %s AND id = %s RETURNING *",
                (status, tenant_id, pid),
            )
            row = cur.fetchone()
            if row is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Prompt not found.")
            return self._prompt_row(row, self._latest_eval_for(cur, tenant_id, pid))

    def activate_prompt(
        self,
        tenant_id: str,
        prompt_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> PromptRegistryRecord:
        pid = _as_uuid(prompt_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.prompt_registry WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, pid),
            )
            target = cur.fetchone()
            if target is None:
                raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Prompt not found.")
            cur.execute(
                """
                UPDATE fdi_core.prompt_registry
                SET status = 'RETIRED'
                WHERE tenant_id = %s AND prompt_key = %s AND status = 'ACTIVE' AND id <> %s
                """,
                (tenant_id, target["prompt_key"], pid),
            )
            cur.execute(
                """
                UPDATE fdi_core.prompt_registry
                SET status = 'ACTIVE', approved_by_actor_id = %s
                WHERE tenant_id = %s AND id = %s
                RETURNING *
                """,
                (approved_by_actor_id, tenant_id, pid),
            )
            row = cur.fetchone()
            assert row is not None
            return self._prompt_row(row, self._latest_eval_for(cur, tenant_id, pid))

    # ------------------------------------------------------------------
    # Canonical Synonym Activation (Q3/A2)
    # ------------------------------------------------------------------

    def activate_canonical_field_draft(
        self,
        tenant_id: str,
        draft_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> dict[str, Any]:
        did = _as_uuid(draft_id)
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                "SELECT * FROM fdi_core.canonical_fields WHERE tenant_id = %s AND id = %s FOR UPDATE",
                (tenant_id, did),
            )
            draft = cur.fetchone()
            if draft is None:
                raise FdiProblemError(
                    status=404,
                    error_code="RESOURCE_NOT_FOUND",
                    title="Not Found",
                    detail="Canonical field synonym draft not found.",
                )
            cur.execute(
                """
                UPDATE fdi_core.canonical_fields
                SET status = 'RETIRED', updated_at = now()
                WHERE tenant_id = %s AND field_id = %s AND status = 'ACTIVE' AND id <> %s
                """,
                (tenant_id, draft["field_id"], did),
            )
            cur.execute(
                """
                UPDATE fdi_core.canonical_fields
                SET status = 'ACTIVE', approved_by_actor_id = %s, updated_at = now()
                WHERE tenant_id = %s AND id = %s
                RETURNING id::text AS draft_id, field_id, version, synonyms, status
                """,
                (approved_by_actor_id, tenant_id, did),
            )
            row = cur.fetchone()
            assert row is not None
            return dict(row)

    # ------------------------------------------------------------------
    # KPI Events & Active Retention Snapshots Check
    # ------------------------------------------------------------------

    def record_kpi_event(
        self,
        tenant_id: str,
        *,
        metric_name: str,
        metric_value: str,
        case_id: str | None = None,
        dimensions: dict[str, Any] | None = None,
        tx: Any = None,
    ) -> KpiEventRecord:
        with use_tenant_cursor(self.app_dsn, tenant_id, tx) as cur:
            cur.execute(
                """
                INSERT INTO fdi_core.kpi_events (tenant_id, case_id, metric_name, metric_value, dimensions)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id::text AS event_id, recorded_at
                """,
                (
                    tenant_id,
                    _as_uuid(case_id) if case_id else None,
                    metric_name,
                    Decimal(str(metric_value)),
                    Jsonb(dimensions or {}),
                ),
            )
            row = cur.fetchone()
            assert row is not None
            return KpiEventRecord(
                event_id=str(row["event_id"]),
                tenant_id=tenant_id,
                case_id=case_id,
                metric_name=metric_name,
                metric_value=str(metric_value),
                dimensions=dict(dimensions or {}),
                recorded_at=row["recorded_at"].isoformat(),
            )

    def list_kpi_events(
        self, tenant_id: str, *, window_days: int = 30, limit: int = 200
    ) -> list[KpiEventRecord]:
        with use_tenant_cursor(self.app_dsn, tenant_id, None) as cur:
            cur.execute(
                """
                SELECT id::text AS event_id, tenant_id::text AS tenant_id,
                       case_id::text AS case_id, metric_name, metric_value, dimensions, recorded_at
                FROM fdi_core.kpi_events
                WHERE tenant_id = %s AND recorded_at >= now() - (%s * INTERVAL '1 day')
                ORDER BY recorded_at DESC
                LIMIT %s
                """,
                (tenant_id, int(window_days), int(limit)),
            )
            rows = cur.fetchall()
        return [
            KpiEventRecord(
                event_id=str(r["event_id"]),
                tenant_id=str(r["tenant_id"]),
                case_id=r.get("case_id"),
                metric_name=str(r["metric_name"]),
                metric_value=str(r["metric_value"]),
                dimensions=dict(r.get("dimensions") or {}),
                recorded_at=r["recorded_at"].isoformat(),
            )
            for r in rows
        ]

    def count_active_retention_snapshots(self, tenant_id: str) -> int:
        with use_tenant_cursor(self.app_dsn, tenant_id, None) as cur:
            cur.execute(
                "SELECT count(*)::int AS cnt FROM fdi_core.verified_snapshots WHERE tenant_id = %s AND retention_until > CURRENT_DATE",
                (tenant_id,),
            )
            row = cur.fetchone()
            return int(row["cnt"]) if row else 0

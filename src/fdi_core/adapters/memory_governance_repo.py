"""In-memory Governance Repository implementing `GovernanceRepositoryPort` with full parity to Postgres 16 FORCE RLS."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from src.fdi_core.adapters.kie_dmn_adapter import InMemoryDmnModelRepository
from src.fdi_core.adapters.memory_analyst_repo import InMemoryAnalystTrustRepository
from src.fdi_core.adapters.memory_case_repo import InMemoryCaseRuntimeRepository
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
from src.fdi_core.validation.baseline_packs import (
    BASELINE_PACK_SPECS,
    LOCKED_PLATFORM_PROMPTS,
)
from src.fdi_core.validation.benchmark_and_prompts import (
    cosine_similarity,
    deterministic_hash_embedding,
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class InMemoryGovernanceRepository:
    """Zero-network governance repository wired to shared in-memory DMN, Case & Analyst repositories."""

    def __init__(
        self,
        *,
        dmn_models: InMemoryDmnModelRepository,
        cases: InMemoryCaseRuntimeRepository,
        analyst: InMemoryAnalystTrustRepository,
    ) -> None:
        self._dmn_models = dmn_models
        self._cases = cases
        self._analyst = analyst

        self._templates: dict[tuple[str, int], PlatformTemplateRecord] = {}
        for spec in BASELINE_PACK_SPECS:
            xml = spec.load_xml()
            self._templates[(spec.template_key, spec.version)] = PlatformTemplateRecord(
                template_key=spec.template_key,
                version=spec.version,
                release_tag=spec.release_tag,
                country_code=spec.country_code,
                primary_gaap=spec.primary_gaap,
                effective_from=spec.effective_from,
                effective_to=spec.effective_to,
                dmn_xml=xml,
                xml_sha256=hashlib.sha256(xml.encode("utf-8")).hexdigest(),
                source_references=list(spec.source_references),
                synonym_pack={k: list(v) for k, v in spec.synonym_pack.items()},
            )

        self._locked_prompts: list[PromptRegistryRecord] = []
        for idx, pr in enumerate(LOCKED_PLATFORM_PROMPTS, start=1):
            txt = str(pr["template_text"])
            self._locked_prompts.append(
                PromptRegistryRecord(
                    prompt_id=f"00000000-0000-0000-0000-00000000010{idx}",
                    tenant_id=None,
                    prompt_key=str(pr["prompt_key"]),
                    tier=str(pr["tier"]),
                    version=int(pr["version"]),
                    template_text=txt,
                    sha256=hashlib.sha256(txt.encode("utf-8")).hexdigest(),
                    status="PLATFORM_LOCKED",
                )
            )

        self._benchmark_suites: dict[str, dict[str, Any]] = {}
        self._policy_packs: dict[str, dict[str, PolicyPackRecord]] = {}
        self._policy_chunks: dict[str, dict[str, list[PolicyRagChunkRecord]]] = {}
        self._prompts: dict[str, dict[str, PromptRegistryRecord]] = {}
        self._prompt_evals: dict[str, list[PromptEvalRecord]] = {}
        self._kpi_events: dict[str, list[KpiEventRecord]] = {}
        self._active_synonyms: dict[tuple[str, str], dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # Platform Baseline Packs & Tenant DMN Lifecycle
    # ------------------------------------------------------------------

    def add_platform_template_for_test(self, rec: PlatformTemplateRecord) -> None:
        self._templates[(rec.template_key, rec.version)] = rec

    def list_platform_templates(self) -> list[PlatformTemplateRecord]:
        return sorted(self._templates.values(), key=lambda t: (t.template_key, t.version))

    def get_platform_template(
        self, template_key: str, *, version: int | None = None
    ) -> PlatformTemplateRecord | None:
        if version is not None:
            return self._templates.get((template_key, version))
        matches = [t for (k, _v), t in self._templates.items() if k == template_key]
        if not matches:
            return None
        return max(matches, key=lambda t: t.version)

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
        store = self._dmn_models._tenant_models.setdefault(tenant_id, {})
        existing_vers = [r.version for r in store.values() if r.model_key == model_key]
        next_ver = (max(existing_vers) + 1) if existing_vers else 2
        rec = DmnModelRecord(
            model_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            model_key=model_key,
            layer=layer,
            version=next_ver,
            dmn_xml=dmn_xml,
            xml_sha256=xml_sha256,
            status="DRAFT",
            is_platform_baseline=False,
            created_by_actor_id=created_by_actor_id,
            platform_template_key=platform_template_key,
            platform_template_version=platform_template_version,
            platform_release_tag=platform_release_tag,
        )
        store[rec.model_id] = rec
        return rec

    def set_dmn_model_status(
        self,
        tenant_id: str,
        model_id: str,
        *,
        status: str,
        approved_by_actor_id: str | None = None,
        tx: Any = None,
    ) -> DmnModelRecord:
        store = self._dmn_models._tenant_models.setdefault(tenant_id, {})
        cur = store.get(model_id)
        if cur is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="DMN model not found.")
        updated = DmnModelRecord(
            **{**cur.__dict__, "status": status, "row_version": cur.row_version + 1}
        )
        store[model_id] = updated
        return updated

    def activate_dmn_model(
        self,
        tenant_id: str,
        model_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> DmnModelRecord:
        store = self._dmn_models._tenant_models.setdefault(tenant_id, {})
        target = store.get(model_id)
        if target is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="DMN model not found.")
        for mid, existing in list(store.items()):
            if mid != model_id and existing.layer == target.layer and existing.status == "ACTIVE":
                store[mid] = DmnModelRecord(
                    **{**existing.__dict__, "status": "RETIRED", "row_version": existing.row_version + 1}
                )
        activated = DmnModelRecord(
            **{**target.__dict__, "status": "ACTIVE", "row_version": target.row_version + 1}
        )
        store[model_id] = activated
        return activated

    def get_active_policy_overlay_dmn(
        self, tenant_id: str, *, policy_pack_id: str | None = None, tx: Any = None
    ) -> DmnModelRecord | None:
        if policy_pack_id:
            pp = self.get_policy_pack(tenant_id, policy_pack_id, tx=tx)
            if pp and pp.status == "ACTIVE" and pp.dmn_model_id:
                rec = self._dmn_models.get_model(tenant_id, pp.dmn_model_id)
                if rec is not None:
                    return rec
            return None
        store = self._dmn_models._tenant_models.get(tenant_id, {})
        active = [r for r in store.values() if r.layer == "POLICY_OVERLAY" and r.status == "ACTIVE"]
        if not active:
            return None
        return max(active, key=lambda r: r.version)

    # ------------------------------------------------------------------
    # Configurable Benchmark Suite (§9D)
    # ------------------------------------------------------------------

    def get_benchmark_suite(self, tenant_id: str, *, tx: Any = None) -> dict[str, Any]:
        return dict(
            self._benchmark_suites.get(
                tenant_id,
                {"target_segments": ["SME_GENERAL"], "dry_run_tolerance_pct": "2.0", "profiles": []},
            )
        )

    def save_benchmark_suite(self, tenant_id: str, suite: dict[str, Any], *, tx: Any = None) -> dict[str, Any]:
        saved = {
            "target_segments": list(suite.get("target_segments") or ["SME_GENERAL"]),
            "dry_run_tolerance_pct": str(suite.get("dry_run_tolerance_pct") or "2.0"),
            "profiles": list(suite.get("profiles") or []),
        }
        self._benchmark_suites[tenant_id] = saved
        return dict(saved)

    # ------------------------------------------------------------------
    # Policy Packs & Policy RAG
    # ------------------------------------------------------------------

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
        store = self._policy_packs.setdefault(tenant_id, {})
        vers = [p.version for p in store.values() if p.pack_code == pack_code]
        next_ver = (max(vers) + 1) if vers else 1
        rec = PolicyPackRecord(
            policy_pack_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            pack_code=pack_code,
            version=next_ver,
            document_language=document_language,
            effective_from=effective_from,
            dmn_model_id=dmn_model_id,
            source_document_uris=list(source_document_uris),
            status="DRAFT",
            row_version=1,
            created_by_actor_id=created_by_actor_id,
            chunk_count=0,
        )
        store[rec.policy_pack_id] = rec
        return rec

    def get_policy_pack(self, tenant_id: str, policy_pack_id: str, *, tx: Any = None) -> PolicyPackRecord | None:
        rec = self._policy_packs.get(tenant_id, {}).get(policy_pack_id)
        if rec is None:
            return None
        cnt = len(self._policy_chunks.get(tenant_id, {}).get(policy_pack_id, []))
        return PolicyPackRecord(**{**rec.__dict__, "chunk_count": cnt})

    def list_policy_packs(self, tenant_id: str, *, tx: Any = None) -> list[PolicyPackRecord]:
        packs = list(self._policy_packs.get(tenant_id, {}).values())
        out: list[PolicyPackRecord] = []
        for p in packs:
            cnt = len(self._policy_chunks.get(tenant_id, {}).get(p.policy_pack_id, []))
            out.append(PolicyPackRecord(**{**p.__dict__, "chunk_count": cnt}))
        return sorted(out, key=lambda x: (x.pack_code, x.version))

    def get_active_policy_pack(self, tenant_id: str, *, tx: Any = None) -> PolicyPackRecord | None:
        active = [p for p in self.list_policy_packs(tenant_id, tx=tx) if p.status == "ACTIVE"]
        return max(active, key=lambda p: p.version) if active else None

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
        store = self._policy_packs.setdefault(tenant_id, {})
        cur = store.get(policy_pack_id)
        if cur is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Policy pack not found.")
        if (dmn_model_id is not None or source_document_uris is not None) and cur.status != "DRAFT":
            raise FdiProblemError(
                status=409,
                error_code="POLICY_PACK_IMMUTABLE",
                title="Policy Pack Immutable",
                detail=f"Policy pack in status '{cur.status}' cannot be modified; create a new version instead.",
            )
        updated = PolicyPackRecord(
            **{
                **cur.__dict__,
                "dmn_model_id": dmn_model_id if dmn_model_id is not None else cur.dmn_model_id,
                "source_document_uris": list(source_document_uris) if source_document_uris is not None else cur.source_document_uris,
                "status": status if status is not None else cur.status,
                "row_version": cur.row_version + 1,
            }
        )
        store[policy_pack_id] = updated
        return self.get_policy_pack(tenant_id, policy_pack_id, tx=tx) or updated

    def activate_policy_pack(
        self,
        tenant_id: str,
        policy_pack_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> PolicyPackRecord:
        store = self._policy_packs.setdefault(tenant_id, {})
        target = store.get(policy_pack_id)
        if target is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Policy pack not found.")
        for pid, existing in list(store.items()):
            if pid != policy_pack_id and existing.pack_code == target.pack_code and existing.status == "ACTIVE":
                store[pid] = PolicyPackRecord(
                    **{**existing.__dict__, "status": "RETIRED", "row_version": existing.row_version + 1}
                )
        activated = PolicyPackRecord(
            **{
                **target.__dict__,
                "status": "ACTIVE",
                "approved_by_actor_id": approved_by_actor_id,
                "row_version": target.row_version + 1,
            }
        )
        store[policy_pack_id] = activated
        if activated.dmn_model_id:
            self.activate_dmn_model(tenant_id, activated.dmn_model_id, approved_by_actor_id=approved_by_actor_id, tx=tx)
        return self.get_policy_pack(tenant_id, policy_pack_id, tx=tx) or activated

    def replace_policy_rag_chunks(
        self,
        tenant_id: str,
        policy_pack_id: str,
        chunks: list[PolicyRagChunkRecord],
        *,
        tx: Any = None,
    ) -> int:
        by_pack = self._policy_chunks.setdefault(tenant_id, {})
        by_pack[policy_pack_id] = list(chunks)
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
        q_emb = query_embedding or deterministic_hash_embedding(query)
        q_tokens = set(re.findall(r"[a-zA-Z0-9_\u00c0-\u024f]{2,}", query.lower()))
        by_pack = self._policy_chunks.get(tenant_id, {})

        candidates: list[PolicyRagChunkRecord] = []
        if policy_pack_id:
            candidates.extend(by_pack.get(policy_pack_id, []))
        else:
            for pack_chunks in by_pack.values():
                candidates.extend(pack_chunks)

        scored: list[PolicyRagHitRecord] = []
        for c in candidates:
            if document_language and c.document_language.lower() != document_language.lower():
                continue
            vec_score = cosine_similarity(q_emb, c.embedding)
            c_tokens = set(re.findall(r"[a-zA-Z0-9_\u00c0-\u024f]{2,}", c.body.lower()))
            overlap = len(q_tokens & c_tokens) / max(1, len(q_tokens))
            fts_score = min(1.0, overlap)
            combined = round(0.55 * vec_score + 0.45 * fts_score, 6)
            if combined <= 0.0 and q_tokens:
                continue
            scored.append(
                PolicyRagHitRecord(
                    chunk_id=c.chunk_id,
                    policy_pack_id=c.policy_pack_id,
                    source_file_name=c.source_file_name,
                    document_language=c.document_language,
                    section_path=c.section_path,
                    page_no=c.page_no,
                    chunk_index=c.chunk_index,
                    score=combined,
                    vector_score=round(vec_score, 6),
                    fts_score=round(fts_score, 6),
                    snippet=c.body[:500],
                )
            )
        scored.sort(key=lambda h: (-h.score, h.page_no or 0, h.chunk_index))
        return scored[:top_k]

    # ------------------------------------------------------------------
    # Case Overlay State & Ratios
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
    ) -> Any:
        case = self._cases.get_case(tenant_id, case_id)
        if case is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Case not found.")
        if expected_row_version is not None and case.row_version != expected_row_version:
            raise FdiProblemError(
                status=412,
                error_code="PRECONDITION_FAILED",
                title="Precondition Failed",
                detail=f"Case version mismatch: expected {expected_row_version}, current {case.row_version}.",
            )
        merged_inputs = dict(getattr(case, "case_inputs", {}) or {})
        if case_inputs:
            merged_inputs.update(case_inputs)
        updated_dict = {
            **case.__dict__,
            "overlay_enabled": overlay_enabled,
            "row_version": case.row_version + 1,
        }
        if hasattr(case, "pinned_policy_pack_id"):
            updated_dict["pinned_policy_pack_id"] = pinned_policy_pack_id if overlay_enabled else None
        if hasattr(case, "case_inputs"):
            updated_dict["case_inputs"] = merged_inputs
        new_case = type(case)(**updated_dict)
        self._cases._cases[(tenant_id, case_id)] = new_case
        return new_case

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
        periods = self._cases.get_case_financials(tenant_id, case_id)
        updated: list[Any] = []
        saved = 0
        for p in periods:
            pr = period_ratios.get(p.period_label)
            if pr is None:
                updated.append(p)
                continue
            updated.append(type(p)(**{**p.__dict__, "policy_overlay_ratios": dict(pr)}))
            saved += len(pr)
        if updated:
            self._cases.save_period_financials(tenant_id, case_id, updated, tx=tx)
        return saved

    # ------------------------------------------------------------------
    # Prompt Registry & Eval Runs
    # ------------------------------------------------------------------

    def list_locked_prompts(self) -> list[PromptRegistryRecord]:
        return list(self._locked_prompts)

    def list_tenant_prompts(self, tenant_id: str, *, tx: Any = None) -> list[PromptRegistryRecord]:
        items = list(self._prompts.get(tenant_id, {}).values())
        return sorted(items, key=lambda p: (p.prompt_key, p.version))

    def get_prompt(self, tenant_id: str, prompt_id: str, *, tx: Any = None) -> PromptRegistryRecord | None:
        return self._prompts.get(tenant_id, {}).get(prompt_id)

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
        store = self._prompts.setdefault(tenant_id, {})
        vers = [p.version for p in store.values() if p.prompt_key == prompt_key]
        next_ver = (max(vers) + 1) if vers else 1
        rec = PromptRegistryRecord(
            prompt_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            prompt_key=prompt_key,
            tier=tier,
            version=next_ver,
            template_text=template_text,
            sha256=sha256,
            status="DRAFT",
            row_version=1,
            created_by_actor_id=created_by_actor_id,
        )
        store[rec.prompt_id] = rec
        return rec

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
        cur = self.get_prompt(tenant_id, prompt_id, tx=tx)
        if cur is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Prompt not found.")
        ev = PromptEvalRecord(
            eval_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            prompt_id=prompt_id,
            golden_precision=golden_precision,
            golden_recall=golden_recall,
            redteam_passed=redteam_passed,
            report=dict(report),
            created_at=_now_iso(),
        )
        self._prompt_evals.setdefault(prompt_id, []).append(ev)
        self._prompts[tenant_id][prompt_id] = PromptRegistryRecord(
            **{
                **cur.__dict__,
                "latest_eval": {
                    "eval_id": ev.eval_id,
                    "golden_precision": ev.golden_precision,
                    "golden_recall": ev.golden_recall,
                    "redteam_passed": ev.redteam_passed,
                    "report": ev.report,
                    "created_at": ev.created_at,
                },
            }
        )
        return ev

    def set_prompt_status(
        self,
        tenant_id: str,
        prompt_id: str,
        *,
        status: str,
        tx: Any = None,
    ) -> PromptRegistryRecord:
        store = self._prompts.setdefault(tenant_id, {})
        cur = store.get(prompt_id)
        if cur is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Prompt not found.")
        updated = PromptRegistryRecord(**{**cur.__dict__, "status": status, "row_version": cur.row_version + 1})
        store[prompt_id] = updated
        return updated

    def activate_prompt(
        self,
        tenant_id: str,
        prompt_id: str,
        *,
        approved_by_actor_id: str,
        tx: Any = None,
    ) -> PromptRegistryRecord:
        store = self._prompts.setdefault(tenant_id, {})
        target = store.get(prompt_id)
        if target is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="Prompt not found.")
        for pid, existing in list(store.items()):
            if pid != prompt_id and existing.prompt_key == target.prompt_key and existing.status == "ACTIVE":
                store[pid] = PromptRegistryRecord(
                    **{**existing.__dict__, "status": "RETIRED", "row_version": existing.row_version + 1}
                )
        activated = PromptRegistryRecord(
            **{
                **target.__dict__,
                "status": "ACTIVE",
                "approved_by_actor_id": approved_by_actor_id,
                "row_version": target.row_version + 1,
            }
        )
        store[prompt_id] = activated
        return activated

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
        drafts = getattr(self._cases, "_canonical_field_drafts", {}).get(tenant_id, [])
        match = next((d for d in drafts if d.get("draft_id") == draft_id), None)
        if match is None:
            raise FdiProblemError(
                status=404,
                error_code="RESOURCE_NOT_FOUND",
                title="Not Found",
                detail="Canonical field synonym draft not found.",
            )
        match["status"] = "ACTIVE"
        match["approved_by_actor_id"] = approved_by_actor_id
        self._active_synonyms[(tenant_id, str(match["field_id"]))] = dict(match)
        return dict(match)

    # ------------------------------------------------------------------
    # KPI Events & Retention Checks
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
        ev = KpiEventRecord(
            event_id=str(uuid.uuid4()),
            tenant_id=tenant_id,
            case_id=case_id,
            metric_name=metric_name,
            metric_value=str(metric_value),
            dimensions=dict(dimensions or {}),
            recorded_at=_now_iso(),
        )
        self._kpi_events.setdefault(tenant_id, []).append(ev)
        return ev

    def list_kpi_events(
        self, tenant_id: str, *, window_days: int = 30, limit: int = 200
    ) -> list[KpiEventRecord]:
        cutoff = datetime.now(UTC) - timedelta(days=window_days)
        rows = self._kpi_events.get(tenant_id, [])
        filtered = [
            r for r in rows
            if datetime.fromisoformat(r.recorded_at) >= cutoff
        ]
        return filtered[-limit:]

    def count_active_retention_snapshots(self, tenant_id: str) -> int:
        today = datetime.now(UTC).date().isoformat()
        snaps = [s for (tid, _sid), s in self._analyst._snapshots.items() if tid == tenant_id]
        return sum(1 for s in snaps if str(s.retention_until) > today)

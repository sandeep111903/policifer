"""Apache KIE DMN 1.5 HTTP Adapter, XXE-safe XML guard, and Golden Vector dry-run runner."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import defusedxml.ElementTree as SafeET
import httpx
from defusedxml import DefusedXmlException

from src.fdi_core.config import settings
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.dmn_port import (
    DecisionAndFormulaPort,
    DmnEvaluationResult,
    DmnModelRecord,
    DmnValidationResult,
)

MAX_DMN_XML_BYTES = 2 * 1024 * 1024  # 2 MiB hard cap (Security Blocker #6)
OMG_DMN_NAMESPACES = {
    "https://www.omg.org/spec/DMN/20230324/MODEL/",
    "https://www.omg.org/spec/DMN/20191111/MODEL/",
    "http://www.omg.org/spec/DMN/20180521/MODEL/",
}

DEFAULT_BASELINE_DMN_PATH = (
    Path(__file__).resolve().parents[3]
    / "infra"
    / "dmn-service"
    / "src"
    / "main"
    / "resources"
    / "neutral-health-ifrs.dmn"
)
DEFAULT_GOLDEN_VECTORS_PATH = (
    Path(__file__).resolve().parents[3]
    / "tests"
    / "fdi_core"
    / "golden_vectors"
    / "neutral_health_vectors.json"
)


def validate_dmn_xml_safe(dmn_xml: str) -> tuple[str, str | None, str | None, int, int]:
    """Enforce <= 2 MiB cap, defusedxml XXE/DTD protection, and OMG DMN root structure.

    Returns `(xml_sha256, model_name, model_namespace, decision_count, input_count)`.
    """
    if not isinstance(dmn_xml, str) or not dmn_xml.strip():
        raise FdiProblemError(
            status=422,
            error_code="INVALID_DMN_XML",
            title="Invalid DMN XML",
            detail="DMN XML content must be a non-empty UTF-8 string.",
        )

    raw = dmn_xml.encode("utf-8")
    if len(raw) > MAX_DMN_XML_BYTES:
        raise FdiProblemError(
            status=413,
            error_code="DMN_XML_TOO_LARGE",
            title="Payload Too Large",
            detail="DMN XML exceeds the maximum allowed size of 2 MiB.",
        )

    try:
        root = SafeET.fromstring(raw)
    except DefusedXmlException as exc:
        raise FdiProblemError(
            status=422,
            error_code="UNSAFE_XML_REJECTED",
            title="Unsafe XML Rejected",
            detail="DMN XML contains prohibited DTD or external entity declarations.",
        ) from exc
    except Exception as exc:
        raise FdiProblemError(
            status=422,
            error_code="MALFORMED_DMN_XML",
            title="Malformed DMN XML",
            detail="DMN XML could not be parsed as well-formed XML.",
        ) from exc

    tag = root.tag
    if not tag.startswith("{") or not tag.endswith("}definitions"):
        raise FdiProblemError(
            status=422,
            error_code="INVALID_DMN_ROOT",
            title="Invalid DMN Document",
            detail="Root XML element must be an OMG DMN <definitions> element.",
        )
    ns_uri = tag[1 : tag.index("}")]
    if ns_uri not in OMG_DMN_NAMESPACES:
        raise FdiProblemError(
            status=422,
            error_code="UNSUPPORTED_DMN_NAMESPACE",
            title="Unsupported DMN Namespace",
            detail="DMN XML must declare a supported OMG DMN 1.3–1.5 namespace.",
        )

    decisions = root.findall(f"{{{ns_uri}}}decision")
    inputs = root.findall(f"{{{ns_uri}}}inputData")
    xml_sha256 = hashlib.sha256(raw).hexdigest()
    return (
        xml_sha256,
        root.attrib.get("name"),
        root.attrib.get("namespace"),
        len(decisions),
        len(inputs),
    )


def _dec_equal(a: Any, b: Any) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return str(a) == str(b)


class ApacheKieDmnAdapter:
    """Internal HTTP adapter for the ARM64 Apache KIE DMN 1.5 REST service."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout_s: float | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = (base_url or settings.dmn_service_url).rstrip("/")
        self.timeout_s = timeout_s if timeout_s is not None else settings.dmn_timeout_s
        self._client = client

    def _post(self, path: str, payload: dict[str, Any], correlation_id: str | None) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if correlation_id:
            headers["X-Correlation-ID"] = correlation_id
        try:
            if self._client is not None:
                resp = self._client.post(f"{self.base_url}{path}", json=payload, headers=headers)
            else:
                with httpx.Client(timeout=self.timeout_s) as client:
                    resp = client.post(f"{self.base_url}{path}", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise FdiProblemError(
                status=503,
                error_code="DMN_ENGINE_UNAVAILABLE",
                title="Decision Engine Unavailable",
                detail="Internal decision engine could not be reached.",
            ) from exc

        if resp.status_code == 413:
            raise FdiProblemError(
                status=413,
                error_code="DMN_XML_TOO_LARGE",
                title="Payload Too Large",
                detail="DMN XML exceeds the maximum allowed size of 2 MiB.",
            )
        data = resp.json()
        if resp.status_code >= 500:
            raise FdiProblemError(
                status=502,
                error_code="DMN_ENGINE_ERROR",
                title="Decision Engine Error",
                detail="Internal decision engine returned an error.",
            )
        return data

    def validate_dmn(
        self,
        dmn_xml: str,
        *,
        correlation_id: str | None = None,
    ) -> DmnValidationResult:
        # Defense-in-depth: pre-validate XXE and 2 MiB cap in Python before network call
        xml_sha, _, _, _, _ = validate_dmn_xml_safe(dmn_xml)
        data = self._post("/dmn/validate", {"dmn_xml": dmn_xml}, correlation_id)
        return DmnValidationResult(
            valid=bool(data.get("valid", False)),
            xml_sha256=str(data.get("xml_sha256") or xml_sha),
            model_name=data.get("model_name"),
            model_namespace=data.get("model_namespace"),
            decision_count=int(data.get("decision_count") or 0),
            input_count=int(data.get("input_count") or 0),
            errors=tuple(data.get("errors") or ()),
            warnings=tuple(data.get("warnings") or ()),
        )

    def evaluate_dmn(
        self,
        *,
        inputs: dict[str, Any],
        model_key: str | None = None,
        dmn_xml: str | None = None,
        correlation_id: str | None = None,
    ) -> DmnEvaluationResult:
        if dmn_xml is not None:
            validate_dmn_xml_safe(dmn_xml)
        payload: dict[str, Any] = {
            "inputs": inputs,
            "decision_name": "neutralHealthResult",
        }
        if dmn_xml is not None:
            payload["dmn_xml"] = dmn_xml
        else:
            payload["model_key"] = model_key or "neutral-health-ifrs"

        data = self._post("/dmn/evaluate", payload, correlation_id)
        if data.get("status") != "OK":
            raise FdiProblemError(
                status=422,
                error_code="DMN_EVALUATION_FAILED",
                title="DMN Evaluation Failed",
                detail="Decision model evaluation failed validation or runtime checks.",
            )
        return DmnEvaluationResult(
            status=str(data["status"]),
            model_name=str(data.get("model_name") or ""),
            model_namespace=str(data.get("model_namespace") or ""),
            xml_sha256=str(data.get("xml_sha256") or ""),
            derived=dict(data.get("derived") or {}),
            ratios=dict(data.get("ratios") or {}),
            input_trace=dict(data.get("input_trace") or {}),
            elapsed_ms=float(data.get("elapsed_ms") or 0.0),
            messages=tuple(data.get("messages") or ()),
            regulatory_metadata=dict(data.get("regulatory_metadata") or {}),
            governance=dict(data.get("governance") or {}),
        )

    def evaluate_policy_overlay(
        self,
        *,
        inputs: dict[str, Any],
        dmn_xml: str | None = None,
        model_key: str = "policy-overlay-template",
        correlation_id: str | None = None,
    ) -> DmnEvaluationResult:
        if dmn_xml is not None:
            validate_dmn_xml_safe(dmn_xml)
        payload: dict[str, Any] = {
            "inputs": inputs,
            "decision_name": "policyOverlayResult",
        }
        if dmn_xml is not None:
            payload["dmn_xml"] = dmn_xml
        else:
            payload["model_key"] = model_key

        data = self._post("/dmn/evaluate", payload, correlation_id)
        if data.get("status") != "OK":
            raise FdiProblemError(
                status=422,
                error_code="DMN_EVALUATION_FAILED",
                title="Policy Overlay DMN Evaluation Failed",
                detail="Policy overlay decision model evaluation failed validation or runtime checks.",
            )
        return DmnEvaluationResult(
            status=str(data["status"]),
            model_name=str(data.get("model_name") or model_key),
            model_namespace=str(data.get("model_namespace") or ""),
            xml_sha256=str(data.get("xml_sha256") or ""),
            derived=dict(data.get("derived") or {}),
            ratios=dict(data.get("ratios") or {}),
            input_trace=dict(data.get("input_trace") or {}),
            elapsed_ms=float(data.get("elapsed_ms") or 0.0),
            messages=tuple(data.get("messages") or ()),
            regulatory_metadata=dict(data.get("regulatory_metadata") or {}),
            governance=dict(data.get("governance") or {}),
        )


class LocalReferenceDmnAdapter:
    """Offline pure-Decimal reference adapter for unit tests (zero external network dependency).

    Uses `defusedxml` XXE guard and exact Decimal math matching `neutral-health-ifrs.dmn`.
    Also detects basic XML/FEEL issues and supports testing Impact Diff via custom decision text.
    """

    def __init__(self, baseline_xml_path: Path | None = None, *, strict_bundled_only: bool = False) -> None:
        self._baseline_path = baseline_xml_path or DEFAULT_BASELINE_DMN_PATH
        self._baseline_xml = self._baseline_path.read_text(encoding="utf-8")
        self._strict_bundled_only = strict_bundled_only

    @staticmethod
    def bundled_baseline_sha256s() -> frozenset[str]:
        from src.fdi_core.validation.baseline_packs import (
            BASELINE_PACK_SPECS,
            POLICY_OVERLAY_TEMPLATE_PATH,
        )

        hashes: set[str] = set()
        for spec in BASELINE_PACK_SPECS:
            hashes.add(hashlib.sha256(spec.load_xml().encode("utf-8")).hexdigest())
        if POLICY_OVERLAY_TEMPLATE_PATH.exists():
            hashes.add(hashlib.sha256(POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8").encode("utf-8")).hexdigest())
        return frozenset(hashes)

    def validate_dmn(
        self,
        dmn_xml: str,
        *,
        correlation_id: str | None = None,
    ) -> DmnValidationResult:
        xml_sha, name, ns, dec_count, inp_count = validate_dmn_xml_safe(dmn_xml)
        errors: list[str] = []
        warnings: list[str] = []
        if dec_count == 0:
            errors.append("ERROR: DMN model must contain at least one <decision>.")
        if "INVALID_FEEL_SYNTAX" in dmn_xml:
            errors.append("ERROR: FEEL compilation error detected in literalExpression.")
        return DmnValidationResult(
            valid=len(errors) == 0,
            xml_sha256=xml_sha,
            model_name=name,
            model_namespace=ns,
            decision_count=dec_count,
            input_count=inp_count,
            errors=tuple(errors),
            warnings=tuple(warnings),
        )

    def evaluate_dmn(
        self,
        *,
        inputs: dict[str, Any],
        model_key: str | None = None,
        dmn_xml: str | None = None,
        correlation_id: str | None = None,
    ) -> DmnEvaluationResult:
        from src.fdi_core.validation.baseline_packs import (
            BASELINE_PACKS_BY_KEY,
            compute_regional_baseline_reference,
        )

        t0 = time.perf_counter()
        if dmn_xml is not None:
            xml = dmn_xml
        elif model_key and model_key in BASELINE_PACKS_BY_KEY:
            xml = BASELINE_PACKS_BY_KEY[model_key].load_xml()
        else:
            xml = self._baseline_xml
        xml_sha, name, ns, _, _ = validate_dmn_xml_safe(xml)
        if self._strict_bundled_only and dmn_xml is not None and xml_sha not in self.bundled_baseline_sha256s():
            raise FdiProblemError(
                status=422,
                error_code="KIE_ENGINE_REQUIRED_FOR_EDITED_DMN",
                title="Apache KIE Engine Required",
                detail="Edited custom DMN XML must be evaluated by the Apache KIE DMN 1.5 service, not the offline reference oracle.",
            )
        effective_key = name or (model_key or "neutral-health-ifrs")
        res = compute_regional_baseline_reference(effective_key, inputs)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return DmnEvaluationResult(
            status="OK",
            model_name=effective_key,
            model_namespace=ns or "",
            xml_sha256=xml_sha,
            derived=res["derived"],
            ratios=res["ratios"],
            input_trace=dict(inputs),
            elapsed_ms=elapsed_ms,
            regulatory_metadata=dict(res.get("regulatory_metadata") or {}),
        )

    def evaluate_policy_overlay(
        self,
        *,
        inputs: dict[str, Any],
        dmn_xml: str | None = None,
        model_key: str = "policy-overlay-template",
        correlation_id: str | None = None,
    ) -> DmnEvaluationResult:
        from src.fdi_core.validation.baseline_packs import (
            POLICY_OVERLAY_TEMPLATE_PATH,
            compute_policy_overlay_reference,
        )

        t0 = time.perf_counter()
        xml = dmn_xml if dmn_xml is not None else POLICY_OVERLAY_TEMPLATE_PATH.read_text(encoding="utf-8")
        xml_sha, name, ns, _, _ = validate_dmn_xml_safe(xml)
        res = compute_policy_overlay_reference(inputs, dmn_xml=xml)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return DmnEvaluationResult(
            status="OK",
            model_name=name or model_key,
            model_namespace=ns or "",
            xml_sha256=xml_sha,
            derived={},
            ratios=res["ratios"],
            input_trace=dict(inputs),
            elapsed_ms=elapsed_ms,
            governance=dict(res.get("governance") or {}),
        )


class InMemoryDmnModelRepository:
    """In-memory DMN repository exposing immutable platform IFRS baseline + tenant drafts."""

    PLATFORM_BASELINE_ID = "00000000-0000-0000-0000-000000000001"

    def __init__(self, baseline_xml_path: Path | None = None) -> None:
        path = baseline_xml_path or DEFAULT_BASELINE_DMN_PATH
        xml = path.read_text(encoding="utf-8")
        sha = hashlib.sha256(xml.encode("utf-8")).hexdigest()
        self._platform_baseline = DmnModelRecord(
            model_id=self.PLATFORM_BASELINE_ID,
            tenant_id=None,
            model_key="neutral-health-ifrs",
            layer="NEUTRAL_HEALTH",
            version=1,
            dmn_xml=xml,
            xml_sha256=sha,
            status="PLATFORM_BASELINE",
            is_platform_baseline=True,
            created_by_actor_id="platform:system",
        )
        self._tenant_models: dict[str, dict[str, DmnModelRecord]] = {}

    def list_models(self, tenant_id: str) -> list[DmnModelRecord]:
        tenant_list = list(self._tenant_models.get(tenant_id, {}).values())
        return [self._platform_baseline, *tenant_list]

    def get_model(self, tenant_id: str, model_id: str) -> DmnModelRecord | None:
        if model_id == self.PLATFORM_BASELINE_ID:
            return self._platform_baseline
        return self._tenant_models.get(tenant_id, {}).get(model_id)

    def get_active_neutral_baseline(self, tenant_id: str) -> DmnModelRecord:
        for rec in self._tenant_models.get(tenant_id, {}).values():
            if rec.layer == "NEUTRAL_HEALTH" and rec.status == "ACTIVE":
                return rec
        return self._platform_baseline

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
        store = self._tenant_models.setdefault(tenant_id, {})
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
        )
        store[rec.model_id] = rec
        return rec

    def save_dry_run_report(
        self,
        tenant_id: str,
        model_id: str,
        report: dict[str, Any],
    ) -> DmnModelRecord:
        rec = self.get_model(tenant_id, model_id)
        if rec is None:
            raise FdiProblemError(status=404, error_code="RESOURCE_NOT_FOUND", title="Not Found", detail="DMN model not found.")
        if rec.is_platform_baseline:
            return rec
        updated = DmnModelRecord(
            **{**rec.__dict__, "golden_vector_report": report, "row_version": rec.row_version + 1}
        )
        self._tenant_models[tenant_id][model_id] = updated
        return updated


def load_golden_vectors(path: Path | None = None) -> list[dict[str, Any]]:
    p = path or DEFAULT_GOLDEN_VECTORS_PATH
    data = json.loads(p.read_text(encoding="utf-8"))
    return list(data["vectors"])


def run_golden_dry_run(
    *,
    engine: DecisionAndFormulaPort,
    candidate_xml: str,
    baseline_xml: str,
    vectors: list[dict[str, Any]] | None = None,
    correlation_id: str | None = None,
) -> dict[str, Any]:
    """Validate candidate DMN XML, run all Golden Test Vectors, and compute before/after Impact Diff."""
    validation = engine.validate_dmn(candidate_xml, correlation_id=correlation_id)
    if not validation.valid:
        return {
            "validation": {
                "valid": False,
                "xml_sha256": validation.xml_sha256,
                "model_name": validation.model_name,
                "model_namespace": validation.model_namespace,
                "decision_count": validation.decision_count,
                "input_count": validation.input_count,
                "errors": list(validation.errors),
                "warnings": list(validation.warnings),
            },
            "golden_summary": {
                "total_vectors": 0,
                "passed_vectors": 0,
                "failed_vectors": 0,
                "parity_pct": "0.00",
                "max_elapsed_ms": 0.0,
                "failures": [],
            },
            "impact_diff": [],
        }

    suite = vectors if vectors is not None else load_golden_vectors()
    passed = 0
    failures: list[dict[str, Any]] = []
    impact_diff: list[dict[str, Any]] = []
    max_elapsed_ms = 0.0

    for vec in suite:
        vid = vec["vector_id"]
        inp = vec["inputs"]
        exp = vec["expected"]

        cand_res = engine.evaluate_dmn(dmn_xml=candidate_xml, inputs=inp, correlation_id=correlation_id)
        base_res = engine.evaluate_dmn(dmn_xml=baseline_xml, inputs=inp, correlation_id=correlation_id)
        max_elapsed_ms = max(max_elapsed_ms, cand_res.elapsed_ms)

        vec_mismatches: list[dict[str, Any]] = []
        # 1. Compare derived fields against Golden Expected
        for d_key, exp_val in exp["derived"].items():
            got_val = cand_res.derived.get(d_key)
            if not _dec_equal(got_val, exp_val):
                vec_mismatches.append({"metric": f"derived.{d_key}", "expected": exp_val, "actual": got_val})

        # 2. Compare all 21 ratios against Golden Expected
        for r_key, exp_obj in exp["ratios"].items():
            got_obj = cand_res.ratios.get(r_key) or {}
            if not _dec_equal(got_obj.get("value"), exp_obj.get("value")) or got_obj.get("status") != exp_obj.get("status"):
                vec_mismatches.append({
                    "metric": f"ratios.{r_key}",
                    "expected": exp_obj,
                    "actual": got_obj,
                })
            if r_key == "WORKING_CAPITAL_DAYS":
                for sub_k in ("DSO", "DIO", "DPO"):
                    exp_sub = exp_obj.get(sub_k) or {}
                    got_sub = got_obj.get(sub_k) or {}
                    if not _dec_equal(got_sub.get("value"), exp_sub.get("value")) or got_sub.get("status") != exp_sub.get("status"):
                        vec_mismatches.append({
                            "metric": f"ratios.WORKING_CAPITAL_DAYS.{sub_k}",
                            "expected": exp_sub,
                            "actual": got_sub,
                        })

        if not vec_mismatches:
            passed += 1
        else:
            failures.append({"vector_id": vid, "mismatches": vec_mismatches})

        # 3. Compute before/after Impact Diff (active baseline vs candidate draft)
        diffs_for_vec: list[dict[str, Any]] = []
        for d_key in exp["derived"]:
            b_v = base_res.derived.get(d_key)
            c_v = cand_res.derived.get(d_key)
            if not _dec_equal(b_v, c_v):
                diffs_for_vec.append({"metric": f"derived.{d_key}", "before": b_v, "after": c_v})
        for r_key in exp["ratios"]:
            b_o = base_res.ratios.get(r_key) or {}
            c_o = cand_res.ratios.get(r_key) or {}
            if not _dec_equal(b_o.get("value"), c_o.get("value")) or b_o.get("status") != c_o.get("status"):
                diffs_for_vec.append({
                    "metric": f"ratios.{r_key}",
                    "before": {"value": b_o.get("value"), "status": b_o.get("status")},
                    "after": {"value": c_o.get("value"), "status": c_o.get("status")},
                })
        if diffs_for_vec:
            impact_diff.append({"vector_id": vid, "changes": diffs_for_vec})

    total = len(suite)
    parity_pct = f"{(Decimal(passed) * Decimal(100) / Decimal(total)):.2f}" if total else "0.00"
    return {
        "validation": {
            "valid": True,
            "xml_sha256": validation.xml_sha256,
            "model_name": validation.model_name,
            "model_namespace": validation.model_namespace,
            "decision_count": validation.decision_count,
            "input_count": validation.input_count,
            "errors": [],
            "warnings": list(validation.warnings),
        },
        "golden_summary": {
            "total_vectors": total,
            "passed_vectors": passed,
            "failed_vectors": total - passed,
            "parity_pct": parity_pct,
            "max_elapsed_ms": round(max_elapsed_ms, 3),
            "failures": failures,
        },
        "impact_diff": impact_diff,
    }

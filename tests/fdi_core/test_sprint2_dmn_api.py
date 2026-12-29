"""Sprint 2 unit tests for Group 7 Neutral DMN APIs, XXE/size-cap guards,
Golden Vector dry-run parity + Impact Diff, and ApacheKieDmnAdapter HTTP client."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from src.fdi_core.adapters.kie_dmn_adapter import (
    DEFAULT_BASELINE_DMN_PATH,
    ApacheKieDmnAdapter,
    InMemoryDmnModelRepository,
    LocalReferenceDmnAdapter,
    validate_dmn_xml_safe,
)
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.main import AppContainer, create_app
from src.fdi_core.ports.dmn_port import DmnEvaluationResult
from src.fdi_core.ports.interfaces import ActorPrincipal
from src.fdi_core.ports.memory_adapters import (
    InMemoryIdempotencyStore,
    InMemoryIdentityProviderAdapter,
    InMemorySecretStore,
    InMemoryStorageAdapter,
    InMemoryTenantRepository,
    InMemoryWorkflowAdapter,
)

BASELINE_XML = DEFAULT_BASELINE_DMN_PATH.read_text(encoding="utf-8")


class _ImpactDiffTestDmnAdapter(LocalReferenceDmnAdapter):
    """Test-only DMN double simulating a +100 bps EBITDA_MARGIN formula tweak on marked draft XML."""

    def evaluate_dmn(
        self,
        *,
        inputs: dict[str, Any],
        model_key: str | None = None,
        dmn_xml: str | None = None,
        correlation_id: str | None = None,
    ) -> DmnEvaluationResult:
        res = super().evaluate_dmn(inputs=inputs, model_key=model_key, dmn_xml=dmn_xml, correlation_id=correlation_id)
        if dmn_xml and "<!-- TEST_OVERRIDE_EBITDA_MARGIN_PLUS_0_01 -->" in dmn_xml:
            ratios = dict(res.ratios)
            em = dict(ratios.get("EBITDA_MARGIN") or {})
            if em.get("value") is not None:
                em["value"] = str((Decimal(em["value"]) + Decimal("0.0100")).quantize(Decimal("0.0001")))
                ratios["EBITDA_MARGIN"] = em
            return DmnEvaluationResult(**{**res.__dict__, "ratios": ratios})
        return res


def _setup_tenant_and_client():
    platform_op = ActorPrincipal(
        sub="op-1", tenant_slug=None, roles=frozenset({"PLATFORM_OPERATOR"}), acr="mfa", auth_age_seconds=10
    )
    current_actor = [platform_op]
    container = AppContainer(
        tenants=InMemoryTenantRepository(),
        secrets=InMemorySecretStore(),
        storage=InMemoryStorageAdapter(),
        idp=InMemoryIdentityProviderAdapter(),
        workflow=InMemoryWorkflowAdapter(),
        idempotency=InMemoryIdempotencyStore(),
        actor_resolver=lambda _req: current_actor[0],
        dmn_engine=_ImpactDiffTestDmnAdapter(),
        dmn_models=InMemoryDmnModelRepository(),
    )
    app = create_app(container)
    client = TestClient(app)

    r = client.post(
        "/fdi-platform/v1/tenants",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={
            "tenant_slug": "acme-nl",
            "legal_name": "Acme Bank NL",
            "country_code": "NL",
            "first_admin_email": "admin@acme.nl",
        },
    )
    assert r.status_code == 201
    current_actor[0] = ActorPrincipal(
        sub="adm-1", tenant_slug="acme-nl", roles=frozenset({"ADMIN"}), acr="mfa", auth_age_seconds=15
    )
    return client, current_actor, container


def test_dmn_xml_security_guards_xxe_and_2mb_cap():
    xxe_xml = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>'
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" name="evil">&xxe;</definitions>'
    )
    with pytest.raises(FdiProblemError) as exc_xxe:
        validate_dmn_xml_safe(xxe_xml)
    assert exc_xxe.value.status == 422
    assert exc_xxe.value.error_code == "UNSAFE_XML_REJECTED"

    oversized = BASELINE_XML + (" " * (2 * 1024 * 1024))
    with pytest.raises(FdiProblemError) as exc_big:
        validate_dmn_xml_safe(oversized)
    assert exc_big.value.status == 413
    assert exc_big.value.error_code == "DMN_XML_TOO_LARGE"


def test_group7_dmn_list_draft_dry_run_and_impact_diff():
    client, current_actor, _ = _setup_tenant_and_client()
    h = {"Host": "acme-nl.api.localhost"}

    # 1. List models always includes immutable platform IFRS baseline
    r_list = client.get("/fdi-core/v1/admin/dmn-models", headers=h)
    assert r_list.status_code == 200
    models = r_list.json()["models"]
    assert len(models) == 1
    assert models[0]["model_key"] == "neutral-health-ifrs"
    assert models[0]["is_platform_baseline"] is True
    assert models[0]["status"] == "PLATFORM_BASELINE"

    # 2. Dry-run directly against platform baseline -> 22/22 Golden Vectors PASS, 0 impact diffs
    baseline_id = models[0]["model_id"]
    r_base_dry = client.post(f"/fdi-core/v1/admin/dmn-models/{baseline_id}/dry-run", headers=h)
    assert r_base_dry.status_code == 200
    dry_body = r_base_dry.json()
    assert dry_body["validation"]["valid"] is True
    assert dry_body["golden_summary"]["total_vectors"] == 22
    assert dry_body["golden_summary"]["passed_vectors"] == 22
    assert dry_body["golden_summary"]["failed_vectors"] == 0
    assert dry_body["golden_summary"]["parity_pct"] == "100.00"
    assert dry_body["impact_diff"] == []

    # 3. Create tenant draft with modified EBITDA_MARGIN marker + verify Idempotency replay
    modified_xml = BASELINE_XML.replace(
        "</definitions>",
        "<!-- TEST_OVERRIDE_EBITDA_MARGIN_PLUS_0_01 -->\n</definitions>",
    )
    idem_key = str(uuid.uuid4())
    r_draft = client.post(
        "/fdi-core/v1/admin/dmn-models/draft",
        headers={**h, "Idempotency-Key": idem_key},
        json={"model_key": "neutral-health-ifrs", "layer": "NEUTRAL_HEALTH", "dmn_xml": modified_xml},
    )
    assert r_draft.status_code == 201
    draft_id = r_draft.json()["model_id"]
    assert r_draft.json()["version"] == 2
    assert r_draft.json()["status"] == "DRAFT"

    # Replay returns same draft_id
    r_replay = client.post(
        "/fdi-core/v1/admin/dmn-models/draft",
        headers={**h, "Idempotency-Key": idem_key},
        json={"model_key": "neutral-health-ifrs", "layer": "NEUTRAL_HEALTH", "dmn_xml": modified_xml},
    )
    assert r_replay.status_code == 201
    assert r_replay.json()["model_id"] == draft_id

    # 4. Dry-run modified draft surfaces exact before/after Impact Diff on EBITDA_MARGIN!
    r_mod_dry = client.post(f"/fdi-core/v1/admin/dmn-models/{draft_id}/dry-run", headers=h)
    assert r_mod_dry.status_code == 200
    mod_body = r_mod_dry.json()
    assert mod_body["golden_summary"]["failed_vectors"] > 0
    assert len(mod_body["impact_diff"]) > 0
    first_change = mod_body["impact_diff"][0]["changes"][0]
    assert first_change["metric"] == "ratios.EBITDA_MARGIN"
    assert first_change["before"]["value"] != first_change["after"]["value"]

    # 5. XXE payload rejected cleanly with 422 UNSAFE_XML_REJECTED
    r_xxe = client.post(
        "/fdi-core/v1/admin/dmn-models/draft",
        headers={**h, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "model_key": "neutral-health-ifrs",
            "dmn_xml": '<!DOCTYPE a [<!ENTITY b SYSTEM "file:///etc/passwd">]><definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/"/>',
        },
    )
    assert r_xxe.status_code == 422
    assert r_xxe.json()["error_code"] == "UNSAFE_XML_REJECTED"

    # 6. Non-ADMIN role (FINANCIAL_SPECIALIST) receives uniform 404 (zero BOLA leakage)
    current_actor[0] = ActorPrincipal(
        sub="fs-1", tenant_slug="acme-nl", roles=frozenset({"FINANCIAL_SPECIALIST"}), acr="mfa", auth_age_seconds=10
    )
    r_denied = client.get("/fdi-core/v1/admin/dmn-models", headers=h)
    assert r_denied.status_code == 404


def test_apache_kie_http_adapter_propagates_correlation_id():
    captured_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        if request.url.path == "/dmn/validate":
            return httpx.Response(
                200,
                json={
                    "valid": True,
                    "xml_sha256": "abc123",
                    "model_name": "neutral-health-ifrs",
                    "model_namespace": "https://fdi-core.platform/dmn/neutral-health-ifrs/v1",
                    "decision_count": 34,
                    "input_count": 48,
                    "errors": [],
                    "warnings": [],
                },
            )
        if request.url.path == "/dmn/evaluate":
            return httpx.Response(
                200,
                json={
                    "status": "OK",
                    "model_name": "neutral-health-ifrs",
                    "model_namespace": "https://fdi-core.platform/dmn/neutral-health-ifrs/v1",
                    "xml_sha256": "abc123",
                    "derived": {"grossDebt": "2700000"},
                    "ratios": {"DSCR": {"value": "3.0952", "status": "OK"}},
                    "input_trace": {"revenue": "10000000"},
                    "elapsed_ms": 1.42,
                    "messages": [],
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = ApacheKieDmnAdapter(base_url="http://dmn-service:8090", client=client)

    val = adapter.validate_dmn(BASELINE_XML, correlation_id="corr-sprint2-xyz")
    assert val.valid is True
    assert val.decision_count == 34
    assert captured_headers.get("x-correlation-id") == "corr-sprint2-xyz"

    ev = adapter.evaluate_dmn(model_key="neutral-health-ifrs", inputs={"revenue": "10000000"}, correlation_id="corr-eval-999")
    assert ev.status == "OK"
    assert ev.ratios["DSCR"]["value"] == "3.0952"
    assert ev.elapsed_ms == 1.42
    assert captured_headers.get("x-correlation-id") == "corr-eval-999"

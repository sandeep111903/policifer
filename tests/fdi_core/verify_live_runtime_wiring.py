"""Live 7-Container End-to-End Runtime Wiring Verification on AWS ARM64 (`t4g.medium`).

Exercises the entire live stack over HTTPS through Caddy (`https://127.0.0.1:8443`):
  1. Caddy TLS -> `fdi-api:8000` (`FDI_RUNTIME_MODE=live`) health & correlation-ID check
  2. Real Keycloak (`:8080`) RS256 JWT minting + JWKS signature verification + OPA (`:8181`) authorization
  3. Platform Control Plane (`POST /fdi-platform/v1/tenants`) provisioning Postgres row, Keycloak realm, and Temporal (`:7233`) namespace
  4. Tenant 6-Tab Onboarding vaulting secrets in AWS SSM SecureString, probing AWS S3, seeding canonical fields & DMN v1,
     and passing all 4 REAL Tab 6 activation probes (FORCE RLS isolation, S3 probe, Apache KIE DMN 1.5 `GV-01`, WORM SHA-256 chain)
  5. Live OPA portfolio-wall/SoD enforcement, Direct-to-S3 Presigned POST upload, and 22-vector KIE DMN Studio dry-run persisted in Postgres
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import uuid
from typing import Any

import httpx


def _configure_keycloak_realm_for_e2e(
    kc_base: str,
    admin_token: str,
    *,
    realm: str,
    users: list[dict[str, Any]],
) -> None:
    """Create/update an OIDC test client + users + claim mappers in Keycloak so real RS256 tokens carry FDI claims."""
    headers = {"Authorization": f"Bearer {admin_token}", "Content-Type": "application/json"}
    with httpx.Client(timeout=15.0) as client:
        # Ensure realm exists
        r_get = client.get(f"{kc_base}/admin/realms/{realm}", headers=headers)
        if r_get.status_code == 404:
            r_create = client.post(
                f"{kc_base}/admin/realms",
                headers=headers,
                json={"realm": realm, "enabled": True},
            )
            assert r_create.status_code in {201, 409}, r_create.text

        # Enable unmanagedAttributePolicy in Keycloak 26 Declarative User Profile so tenant_slug & allowed_portfolios persist
        up_resp = client.get(f"{kc_base}/admin/realms/{realm}/users/profile", headers=headers)
        if up_resp.status_code == 200:
            up_cfg = up_resp.json()
            if up_cfg.get("unmanagedAttributePolicy") != "ENABLED":
                up_cfg["unmanagedAttributePolicy"] = "ENABLED"
                r_up = client.put(f"{kc_base}/admin/realms/{realm}/users/profile", headers=headers, json=up_cfg)
                assert r_up.status_code == 200, r_up.text

        # Ensure realm roles exist
        for role_name in ("PLATFORM_OPERATOR", "ADMIN", "CREDIT_RISK_OFFICER", "FINANCIAL_SPECIALIST", "AUDITOR"):
            client.post(f"{kc_base}/admin/realms/{realm}/roles", headers=headers, json={"name": role_name})

        # Create/find direct-grant client `fdi-e2e-cli` with audience + custom attribute mappers
        c_list = client.get(
            f"{kc_base}/admin/realms/{realm}/clients",
            headers=headers,
            params={"clientId": "fdi-e2e-cli"},
        ).json()
        if c_list:
            client_uuid = c_list[0]["id"]
            # Ensure auth_time mapper exists on existing client too
            existing_mappers = {
                m["name"]
                for m in client.get(
                    f"{kc_base}/admin/realms/{realm}/clients/{client_uuid}/protocol-mappers/models",
                    headers=headers,
                ).json()
            }
            if "fdi-auth-time-attr" not in existing_mappers:
                client.post(
                    f"{kc_base}/admin/realms/{realm}/clients/{client_uuid}/protocol-mappers/models",
                    headers=headers,
                    json={
                        "name": "fdi-auth-time-attr",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-usermodel-attribute-mapper",
                        "consentRequired": False,
                        "config": {
                            "userinfo.token.claim": "true",
                            "user.attribute": "e2e_auth_time",
                            "id.token.claim": "true",
                            "access.token.claim": "true",
                            "claim.name": "auth_time",
                            "jsonType.label": "long",
                        },
                    },
                )
        else:
            mappers = [
                {
                    "name": "fdi-audience",
                    "protocol": "openid-connect",
                    "protocolMapper": "oidc-audience-mapper",
                    "consentRequired": False,
                    "config": {
                        "included.custom.audience": "fdi-core",
                        "id.token.claim": "false",
                        "access.token.claim": "true",
                    },
                },
                {
                    "name": "fdi-tenant-slug",
                    "protocol": "openid-connect",
                    "protocolMapper": "oidc-usermodel-attribute-mapper",
                    "consentRequired": False,
                    "config": {
                        "userinfo.token.claim": "true",
                        "user.attribute": "tenant_slug",
                        "id.token.claim": "true",
                        "access.token.claim": "true",
                        "claim.name": "tenant_slug",
                        "jsonType.label": "String",
                    },
                },
                {
                    "name": "fdi-acr-hardcoded-mfa",
                    "protocol": "openid-connect",
                    "protocolMapper": "oidc-hardcoded-claim-mapper",
                    "consentRequired": False,
                    "config": {
                        "claim.value": "mfa",
                        "userinfo.token.claim": "true",
                        "id.token.claim": "true",
                        "access.token.claim": "true",
                        "claim.name": "acr",
                        "jsonType.label": "String",
                    },
                },
                {
                    "name": "fdi-auth-time-attr",
                    "protocol": "openid-connect",
                    "protocolMapper": "oidc-usermodel-attribute-mapper",
                    "consentRequired": False,
                    "config": {
                        "userinfo.token.claim": "true",
                        "user.attribute": "e2e_auth_time",
                        "id.token.claim": "true",
                        "access.token.claim": "true",
                        "claim.name": "auth_time",
                        "jsonType.label": "long",
                    },
                },
                {
                    "name": "fdi-allowed-portfolios",
                    "protocol": "openid-connect",
                    "protocolMapper": "oidc-usermodel-attribute-mapper",
                    "consentRequired": False,
                    "config": {
                        "userinfo.token.claim": "true",
                        "user.attribute": "allowed_portfolios",
                        "id.token.claim": "true",
                        "access.token.claim": "true",
                        "claim.name": "allowed_portfolios",
                        "jsonType.label": "String",
                        "multivalued": "true",
                    },
                },
            ]
            r_cl = client.post(
                f"{kc_base}/admin/realms/{realm}/clients",
                headers=headers,
                json={
                    "clientId": "fdi-e2e-cli",
                    "enabled": True,
                    "publicClient": True,
                    "directAccessGrantsEnabled": True,
                    "protocol": "openid-connect",
                    "attributes": {"access.token.lifespan": "600"},
                    "protocolMappers": mappers,
                },
            )
            assert r_cl.status_code == 201, r_cl.text
            c_list = client.get(
                f"{kc_base}/admin/realms/{realm}/clients",
                headers=headers,
                params={"clientId": "fdi-e2e-cli"},
            ).json()
            client_uuid = c_list[0]["id"]

        # Detach built-in 'acr' client scope so it cannot overwrite fdi-acr-hardcoded-mfa ('mfa') with '1'
        for sc in client.get(
            f"{kc_base}/admin/realms/{realm}/clients/{client_uuid}/default-client-scopes",
            headers=headers,
        ).json():
            if sc.get("name") == "acr":
                client.delete(
                    f"{kc_base}/admin/realms/{realm}/clients/{client_uuid}/default-client-scopes/{sc['id']}",
                    headers=headers,
                )

        # Create/reset users and assign realm roles
        for u in users:
            uname = u["username"]
            u_list = client.get(
                f"{kc_base}/admin/realms/{realm}/users",
                headers=headers,
                params={"username": uname, "exact": "true"},
            ).json()
            attrs: dict[str, list[str]] = {"e2e_auth_time": [str(int(time.time()))]}
            if u.get("tenant_slug"):
                attrs["tenant_slug"] = [str(u["tenant_slug"])]
            if u.get("allowed_portfolios"):
                attrs["allowed_portfolios"] = list(u["allowed_portfolios"])
            user_rep = {
                "username": uname,
                "email": f"{uname}@{realm}.fdi.internal",
                "firstName": "FDI",
                "lastName": "Verifier",
                "enabled": True,
                "emailVerified": True,
                "requiredActions": [],
                "attributes": attrs,
            }
            if u_list:
                uid = u_list[0]["id"]
                client.put(
                    f"{kc_base}/admin/realms/{realm}/users/{uid}",
                    headers=headers,
                    json=user_rep,
                )
            else:
                r_u = client.post(
                    f"{kc_base}/admin/realms/{realm}/users",
                    headers=headers,
                    json=user_rep,
                )
                assert r_u.status_code == 201, r_u.text
                uid = client.get(
                    f"{kc_base}/admin/realms/{realm}/users",
                    headers=headers,
                    params={"username": uname, "exact": "true"},
                ).json()[0]["id"]

            r_pw = client.put(
                f"{kc_base}/admin/realms/{realm}/users/{uid}/reset-password",
                headers=headers,
                json={"type": "password", "value": u["password"], "temporary": False},
            )
            assert r_pw.status_code == 204, r_pw.text

            role_objs = [
                client.get(f"{kc_base}/admin/realms/{realm}/roles/{rn}", headers=headers).json()
                for rn in u["roles"]
            ]
            r_rm = client.post(
                f"{kc_base}/admin/realms/{realm}/users/{uid}/role-mappings/realm",
                headers=headers,
                json=role_objs,
            )
            assert r_rm.status_code == 204, r_rm.text


def _fetch_real_keycloak_jwt(kc_base: str, *, realm: str, username: str, password: str) -> str:
    """Mint a real RS256 JWT from Keycloak with `Host: keycloak:8080` so `iss` matches internal Docker URL."""
    with httpx.Client(timeout=10.0) as client:
        resp = client.post(
            f"{kc_base}/realms/{realm}/protocol/openid-connect/token",
            headers={"Host": "keycloak:8080"},
            data={
                "grant_type": "password",
                "client_id": "fdi-e2e-cli",
                "username": username,
                "password": password,
            },
        )
        assert resp.status_code == 200, f"Token mint failed ({resp.status_code}): {resp.text}"
        tok = str(resp.json()["access_token"])
        import jwt as pyjwt

        unverified = pyjwt.decode(tok, options={"verify_signature": False})
        assert unverified.get("acr") == "mfa", f"Unexpected acr in Keycloak token: {unverified}"
        assert int(unverified.get("auth_time") or 0) > 0, f"Missing auth_time in Keycloak token: {unverified}"
        return tok


def main() -> int:
    caddy_base = os.environ.get("FDI_VERIFY_CADDY_URL", "https://127.0.0.1:8443")
    kc_base = os.environ.get("FDI_VERIFY_KC_URL", "http://127.0.0.1:8080")
    kc_admin = os.environ.get("FDI_KC_ADMIN", "kcadmin")
    kc_admin_pass = os.environ["FDI_KC_ADMIN_PASS"]
    s3_bucket = os.environ.get("FDI_S3_DEFAULT_BUCKET", "fdi-mvp1-documents-933516006454")

    run_suffix = uuid.uuid4().hex[:6]
    slug = f"e2ebank-{run_suffix}"
    host_hdr = f"{slug}.api.localhost"
    ephemeral_pw = f"E2eVerify!{uuid.uuid4().hex[:12]}"

    report: dict[str, Any] = {"tenant_slug": slug, "probes": {}}

    with httpx.Client(timeout=30.0, verify=False) as caddy:
        # ---- Probe 1: Caddy TLS -> fdi-api Liveness + Keycloak Admin Bootstrap ----
        t0 = time.perf_counter()
        r_live = caddy.get(f"{caddy_base}/fdi-core/v1/health/live", headers={"X-Correlation-ID": "e2e-probe-1"})
        assert r_live.status_code == 200, r_live.text
        assert r_live.json() == {"status": "ok"}
        assert r_live.headers.get("x-correlation-id") == "e2e-probe-1"

        with httpx.Client(timeout=15.0) as kc_http:
            r_adm = kc_http.post(
                f"{kc_base}/realms/master/protocol/openid-connect/token",
                data={
                    "grant_type": "password",
                    "client_id": "admin-cli",
                    "username": kc_admin,
                    "password": kc_admin_pass,
                },
            )
            assert r_adm.status_code == 200, f"Keycloak master auth failed: {r_adm.text}"
            kc_master_tok = str(r_adm.json()["access_token"])

        _configure_keycloak_realm_for_e2e(
            kc_base,
            kc_master_tok,
            realm="platform",
            users=[{"username": "plat-op", "password": ephemeral_pw, "roles": ["PLATFORM_OPERATOR"]}],
        )
        plat_jwt = _fetch_real_keycloak_jwt(kc_base, realm="platform", username="plat-op", password=ephemeral_pw)
        report["probes"]["P1_CADDY_TLS_AND_KEYCLOAK_RS256"] = {
            "status": "PASS",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

        # ---- Probe 2: Platform Control Plane Provisioning (Postgres + Keycloak Realm + Temporal Namespace + OPA) ----
        t0 = time.perf_counter()
        idem_create = str(uuid.uuid4())
        create_payload = {
            "tenant_slug": slug,
            "legal_name": f"E2E Verification Bank {run_suffix.upper()} N.V.",
            "country_code": "NL",
            "default_language": "nl",
            "supported_languages": ["nl", "en"],
            "data_residency_mode": "SYNTHETIC_MVP",
            "first_admin_email": f"admin@{slug}.nl",
        }
        r_create = caddy.post(
            f"{caddy_base}/fdi-platform/v1/tenants",
            headers={"Authorization": f"Bearer {plat_jwt}", "Idempotency-Key": idem_create},
            json=create_payload,
        )
        assert r_create.status_code == 201, f"Create tenant failed ({r_create.status_code}): {r_create.text}"
        created = r_create.json()
        tenant_id = created["tenant_id"]
        assert created["keycloak_realm"] == slug
        assert created["temporal_namespace"] == f"fdi-{slug}"

        # Idempotent replay check
        r_replay = caddy.post(
            f"{caddy_base}/fdi-platform/v1/tenants",
            headers={"Authorization": f"Bearer {plat_jwt}", "Idempotency-Key": idem_create},
            json=create_payload,
        )
        assert r_replay.status_code == 201 and r_replay.json()["tenant_id"] == tenant_id
        report["probes"]["P2_PLATFORM_TENANT_PROVISIONING"] = {
            "status": "PASS",
            "tenant_id": tenant_id,
            "temporal_namespace": created["temporal_namespace"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

        # ---- Probe 3: 6-Tab Onboarding (SSM SecureString + S3 Probe + DMN GV-01 + WORM Audit Hash Chain) ----
        t0 = time.perf_counter()
        _configure_keycloak_realm_for_e2e(
            kc_base,
            kc_master_tok,
            realm=slug,
            users=[
                {"username": "bank-admin", "password": ephemeral_pw, "roles": ["ADMIN"], "tenant_slug": slug},
                {
                    "username": "specialist-nl",
                    "password": ephemeral_pw,
                    "roles": ["FINANCIAL_SPECIALIST"],
                    "tenant_slug": slug,
                    "allowed_portfolios": ["CORP-NL"],
                },
            ],
        )
        admin_jwt = _fetch_real_keycloak_jwt(kc_base, realm=slug, username="bank-admin", password=ephemeral_pw)
        spec_jwt = _fetch_real_keycloak_jwt(kc_base, realm=slug, username="specialist-nl", password=ephemeral_pw)
        adm_headers = {"Host": host_hdr, "Authorization": f"Bearer {admin_jwt}"}
        spec_headers = {"Host": host_hdr, "Authorization": f"Bearer {spec_jwt}"}

        # /me check via SECURITY DEFINER resolve_tenant(slug) + real RS256 JWKS
        r_me = caddy.get(f"{caddy_base}/fdi-core/v1/me", headers=adm_headers)
        assert r_me.status_code == 200 and r_me.json()["tenant_slug"] == slug, r_me.text

        # Tab 1: IdP config -> SSM SecureString + Postgres FORCE RLS
        r_t1 = caddy.put(
            f"{caddy_base}/fdi-core/v1/admin/onboarding/idp",
            headers=adm_headers,
            json={
                "idp_protocol": "OIDC",
                "idp_issuer_url": f"https://auth.fdi-sandbox.eu/realms/{slug}",
                "client_id": "fdi-core",
                "client_secret": f"tab1-secret-{uuid.uuid4().hex}",
            },
        )
        assert r_t1.status_code == 200, r_t1.text

        # Tab 2: Storage config -> SSM SecureString + LIVE AWS S3 list_objects_v2 probe
        r_t2 = caddy.put(
            f"{caddy_base}/fdi-core/v1/admin/onboarding/storage",
            headers=adm_headers,
            json={
                "provision_mode": "CONNECT_EXISTING",
                "provider": "AWS_S3",
                "repository_name": s3_bucket,
                "region": "eu-central-1",
                "base_prefix": f"{slug}/",
                "object_lock_mode": "GOVERNANCE",
                "credential_secret": "iam-instance-profile-managed",
            },
        )
        assert r_t2.status_code == 200 and r_t2.json()["connection_verified"] is True, r_t2.text

        # Tab 3: All 4 OSI-permissive HTTPS AI endpoints
        role_models = {
            "PARSER": "docling-v2",
            "LLM": "Mistral-Small-3.2-24B-Instruct",
            "VLM": "Qwen/Qwen2.5-VL-7B-Instruct",
            "EMBEDDING": "BAAI/bge-m3",
        }
        for role, model_id in role_models.items():
            r_t3 = caddy.put(
                f"{caddy_base}/fdi-core/v1/admin/onboarding/ai-endpoints/{role}",
                headers=adm_headers,
                json={
                    "provider_type": "MODAL_HTTPS",
                    "endpoint_url": f"https://fdi-{role.lower()}.modal.run/v1",
                    "model_id": model_id,
                    "api_key": f"modal-key-{uuid.uuid4().hex}",
                },
            )
            assert r_t3.status_code == 200, f"Tab 3 {role} failed: {r_t3.text}"

        # Tab 4: Accounting defaults + seed 53 canonical fields + v1 Neutral DMN
        r_t4 = caddy.put(
            f"{caddy_base}/fdi-core/v1/admin/onboarding/defaults",
            headers=adm_headers,
            json={"primary_gaap": "DUTCH_GAAP", "default_currency": "EUR", "fiscal_year_convention": "CALENDAR"},
        )
        assert r_t4.status_code == 200 and r_t4.json()["seeded_fields"] >= 53, r_t4.text

        # Tab 6: Activate Tenant -> executes all 4 REAL live probes (RLS + S3 + KIE DMN GV-01 + WORM Audit Chain)
        r_t6 = caddy.post(
            f"{caddy_base}/fdi-core/v1/admin/onboarding/activate",
            headers={**adm_headers, "Idempotency-Key": str(uuid.uuid4())},
        )
        assert r_t6.status_code == 200, f"Tab 6 live activation failed ({r_t6.status_code}): {r_t6.text}"
        act_body = r_t6.json()
        assert act_body["status"] == "ACTIVE"
        assert act_body["checks"] == {
            "rls_isolation": "PASS",
            "storage_probe": "PASS",
            "neutral_dmn_golden": "PASS",
            "worm_audit": "PASS",
        }
        report["probes"]["P3_6TAB_ONBOARDING_AND_4_LIVE_PROBES"] = {
            "status": "PASS",
            "seeded_fields": r_t4.json()["seeded_fields"],
            "checks": act_body["checks"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

        # ---- Probe 4: OPA Portfolio/SoD Guards + Direct-to-S3 Presigned POST + 22-Vector Live KIE DMN Dry-Run ----
        t0 = time.perf_counter()
        # 4a. ADMIN attempting Financial Specialist route -> uniform 404 via live OPA
        r_sod = caddy.post(
            f"{caddy_base}/fdi-core/v1/counterparties",
            headers={**adm_headers, "Idempotency-Key": str(uuid.uuid4())},
            json={"legal_name": "Forbidden B.V.", "country_code": "NL", "portfolio_id": "CORP-NL"},
        )
        assert r_sod.status_code == 404, r_sod.text

        # 4b. FINANCIAL_SPECIALIST attempting out-of-portfolio CORP-DE -> uniform 404 via live OPA
        r_bola = caddy.post(
            f"{caddy_base}/fdi-core/v1/counterparties",
            headers={**spec_headers, "Idempotency-Key": str(uuid.uuid4())},
            json={"legal_name": "Wrong Portfolio GmbH", "country_code": "DE", "portfolio_id": "CORP-DE"},
        )
        assert r_bola.status_code == 404, r_bola.text

        # 4c. Create corporate counterparty + case in Postgres under FORCE RLS
        r_cp = caddy.post(
            f"{caddy_base}/fdi-core/v1/counterparties",
            headers={**spec_headers, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "legal_name": "De Groot Kaashandel B.V.",
                "country_code": "NL",
                "portfolio_id": "CORP-NL",
                "registration_number": f"KVK-{run_suffix}",
            },
        )
        assert r_cp.status_code == 201, r_cp.text
        cp_id = r_cp.json()["counterparty_id"]

        r_case = caddy.post(
            f"{caddy_base}/fdi-core/v1/cases",
            headers={**spec_headers, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "counterparty_id": cp_id,
                "external_case_ref": f"BP-E2E-{run_suffix.upper()}",
                "requested_periods": ["FY2024", "FY2025"],
            },
        )
        assert r_case.status_code == 201, r_case.text
        case_id = r_case.json()["case_id"]

        # 4d. Direct-to-S3 Presigned POST upload to real AWS S3 bucket
        pdf_bytes = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
        pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()
        r_intent = caddy.post(
            f"{caddy_base}/fdi-core/v1/cases/{case_id}/documents/upload-intent",
            headers={**spec_headers, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "file_name": "DeGroot_FY2025_AnnualReport.pdf",
                "size_bytes": len(pdf_bytes),
                "sha256": pdf_sha,
                "mime_type": "application/pdf",
            },
        )
        assert r_intent.status_code == 201, r_intent.text
        intent = r_intent.json()
        doc_id = intent["document_id"]

        with httpx.Client(timeout=20.0) as s3_http:
            r_s3 = s3_http.post(
                intent["upload_url"],
                data=intent["upload_fields"],
                files={"file": ("DeGroot_FY2025_AnnualReport.pdf", pdf_bytes, "application/pdf")},
            )
            assert r_s3.status_code in {200, 201, 204}, f"Direct S3 upload failed ({r_s3.status_code}): {r_s3.text}"

        r_view = caddy.get(
            f"{caddy_base}/fdi-core/v1/cases/{case_id}/documents/{doc_id}/viewer-url",
            headers=spec_headers,
        )
        assert r_view.status_code == 200 and "X-Amz-Signature" in r_view.json()["viewer_url"], r_view.text

        # 4e. Live DMN Studio: list models -> create draft -> run 22 Golden Test Vectors against ARM64 KIE DMN 1.5
        r_models = caddy.get(f"{caddy_base}/fdi-core/v1/admin/dmn-models", headers=adm_headers)
        assert r_models.status_code == 200 and len(r_models.json()["models"]) >= 2, r_models.text

        with open("/opt/fdi/app/infra/dmn-service/src/main/resources/neutral-health-ifrs.dmn", encoding="utf-8") as fh:
            dmn_xml = fh.read()
        r_draft = caddy.post(
            f"{caddy_base}/fdi-core/v1/admin/dmn-models/draft",
            headers={**adm_headers, "Idempotency-Key": str(uuid.uuid4())},
            json={"model_key": "neutral-health-ifrs", "layer": "NEUTRAL_HEALTH", "dmn_xml": dmn_xml},
        )
        assert r_draft.status_code == 201, r_draft.text
        draft_id = r_draft.json()["model_id"]

        r_dry = caddy.post(
            f"{caddy_base}/fdi-core/v1/admin/dmn-models/{draft_id}/dry-run",
            headers=adm_headers,
        )
        assert r_dry.status_code == 200, r_dry.text
        dry = r_dry.json()
        assert dry["golden_summary"]["total_vectors"] == 22
        assert dry["golden_summary"]["passed_vectors"] == 22
        assert dry["golden_summary"]["parity_pct"] == "100.00"

        report["probes"]["P4_OPA_S3_PRESIGNED_AND_22VEC_KIE_DMN"] = {
            "status": "PASS",
            "case_id": case_id,
            "document_id": doc_id,
            "dmn_parity_pct": dry["golden_summary"]["parity_pct"],
            "dmn_max_elapsed_ms": dry["golden_summary"]["max_elapsed_ms"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        }

    print("LIVE_RUNTIME_WIRING_REPORT=" + json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())

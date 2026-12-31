"""Live Cloud & Control-Plane Adapters: AWS SSM SecureString, S3 Storage Probe, Keycloak Realm Admin, and Temporal Client."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import httpx

from src.fdi_core.config import settings
from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.interfaces import (
    IntegrationClientResult,
    IntegrationClientSpec,
    IntegrationClientSummary,
)
from src.fdi_core.workflows.governance_workflows import (
    ExitExportInput,
    GoLiveWorkflowInput,
    OverlayRecalcInput,
    PolicyRagIngestionInput,
)
from src.fdi_core.workflows.ingestion_workflow import IngestionWorkflowInput
from src.fdi_core.workflows.webhook_workflow import (
    WebhookDeliveryInput,
    WebhookSecretExpiryInput,
)


def _run_async_sync(coro: Any) -> Any:
    """Run an async coroutine safely whether or not the caller thread already has a running event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class AwsSsmSecretStoreAdapter:
    """AWS Systems Manager Parameter Store `SecureString` adapter (zero monthly secret fee).

    Writes only to server-derived `/fdi/<env>/tenants/<tenant_id>/...` paths.
    """

    def __init__(
        self,
        *,
        region_name: str | None = None,
        kms_key_id: str | None = None,
        cache_ttl_s: int = 300,
        ssm_client: Any = None,
    ) -> None:
        self.region_name = region_name or settings.aws_region
        self.kms_key_id = (kms_key_id if kms_key_id is not None else settings.ssm_kms_key_id).strip()
        self.cache_ttl_s = cache_ttl_s
        self._ssm = ssm_client
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[str, float]] = {}

    def _client(self) -> Any:
        if self._ssm is None:
            import boto3

            self._ssm = boto3.client("ssm", region_name=self.region_name)
        return self._ssm

    def put_secret(self, path: str, plaintext: str) -> str:
        if not path.startswith(f"/fdi/{settings.env_name}/tenants/"):
            raise FdiProblemError(
                status=400,
                error_code="INVALID_SECRET_PATH",
                title="Invalid Secret Path",
                detail="Tenant secrets may only be vaulted under the server-derived tenant prefix.",
            )
        kwargs: dict[str, Any] = {
            "Name": path,
            "Value": plaintext,
            "Type": "SecureString",
            "Overwrite": True,
        }
        if self.kms_key_id:
            kwargs["KeyId"] = self.kms_key_id
        try:
            self._client().put_parameter(**kwargs)
        except Exception as exc:
            raise FdiProblemError(
                status=503,
                error_code="SECRET_STORE_UNAVAILABLE",
                title="Secret Store Unavailable",
                detail="Unable to vault credential in AWS SSM Parameter Store.",
            ) from exc
        with self._lock:
            self._cache[path] = (plaintext, time.monotonic() + float(self.cache_ttl_s))
        return path

    def get_secret(self, ref: str) -> str | None:
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(ref)
            if hit is not None and hit[1] > now:
                return hit[0]
        try:
            resp = self._client().get_parameter(Name=ref, WithDecryption=True)
            val = str(resp["Parameter"]["Value"])
        except Exception:  # noqa: BLE001
            return None
        with self._lock:
            self._cache[ref] = (val, now + float(self.cache_ttl_s))
        return val


class AwsS3StorageProbeAdapter:
    """Live S3 connectivity probe implementing `StoragePort.test_connection`."""

    def __init__(self, *, default_region: str | None = None, s3_client: Any = None) -> None:
        self.default_region = default_region or settings.aws_region
        self._s3 = s3_client

    def test_connection(self, config: dict[str, Any]) -> bool:
        bucket = str(config.get("repository_name") or "").strip()
        if not bucket:
            return False
        provider = str(config.get("provider") or "AWS_S3")
        if provider not in {"AWS_S3", "S3_COMPAT"}:
            return False
        prefix = str(config.get("base_prefix") or "").lstrip("/")
        region = str(config.get("region") or self.default_region)
        endpoint_url = config.get("endpoint_url") or None
        try:
            if self._s3 is not None:
                client = self._s3
            else:
                import boto3

                client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url)
            client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)
            return True
        except Exception:  # noqa: BLE001
            return False

    def ensure_bucket_and_prefix(self, config: dict[str, Any]) -> bool:
        """Tab 2 `AUTO_CREATE` provisioning: ensure bucket exists (with region constraint) & prefix is reachable."""
        bucket = str(config.get("repository_name") or "").strip()
        if not bucket:
            return False
        provider = str(config.get("provider") or "AWS_S3")
        if provider not in {"AWS_S3", "S3_COMPAT"}:
            return False
        region = str(config.get("region") or self.default_region)
        endpoint_url = config.get("endpoint_url") or None
        prefix = str(config.get("base_prefix") or "").lstrip("/").rstrip("/")
        try:
            if self._s3 is not None:
                client = self._s3
            else:
                import boto3

                client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url)
            try:
                client.head_bucket(Bucket=bucket)
            except Exception:  # noqa: BLE001
                kwargs: dict[str, Any] = {"Bucket": bucket}
                if region != "us-east-1":
                    kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
                client.create_bucket(**kwargs)
            if prefix:
                client.put_object(Bucket=bucket, Key=f"{prefix}/.fdi-prefix-init", Body=b"ok")
            return True
        except Exception:  # noqa: BLE001
            return False


class KeycloakAdminRealmAdapter:
    """Idempotently provisions dedicated per-tenant Keycloak realm, 5 FDI roles, and `fdi-core` OIDC client."""

    FDI_ROLES: tuple[str, ...] = (
        "ADMIN",
        "CREDIT_RISK_OFFICER",
        "FINANCIAL_SPECIALIST",
        "AUDITOR",
        "INTEGRATION_CLIENT",
    )

    def __init__(
        self,
        *,
        base_url: str | None = None,
        admin_user: str | None = None,
        admin_password: str | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = (base_url or settings.keycloak_internal_base_url).rstrip("/")
        self.admin_user = admin_user or settings.keycloak_admin_user
        self.admin_password = admin_password if admin_password is not None else settings.keycloak_admin_password
        self._http_client = http_client
        self._active_lock = threading.Lock()
        self._active_cache: dict[tuple[str, str], tuple[bool, float]] = {}

    def _get_admin_token(self, client: httpx.Client) -> str:
        resp = client.post(
            f"{self.base_url}/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": self.admin_user,
                "password": self.admin_password,
            },
        )
        if resp.status_code != 200:
            raise FdiProblemError(
                status=503,
                error_code="KEYCLOAK_ADMIN_AUTH_FAILED",
                title="Identity Provider Provisioning Failed",
                detail="Unable to authenticate against Keycloak master administration realm.",
            )
        return str(resp.json()["access_token"])

    def provision_realm(self, tenant_slug: str, admin_email: str) -> dict[str, str]:
        def _execute(client: httpx.Client) -> dict[str, str]:
            token = self._get_admin_token(client)
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            realm_body = {
                "realm": tenant_slug,
                "enabled": True,
                "roles": {"realm": [{"name": r} for r in self.FDI_ROLES]},
                "clients": [
                    {
                        "clientId": settings.jwt_audience,
                        "enabled": True,
                        "publicClient": False,
                        "directAccessGrantsEnabled": True,
                        "serviceAccountsEnabled": True,
                        "protocol": "openid-connect",
                    }
                ],
            }
            resp = client.post(f"{self.base_url}/admin/realms", json=realm_body, headers=headers)
            if resp.status_code not in {201, 409}:
                raise FdiProblemError(
                    status=503,
                    error_code="KEYCLOAK_REALM_PROVISION_FAILED",
                    title="Realm Provisioning Failed",
                    detail=f"Keycloak returned HTTP {resp.status_code} creating realm {tenant_slug}.",
                )
            # Keycloak 24+/26 Declarative User Profile strips custom attributes (tenant_slug, allowed_portfolios)
            # unless unmanagedAttributePolicy is explicitly ENABLED on the realm profile.
            up_get = client.get(f"{self.base_url}/admin/realms/{tenant_slug}/users/profile", headers=headers)
            if up_get.status_code == 200:
                up_cfg = up_get.json()
                if isinstance(up_cfg, dict) and up_cfg.get("unmanagedAttributePolicy") != "ENABLED":
                    up_cfg["unmanagedAttributePolicy"] = "ENABLED"
                    client.put(f"{self.base_url}/admin/realms/{tenant_slug}/users/profile", json=up_cfg, headers=headers)
            return {"realm": tenant_slug, "invite_sent_to": admin_email}

        if self._http_client is not None:
            return _execute(self._http_client)
        with httpx.Client(timeout=10.0) as client:
            return _execute(client)

    def disable_realm(self, realm: str) -> bool:
        """Disable tenant realm in Keycloak on SUSPEND or OFFBOARD (P1-5)."""
        def _execute(client: httpx.Client) -> bool:
            token = self._get_admin_token(client)
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            resp = client.put(
                f"{self.base_url}/admin/realms/{quote(realm, safe='')}",
                json={"realm": realm, "enabled": False},
                headers=headers,
            )
            return resp.status_code in {200, 204, 404}

        if self._http_client is not None:
            return _execute(self._http_client)
        with httpx.Client(timeout=10.0) as client:
            return _execute(client)

    def delete_realm_rollback(self, realm: str) -> bool:
        """Compensating saga rollback deleting partially provisioned realm on create failure (P1-5)."""
        def _execute(client: httpx.Client) -> bool:
            token = self._get_admin_token(client)
            headers = {"Authorization": f"Bearer {token}"}
            resp = client.delete(f"{self.base_url}/admin/realms/{quote(realm, safe='')}", headers=headers)
            return resp.status_code in {200, 204, 404}

        if self._http_client is not None:
            return _execute(self._http_client)
        with httpx.Client(timeout=10.0) as client:
            return _execute(client)

    # ------------------------------------------------------------------
    # Bank-system (INTEGRATION_CLIENT) confidential clients — `private_key_jwt`
    # ------------------------------------------------------------------

    @staticmethod
    def build_integration_client_representation(spec: IntegrationClientSpec) -> dict[str, Any]:
        """Keycloak client representation: `client_credentials` + Signed JWT (PEM or SSRF-checked JWKS URL)."""
        attributes: dict[str, str] = {
            "token.endpoint.auth.signing.alg": spec.signing_alg,
            "access.token.lifespan": str(spec.access_token_lifespan_s),
            "fdi.integration_client": "true",
        }
        if spec.jwks_url:
            attributes["use.jwks.url"] = "true"
            attributes["jwks.url"] = str(spec.jwks_url)
        else:
            attributes["use.jwks.url"] = "false"
            attributes["jwt.credential.public.key"] = str(spec.public_key_spki_b64)

        def _hardcoded(name: str, value: str, json_type: str) -> dict[str, Any]:
            return {
                "name": f"fdi-{name}",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-hardcoded-claim-mapper",
                "config": {
                    "claim.name": name,
                    "claim.value": value,
                    "jsonType.label": json_type,
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                    "userinfo.token.claim": "false",
                },
            }

        return {
            "clientId": spec.client_id,
            "name": f"FDI bank system {spec.client_id}",
            "enabled": True,
            "protocol": "openid-connect",
            "publicClient": False,
            "bearerOnly": False,
            "standardFlowEnabled": False,
            "implicitFlowEnabled": False,
            "directAccessGrantsEnabled": False,
            "serviceAccountsEnabled": True,
            "clientAuthenticatorType": "client-jwt",
            "attributes": attributes,
            "protocolMappers": [
                {
                    "name": "fdi-audience",
                    "protocol": "openid-connect",
                    "protocolMapper": "oidc-audience-mapper",
                    "config": {
                        "included.client.audience": settings.jwt_audience,
                        "access.token.claim": "true",
                        "id.token.claim": "false",
                    },
                },
                _hardcoded("tenant_slug", spec.tenant_slug, "String"),
                _hardcoded("allowed_portfolios", json.dumps(sorted(spec.allowed_portfolios)), "JSON"),
                _hardcoded("fdi_scopes", json.dumps(list(spec.scopes)), "JSON"),
            ],
        }

    def upsert_integration_client(
        self,
        spec: IntegrationClientSpec,
        *,
        replace_existing: bool = False,
    ) -> IntegrationClientResult:
        def _fail(step: str, resp: httpx.Response) -> FdiProblemError:
            return FdiProblemError(
                status=503,
                error_code="KEYCLOAK_CLIENT_PROVISION_FAILED",
                title="Identity Provider Provisioning Failed",
                detail=f"Keycloak returned HTTP {resp.status_code} while {step}.",
            )

        def _execute(client: httpx.Client) -> IntegrationClientResult:
            token = self._get_admin_token(client)
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            realm_url = f"{self.base_url}/admin/realms/{quote(spec.realm, safe='')}"
            rep = self.build_integration_client_representation(spec)

            found = client.get(f"{realm_url}/clients", params={"clientId": spec.client_id}, headers=headers)
            if found.status_code != 200:
                raise _fail("looking up the client", found)
            existing = [c for c in found.json() if c.get("clientId") == spec.client_id]

            if existing:
                if not replace_existing:
                    raise FdiProblemError(
                        status=409,
                        error_code="MACHINE_CLIENT_EXISTS",
                        title="Conflict",
                        detail="A bank-system client with this client_id already exists; set replace_existing_key=true to rotate its key.",
                    )
                if existing[0].get("attributes", {}).get("fdi.integration_client") != "true":
                    raise FdiProblemError(
                        status=409,
                        error_code="CLIENT_ID_RESERVED",
                        title="Conflict",
                        detail="This client_id belongs to a non-integration Keycloak client and cannot be modified.",
                    )
                client_uuid = str(existing[0]["id"])
                upd = client.put(f"{realm_url}/clients/{client_uuid}", json={**rep, "id": client_uuid}, headers=headers)
                if upd.status_code not in {200, 204}:
                    raise _fail("updating the client", upd)
                # R5b: Keycloak ignores protocolMappers on client PUT; reconcile explicitly via /protocol-mappers/models
                m_list = client.get(f"{realm_url}/clients/{client_uuid}/protocol-mappers/models", headers=headers)
                if m_list.status_code != 200:
                    raise _fail("listing client protocol mappers", m_list)
                existing_mappers = {str(m["name"]): str(m["id"]) for m in m_list.json() if m.get("name") and m.get("id")}
                for desired_m in rep["protocolMappers"]:
                    m_name = str(desired_m["name"])
                    if m_name in existing_mappers:
                        mid = existing_mappers[m_name]
                        m_upd = client.put(
                            f"{realm_url}/clients/{client_uuid}/protocol-mappers/models/{mid}",
                            json={**desired_m, "id": mid},
                            headers=headers,
                        )
                        if m_upd.status_code not in {200, 204}:
                            raise _fail(f"updating protocol mapper {m_name}", m_upd)
                    else:
                        m_crt = client.post(
                            f"{realm_url}/clients/{client_uuid}/protocol-mappers/models",
                            json=desired_m,
                            headers=headers,
                        )
                        if m_crt.status_code not in {200, 201, 204}:
                            raise _fail(f"creating protocol mapper {m_name}", m_crt)
                created = False
            else:
                crt = client.post(f"{realm_url}/clients", json=rep, headers=headers)
                if crt.status_code != 201:
                    raise _fail("creating the client", crt)
                location = crt.headers.get("location", "")
                client_uuid = location.rstrip("/").rsplit("/", 1)[-1] if location else ""
                if not client_uuid:
                    again = client.get(f"{realm_url}/clients", params={"clientId": spec.client_id}, headers=headers)
                    client_uuid = str(again.json()[0]["id"])
                created = True

            sa = client.get(f"{realm_url}/clients/{client_uuid}/service-account-user", headers=headers)
            if sa.status_code != 200:
                raise _fail("resolving the service-account user", sa)
            sa_user_id = str(sa.json()["id"])
            role = client.get(f"{realm_url}/roles/INTEGRATION_CLIENT", headers=headers)
            if role.status_code != 200:
                raise _fail("loading the INTEGRATION_CLIENT realm role", role)
            mapped = client.post(
                f"{realm_url}/users/{sa_user_id}/role-mappings/realm",
                json=[role.json()],
                headers=headers,
            )
            if mapped.status_code not in {200, 204}:
                raise _fail("assigning the INTEGRATION_CLIENT role", mapped)

            issuer_base = (settings.keycloak_issuer_base_url or self.base_url).rstrip("/")
            return IntegrationClientResult(
                client_id=spec.client_id,
                realm=spec.realm,
                created=created,
                token_endpoint=f"{issuer_base}/realms/{spec.realm}/protocol/openid-connect/token",
            )

        if self._http_client is not None:
            return _execute(self._http_client)
        with httpx.Client(timeout=10.0) as client:
            return _execute(client)

    def list_integration_clients(self, realm: str) -> list[IntegrationClientSummary]:
        """List all FDI bank-system confidential clients in the tenant realm (R5c)."""

        def _execute(client: httpx.Client) -> list[IntegrationClientSummary]:
            token = self._get_admin_token(client)
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            realm_url = f"{self.base_url}/admin/realms/{quote(realm, safe='')}"
            resp = client.get(f"{realm_url}/clients", headers=headers)
            if resp.status_code != 200:
                raise FdiProblemError(
                    status=503,
                    error_code="KEYCLOAK_CLIENT_LIST_FAILED",
                    title="Identity Provider Unavailable",
                    detail=f"Keycloak returned HTTP {resp.status_code} listing realm clients.",
                )
            out: list[IntegrationClientSummary] = []
            for item in resp.json():
                attrs = item.get("attributes") or {}
                if attrs.get("fdi.integration_client") != "true":
                    continue
                portfolios: list[str] = []
                scopes: list[str] = []
                for m in item.get("protocolMappers") or []:
                    cfg = m.get("config") or {}
                    cname = cfg.get("claim.name")
                    if cname == "allowed_portfolios" and cfg.get("claim.value"):
                        try:
                            portfolios = [str(p) for p in json.loads(str(cfg["claim.value"]))]
                        except ValueError:
                            portfolios = []
                    elif cname == "fdi_scopes" and cfg.get("claim.value"):
                        try:
                            scopes = [str(s) for s in json.loads(str(cfg["claim.value"]))]
                        except ValueError:
                            scopes = []
                out.append(
                    IntegrationClientSummary(
                        client_id=str(item.get("clientId") or ""),
                        enabled=bool(item.get("enabled", False)),
                        signing_alg=str(attrs.get("token.endpoint.auth.signing.alg") or "RS256"),
                        allowed_portfolios=tuple(portfolios),
                        scopes=tuple(scopes),
                    )
                )
            return sorted(out, key=lambda c: c.client_id)

        if self._http_client is not None:
            return _execute(self._http_client)
        with httpx.Client(timeout=10.0) as client:
            return _execute(client)

    def disable_integration_client(self, realm: str, client_id: str) -> bool:
        """Revoke/disable a bank-system confidential client in the tenant Keycloak realm (R5c)."""

        def _execute(client: httpx.Client) -> bool:
            token = self._get_admin_token(client)
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            realm_url = f"{self.base_url}/admin/realms/{quote(realm, safe='')}"
            found = client.get(f"{realm_url}/clients", params={"clientId": client_id}, headers=headers)
            if found.status_code != 200:
                raise FdiProblemError(
                    status=503,
                    error_code="KEYCLOAK_CLIENT_DISABLE_FAILED",
                    title="Identity Provider Unavailable",
                    detail=f"Keycloak returned HTTP {found.status_code} looking up client.",
                )
            matches = [c for c in found.json() if c.get("clientId") == client_id]
            if not matches or matches[0].get("attributes", {}).get("fdi.integration_client") != "true":
                raise FdiProblemError(
                    status=404,
                    error_code="RESOURCE_NOT_FOUND",
                    title="Not Found",
                    detail="Bank-system client not found.",
                )
            rep = dict(matches[0])
            client_uuid = str(rep["id"])
            rep["enabled"] = False
            upd = client.put(f"{realm_url}/clients/{client_uuid}", json=rep, headers=headers)
            if upd.status_code not in {200, 204}:
                raise FdiProblemError(
                    status=503,
                    error_code="KEYCLOAK_CLIENT_DISABLE_FAILED",
                    title="Identity Provider Unavailable",
                    detail=f"Keycloak returned HTTP {upd.status_code} disabling client.",
                )
            return True

        if self._http_client is not None:
            return _execute(self._http_client)
        with httpx.Client(timeout=10.0) as client:
            return _execute(client)

    def is_user_active(self, realm: str, user_sub: str) -> bool:
        """Verify human user is enabled in Keycloak with <=60s TTL cache (§4.1 / Contract §1A.3)."""
        now = time.monotonic()
        cache_key = (realm, user_sub)
        with self._active_lock:
            hit = self._active_cache.get(cache_key)
            if hit is not None and hit[1] > now:
                return hit[0]

        def _execute(client: httpx.Client) -> bool:
            token = self._get_admin_token(client)
            headers = {"Authorization": f"Bearer {token}"}
            realm_url = f"{self.base_url}/admin/realms/{quote(realm, safe='')}"
            resp = client.get(f"{realm_url}/users/{quote(user_sub, safe='')}", headers=headers)
            if resp.status_code == 404:
                return False
            if resp.status_code != 200:
                raise FdiProblemError(
                    status=503,
                    error_code="IDP_INTROSPECTION_UNAVAILABLE",
                    title="Identity Provider Unavailable",
                    detail="Unable to verify actor active status against identity provider.",
                )
            return bool(resp.json().get("enabled", False))

        if self._http_client is not None:
            active = _execute(self._http_client)
        else:
            with httpx.Client(timeout=5.0) as client:
                active = _execute(client)

        ttl = max(1, min(60, int(settings.active_user_cache_ttl_s)))
        with self._active_lock:
            self._active_cache[cache_key] = (active, time.monotonic() + float(ttl))
        return active


class TemporalClientWorkflowAdapter:
    """Live Temporal gRPC adapter implementing `WorkflowPort` (namespace setup) and `IngestionWorkflowPort`."""

    def __init__(
        self,
        *,
        temporal_address: str | None = None,
        task_queue: str | None = None,
    ) -> None:
        self.temporal_address = temporal_address or settings.temporal_address
        self.task_queue = task_queue or settings.temporal_task_queue

    def provision_namespace(self, temporal_namespace: str) -> bool:
        async def _register() -> bool:
            from google.protobuf.duration_pb2 import Duration
            from temporalio.api.errordetails.v1 import NamespaceAlreadyExistsFailure
            from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
            from temporalio.client import Client
            from temporalio.service import RPCError, RPCStatusCode

            client = await Client.connect(self.temporal_address, namespace="default")
            retention = Duration(seconds=7 * 24 * 3600)
            try:
                await client.workflow_service.register_namespace(
                    RegisterNamespaceRequest(
                        namespace=temporal_namespace,
                        workflow_execution_retention_period=retention,
                    )
                )
            except RPCError as exc:
                if exc.status == RPCStatusCode.ALREADY_EXISTS or isinstance(
                    getattr(exc, "details", None), NamespaceAlreadyExistsFailure
                ):
                    return True
                if "already exists" in str(exc).lower():
                    return True
                raise
            return True

        return bool(_run_async_sync(_register()))

    def start_document_ingestion(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        case_id: str,
        document_id: str,
        job_id: str,
        correlation_id: str,
    ) -> str:
        wf_id = f"fdi-ingest-{case_id[:8]}-{document_id[:8]}-{job_id[:8]}"
        wf_input = IngestionWorkflowInput(
            tenant_id=tenant_id,
            case_id=case_id,
            document_id=document_id,
            job_id=job_id,
            correlation_id=correlation_id,
        )

        async def _start() -> str:
            from temporalio.client import Client
            from temporalio.exceptions import WorkflowAlreadyStartedError

            client = await Client.connect(self.temporal_address, namespace=temporal_namespace)
            try:
                await client.start_workflow(
                    "DocumentIngestionWorkflow",
                    wf_input,
                    id=wf_id,
                    task_queue=self.task_queue,
                    execution_timeout=timedelta(minutes=25),
                )
            except WorkflowAlreadyStartedError:
                pass
            return wf_id

        return str(_run_async_sync(_start()))

    def cancel_workflow(self, *, temporal_namespace: str, workflow_id: str) -> bool:
        if not workflow_id or workflow_id == "pending":
            return False

        async def _cancel() -> bool:
            from temporalio.client import Client

            client = await Client.connect(self.temporal_address, namespace=temporal_namespace)
            handle = client.get_workflow_handle(workflow_id)
            await handle.cancel()
            return True

        try:
            return bool(_run_async_sync(_cancel()))
        except Exception:  # noqa: BLE001
            return False

    def dispatch_webhook_delivery(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        event_id: str,
        subscription_id: str,
    ) -> str:
        """Start deterministic `WebhookDeliveryWorkflow` (`event_id:sub_id` dedupe — R2/H6)."""
        wf_id = f"fdi-wh-{event_id}-{subscription_id}"
        wf_input = WebhookDeliveryInput(
            tenant_id=tenant_id,
            event_id=event_id,
            subscription_id=subscription_id,
        )

        async def _start() -> str:
            from temporalio.client import Client
            from temporalio.exceptions import WorkflowAlreadyStartedError

            client = await Client.connect(self.temporal_address, namespace=temporal_namespace)
            try:
                await client.start_workflow(
                    "WebhookDeliveryWorkflow",
                    wf_input,
                    id=wf_id,
                    task_queue=self.task_queue,
                    execution_timeout=timedelta(minutes=30),
                )
            except WorkflowAlreadyStartedError:
                pass
            return wf_id

        return str(_run_async_sync(_start()))

    def schedule_secret_expiry(
        self,
        *,
        tenant_id: str,
        temporal_namespace: str,
        subscription_id: str,
        previous_secret_ref: str,
        grace_hours: int = 24,
    ) -> str:
        """Start 24h durable Temporal timer clearing rotated `previous_secret_ref` (R3/M4)."""
        import hashlib

        nonce = hashlib.sha256(previous_secret_ref.encode("utf-8")).hexdigest()[:10]
        wf_id = f"fdi-wh-expire-{subscription_id}-{nonce}"
        wf_input = WebhookSecretExpiryInput(
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            previous_secret_ref=previous_secret_ref,
            grace_hours=grace_hours,
        )

        async def _start() -> str:
            from temporalio.client import Client
            from temporalio.exceptions import WorkflowAlreadyStartedError

            client = await Client.connect(self.temporal_address, namespace=temporal_namespace)
            try:
                await client.start_workflow(
                    "WebhookSecretExpiryWorkflow",
                    wf_input,
                    id=wf_id,
                    task_queue=self.task_queue,
                    execution_timeout=timedelta(hours=grace_hours + 2),
                )
            except WorkflowAlreadyStartedError:
                pass
            return wf_id

        return str(_run_async_sync(_start()))

    def start_policy_rag_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        policy_pack_id: str,
        job_id: str,
        storage_object_key: str,
        file_name: str,
        document_language: str,
        correlation_id: str,
        inline_text_pages: list[str] | None = None,
    ) -> str:
        wf_id = f"fdi-policy-rag-{policy_pack_id[:8]}-{job_id[:8]}"
        wf_input = PolicyRagIngestionInput(
            tenant_id=tenant_id,
            policy_pack_id=policy_pack_id,
            job_id=job_id,
            storage_object_key=storage_object_key,
            file_name=file_name,
            document_language=document_language,
            correlation_id=correlation_id,
            inline_text_pages=list(inline_text_pages or []),
        )

        async def _start() -> str:
            from temporalio.client import Client
            from temporalio.exceptions import WorkflowAlreadyStartedError

            client = await Client.connect(self.temporal_address, namespace=f"fdi-{tenant_slug}")
            try:
                await client.start_workflow(
                    "PolicyRagIngestionWorkflow",
                    wf_input,
                    id=wf_id,
                    task_queue=self.task_queue,
                    execution_timeout=timedelta(minutes=20),
                )
            except WorkflowAlreadyStartedError:
                pass
            return wf_id

        return str(_run_async_sync(_start()))

    def start_overlay_recalc_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        case_id: str,
        job_id: str,
        overlay_enabled: bool,
        policy_pack_id: str | None,
        correlation_id: str,
    ) -> str:
        wf_id = f"fdi-overlay-{case_id[:8]}-{job_id[:8]}"
        wf_input = OverlayRecalcInput(
            tenant_id=tenant_id,
            case_id=case_id,
            job_id=job_id,
            overlay_enabled=overlay_enabled,
            policy_pack_id=policy_pack_id,
            correlation_id=correlation_id,
        )

        async def _start() -> str:
            from temporalio.client import Client
            from temporalio.exceptions import WorkflowAlreadyStartedError

            client = await Client.connect(self.temporal_address, namespace=f"fdi-{tenant_slug}")
            try:
                await client.start_workflow(
                    "OverlayRecalcWorkflow",
                    wf_input,
                    id=wf_id,
                    task_queue=self.task_queue,
                    execution_timeout=timedelta(minutes=5),
                )
            except WorkflowAlreadyStartedError:
                pass
            return wf_id

        return str(_run_async_sync(_start()))

    def start_go_live_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        correlation_id: str,
    ) -> tuple[str, dict[str, Any]]:
        wf_id = f"fdi-golive-{tenant_slug}-{correlation_id[:8]}"
        wf_input = GoLiveWorkflowInput(
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            correlation_id=correlation_id,
        )

        async def _exec() -> tuple[str, dict[str, Any]]:
            from temporalio.client import Client

            client = await Client.connect(self.temporal_address, namespace=f"fdi-{tenant_slug}")
            res = await client.execute_workflow(
                "OnboardingGoLiveWorkflow",
                wf_input,
                id=wf_id,
                task_queue=self.task_queue,
                execution_timeout=timedelta(minutes=5),
            )
            return wf_id, {
                "tenant_id": res.tenant_id,
                "status": res.status,
                "checks": dict(res.checks),
                "temporal_workflow_id": wf_id,
            }

        return _run_async_sync(_exec())

    def start_exit_export_workflow(
        self,
        *,
        tenant_id: str,
        tenant_slug: str,
        approval_id: str,
        job_id: str,
        include_documents: bool,
        include_audit_chain: bool,
        correlation_id: str,
    ) -> str:
        wf_id = f"fdi-exit-export-{approval_id[:8]}-{job_id[:8]}"
        wf_input = ExitExportInput(
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            approval_id=approval_id,
            job_id=job_id,
            include_documents=include_documents,
            include_audit_chain=include_audit_chain,
            correlation_id=correlation_id,
        )

        async def _start() -> str:
            from temporalio.client import Client
            from temporalio.exceptions import WorkflowAlreadyStartedError

            client = await Client.connect(self.temporal_address, namespace=f"fdi-{tenant_slug}")
            try:
                await client.start_workflow(
                    "ExitExportWorkflow",
                    wf_input,
                    id=wf_id,
                    task_queue=self.task_queue,
                    execution_timeout=timedelta(minutes=15),
                )
            except WorkflowAlreadyStartedError:
                pass
            return wf_id

        return str(_run_async_sync(_start()))

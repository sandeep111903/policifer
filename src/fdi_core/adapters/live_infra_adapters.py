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
from src.fdi_core.ports.interfaces import IntegrationClientResult, IntegrationClientSpec
from src.fdi_core.workflows.ingestion_workflow import IngestionWorkflowInput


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

    # ------------------------------------------------------------------
    # Bank-system (INTEGRATION_CLIENT) confidential clients — `private_key_jwt`
    # ------------------------------------------------------------------

    @staticmethod
    def build_integration_client_representation(spec: IntegrationClientSpec) -> dict[str, Any]:
        """Keycloak client representation: `client_credentials` + Signed JWT client auth + FDI claim mappers."""
        attributes: dict[str, str] = {
            "token.endpoint.auth.signing.alg": spec.signing_alg,
            "access.token.lifespan": str(spec.access_token_lifespan_s),
            "fdi.integration_client": "true",
        }
        if spec.jwks_url:
            attributes["use.jwks.url"] = "true"
            attributes["jwks.url"] = spec.jwks_url
        else:
            attributes["use.jwks.url"] = "false"
            attributes["jwt.credential.public.key"] = str(spec.public_key_spki_b64 or "")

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

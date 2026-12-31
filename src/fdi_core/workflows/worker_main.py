"""Supervised Temporal Ingestion Worker Registry & Standalone Worker Entrypoint.

Sprint 3.5 Hardening:
  - P0-3: Dedicated `ThreadPoolExecutor` activity_executor for sync I/O activities (never blocks asyncio loop).
  - P0-5: Boot-time `start_for_active_tenants()` launches workers for all `ACTIVE` tenant namespaces
    immediately on startup (surviving daily 22:00 auto-stop reboots) with supervised backoff restarts
    and live health tracking.
"""

from __future__ import annotations

import argparse
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from temporalio.client import Client
from temporalio.worker import Worker

from src.fdi_core.config import settings
from src.fdi_core.ports.ai_ports import AiEndpointConfig, EndpointRole
from src.fdi_core.workflows.activities import IngestionActivities
from src.fdi_core.workflows.governance_workflows import (
    ExitExportWorkflow,
    GovernanceActivities,
    OnboardingGoLiveWorkflow,
    OverlayRecalcWorkflow,
    PolicyRagIngestionWorkflow,
)
from src.fdi_core.workflows.ingestion_workflow import DocumentIngestionWorkflow
from src.fdi_core.workflows.webhook_workflow import (
    WebhookActivities,
    WebhookDeliveryWorkflow,
    WebhookSecretExpiryWorkflow,
)

if TYPE_CHECKING:
    from src.fdi_core.main import AppContainer


def build_ingestion_activities(container: AppContainer) -> IngestionActivities:
    """Wire `IngestionActivities` cleanly onto `AppContainer` Hexagonal Ports."""

    def _resolve_endpoint(tenant_id: str, role: EndpointRole) -> AiEndpointConfig:
        cached = container.endpoint_configs.get((tenant_id, role))
        if cached is not None:
            return cached
        for row in container.tenants.list_ai_endpoints(tenant_id):
            r_role: EndpointRole = row["endpoint_role"]
            api_key = container.secrets.get_secret(str(row["api_key_ref"])) or ""
            hmac_ref = row.get("hmac_secret_ref")
            hmac_sec = container.secrets.get_secret(str(hmac_ref)) if hmac_ref else None
            cfg = AiEndpointConfig(
                tenant_id=tenant_id,
                endpoint_role=r_role,
                provider_type=str(row["provider_type"]),
                endpoint_url=str(row["endpoint_url"]),
                model_id=str(row["model_id"]),
                api_key=api_key,
                hmac_secret=hmac_sec,
                timeout_s=int(row.get("timeout_s", 120)),
                max_cold_start_wait_s=int(row.get("max_cold_start_wait_s", 180)),
            )
            container.endpoint_configs[(tenant_id, r_role)] = cfg
            container.cold_start.register_endpoint(cfg)
        resolved = container.endpoint_configs.get((tenant_id, role))
        if resolved is None:
            raise ValueError(f"AI endpoint role {role} is not configured for tenant {tenant_id}.")
        return resolved

    def _resolve_bucket(tenant_id: str) -> str:
        cfg = container.tenants.get_storage_config(tenant_id)
        if cfg and cfg.get("repository_name"):
            return str(cfg["repository_name"])
        return container.default_bucket

    return IngestionActivities(
        case_repo=container.cases,
        storage=container.presigned_storage,
        parser=container.parser,
        llm=container.llm,
        vlm=container.vlm,
        embedder=container.embedder,
        dmn_engine=container.dmn_engine,
        cold_start=container.cold_start,
        endpoint_resolver=_resolve_endpoint,
        bucket_resolver=_resolve_bucket,
        analyst_repo=container.analyst,
    )


def build_webhook_activities(container: AppContainer) -> WebhookActivities:
    return WebhookActivities(
        analyst_repo=container.analyst,
        secrets=container.secrets,
        events=container.events,
    )


def build_governance_activities(container: AppContainer) -> GovernanceActivities:
    def _resolve_bucket(tenant_id: str) -> str:
        cfg = container.tenants.get_storage_config(tenant_id)
        if cfg and cfg.get("repository_name"):
            return str(cfg["repository_name"])
        return container.default_bucket

    return GovernanceActivities(
        tenants=container.tenants,
        cases=container.cases,
        analyst=container.analyst,
        governance=container.governance,
        dmn_engine=container.dmn_engine,
        presigned_storage=container.presigned_storage,
        bucket_resolver=_resolve_bucket,
    )


def _activity_list(
    acts: IngestionActivities,
    wh_acts: WebhookActivities | None = None,
    gov_acts: GovernanceActivities | None = None,
) -> list[Any]:
    items: list[Any] = [
        acts.preflight_warmup_activity,
        acts.mark_job_failed_activity,
        acts.parse_document_activity,
        acts.map_and_extract_activity,
        acts.embed_case_chunks_activity,
        acts.validate_and_calculate_activity,
        acts.generate_narrative_activity,
    ]
    if wh_acts is not None:
        items.extend([
            wh_acts.deliver_webhook_activity,
            wh_acts.mark_outbox_dead_letter_activity,
            wh_acts.clear_previous_webhook_secret_activity,
        ])
    if gov_acts is not None:
        items.extend([
            gov_acts.parse_and_index_policy_rag_activity,
            gov_acts.recalculate_policy_overlay_activity,
            gov_acts.execute_go_live_probes_activity,
            gov_acts.generate_exit_export_bundle_activity,
            gov_acts.mark_governance_job_failed_activity,
        ])
    return items


class EmbeddedTemporalWorkerRegistry:
    """Supervised per-namespace worker manager for single-node MVP-1 (`0` extra container RAM)."""

    def __init__(
        self,
        *,
        container: AppContainer,
        temporal_address: str,
        task_queue: str,
        max_activity_workers: int = 8,
        initial_backoff_s: float = 2.0,
        max_backoff_s: float = 30.0,
    ) -> None:
        self.container = container
        self.temporal_address = temporal_address
        self.task_queue = task_queue
        self.max_activity_workers = max_activity_workers
        self.initial_backoff_s = initial_backoff_s
        self.max_backoff_s = max_backoff_s
        self._lock = threading.Lock()
        self._namespaces: set[str] = set()
        self._threads: list[threading.Thread] = []
        self._health: dict[str, dict[str, Any]] = {}
        self._stop_event = threading.Event()

    def start_for_active_tenants(self) -> list[str]:
        """Start supervised workers for every ACTIVE tenant namespace on boot (P0-5)."""
        started: list[str] = []
        for tenant in self.container.tenants.list_active_tenants():
            self.ensure_namespace_worker(tenant.temporal_namespace)
            started.append(tenant.temporal_namespace)
        return started

    def ensure_namespace_worker(self, temporal_namespace: str) -> None:
        with self._lock:
            if temporal_namespace in self._namespaces:
                return
            self._namespaces.add(temporal_namespace)
            self._health[temporal_namespace] = {
                "state": "STARTING",
                "restarts": 0,
                "last_error": None,
                "updated_at": datetime.now(UTC).isoformat(),
            }

        def _set_health(state: str, *, restarts: int, last_error: str | None = None) -> None:
            with self._lock:
                self._health[temporal_namespace] = {
                    "state": state,
                    "restarts": restarts,
                    "last_error": last_error,
                    "updated_at": datetime.now(UTC).isoformat(),
                }

        def _runner() -> None:
            restarts = 0
            backoff = self.initial_backoff_s
            while not self._stop_event.is_set():
                async def _run_once(cur_restarts: int = restarts) -> None:
                    acts = build_ingestion_activities(self.container)
                    wh_acts = build_webhook_activities(self.container)
                    gov_acts = build_governance_activities(self.container)
                    client = await Client.connect(self.temporal_address, namespace=temporal_namespace)
                    with ThreadPoolExecutor(max_workers=self.max_activity_workers) as executor:
                        worker = Worker(
                            client,
                            task_queue=self.task_queue,
                            workflows=[
                                DocumentIngestionWorkflow,
                                WebhookDeliveryWorkflow,
                                WebhookSecretExpiryWorkflow,
                                PolicyRagIngestionWorkflow,
                                OverlayRecalcWorkflow,
                                OnboardingGoLiveWorkflow,
                                ExitExportWorkflow,
                            ],
                            activities=_activity_list(acts, wh_acts, gov_acts),
                            activity_executor=executor,
                        )
                        async with worker:
                            _set_health("RUNNING", restarts=cur_restarts, last_error=None)
                            while not self._stop_event.is_set():
                                await asyncio.sleep(1.0)

                try:
                    asyncio.run(_run_once())
                    break
                except Exception as exc:  # noqa: BLE001
                    if self._stop_event.is_set():
                        break
                    restarts += 1
                    _set_health("BACKOFF", restarts=restarts, last_error=str(exc)[:300])
                    self._stop_event.wait(timeout=backoff)
                    backoff = min(self.max_backoff_s, backoff * 2.0)

            _set_health("STOPPED", restarts=restarts, last_error=self._health.get(temporal_namespace, {}).get("last_error"))

        t = threading.Thread(target=_runner, name=f"fdi-temporal-worker-{temporal_namespace}", daemon=True)
        t.start()
        with self._lock:
            self._threads.append(t)

    def health_snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {ns: dict(info) for ns, info in self._health.items()}

    def shutdown(self) -> None:
        self._stop_event.set()


async def run_standalone_worker(namespace: str) -> None:
    from src.fdi_core.runtime import build_live_container

    container = build_live_container(settings)
    acts = build_ingestion_activities(container)
    wh_acts = build_webhook_activities(container)
    gov_acts = build_governance_activities(container)
    client = await Client.connect(settings.temporal_address, namespace=namespace)
    with ThreadPoolExecutor(max_workers=8) as executor:
        worker = Worker(
            client,
            task_queue=settings.temporal_task_queue,
            workflows=[
                DocumentIngestionWorkflow,
                WebhookDeliveryWorkflow,
                WebhookSecretExpiryWorkflow,
                PolicyRagIngestionWorkflow,
                OverlayRecalcWorkflow,
                OnboardingGoLiveWorkflow,
                ExitExportWorkflow,
            ],
            activities=_activity_list(acts, wh_acts, gov_acts),
            activity_executor=executor,
        )
        await worker.run()


def main() -> None:
    parser = argparse.ArgumentParser(description="Standalone FDI Temporal Ingestion Worker")
    parser.add_argument("--namespace", required=True, help="Tenant Temporal namespace (e.g. fdi-degroot)")
    args = parser.parse_args()
    asyncio.run(run_standalone_worker(args.namespace))


if __name__ == "__main__":
    main()

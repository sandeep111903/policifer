"""Temporal Ingestion Worker Factory & Standalone Entrypoint for Standalone FDI (`fdi_core`)."""

from __future__ import annotations

import argparse
import asyncio
import threading
from typing import TYPE_CHECKING

from temporalio.client import Client
from temporalio.worker import Worker

from src.fdi_core.config import settings
from src.fdi_core.ports.ai_ports import AiEndpointConfig, EndpointRole
from src.fdi_core.workflows.activities import IngestionActivities
from src.fdi_core.workflows.ingestion_workflow import DocumentIngestionWorkflow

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
    )


class EmbeddedTemporalWorkerRegistry:
    """Lightweight per-namespace worker manager for single-node MVP-1 deployments (`0` extra container RAM)."""

    def __init__(self, *, container: AppContainer, temporal_address: str, task_queue: str) -> None:
        self.container = container
        self.temporal_address = temporal_address
        self.task_queue = task_queue
        self._lock = threading.Lock()
        self._namespaces: set[str] = set()
        self._threads: list[threading.Thread] = []
        self._stop_event = threading.Event()

    def ensure_namespace_worker(self, temporal_namespace: str) -> None:
        with self._lock:
            if temporal_namespace in self._namespaces:
                return
            self._namespaces.add(temporal_namespace)

        def _runner() -> None:
            async def _run() -> None:
                acts = build_ingestion_activities(self.container)
                client = await Client.connect(self.temporal_address, namespace=temporal_namespace)
                worker = Worker(
                    client,
                    task_queue=self.task_queue,
                    workflows=[DocumentIngestionWorkflow],
                    activities=[
                        acts.preflight_warmup_activity,
                        acts.mark_job_failed_activity,
                        acts.parse_document_activity,
                        acts.map_and_extract_activity,
                        acts.embed_case_chunks_activity,
                        acts.validate_and_calculate_activity,
                        acts.generate_narrative_activity,
                    ],
                )
                async with worker:
                    while not self._stop_event.is_set():
                        await asyncio.sleep(1.0)

            try:
                asyncio.run(_run())
            except Exception:  # noqa: BLE001
                with self._lock:
                    self._namespaces.discard(temporal_namespace)

        t = threading.Thread(target=_runner, name=f"fdi-temporal-worker-{temporal_namespace}", daemon=True)
        t.start()
        with self._lock:
            self._threads.append(t)

    def shutdown(self) -> None:
        self._stop_event.set()


async def run_standalone_worker(namespace: str) -> None:
    from src.fdi_core.runtime import build_live_container

    container = build_live_container(settings)
    acts = build_ingestion_activities(container)
    client = await Client.connect(settings.temporal_address, namespace=namespace)
    worker = Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[DocumentIngestionWorkflow],
        activities=[
            acts.preflight_warmup_activity,
            acts.mark_job_failed_activity,
            acts.parse_document_activity,
            acts.map_and_extract_activity,
            acts.embed_case_chunks_activity,
            acts.validate_and_calculate_activity,
            acts.generate_narrative_activity,
        ],
    )
    await worker.run()


def main() -> None:
    parser = argparse.ArgumentParser(description="Standalone FDI Temporal Ingestion Worker")
    parser.add_argument("--namespace", required=True, help="Tenant Temporal namespace (e.g. fdi-degroot)")
    args = parser.parse_args()
    asyncio.run(run_standalone_worker(args.namespace))


if __name__ == "__main__":
    main()

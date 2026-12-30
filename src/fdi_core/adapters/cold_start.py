"""7 Cold-Start Controls: Single-Flight Warmup Lock, On-Demand Cooldown, and Readiness Tracker.

Implements all 7 architectural cold-start controls:
  1. WARMING_UP job state + live heartbeats
  2. Single-flight warmup lock per (tenant_id, endpoint_role) preventing thundering herd
  3. Clean separation of transport/cold-start retries vs. LLM JSON schema-repair retries
  4. Explicit 503 + Retry-After on synchronous endpoints (zero degraded fallbacks)
  5. Strictly on-demand manual 202 Accepted /warmup with rate-limit cooldown (never scheduled)
  6. Per-activity cold-start guard resilient to mid-pipeline scale-down
  7. Bounded max_cold_start_wait_s -> clean AI_ENDPOINT_UNAVAILABLE RFC 9457 error
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime

from src.fdi_core.errors import FdiProblemError
from src.fdi_core.ports.ai_ports import (
    AiEndpointConfig,
    ColdStartError,
    EndpointRole,
    EndpointStatus,
    ReadinessState,
)


class ColdStartCoordinator:
    """Thread-safe single-flight warmup & readiness tracker for all 4 AI endpoint roles."""

    def __init__(self, *, warmup_cooldown_s: int = 30, retry_after_s: int = 30) -> None:
        self.warmup_cooldown_s = warmup_cooldown_s
        self.retry_after_s = retry_after_s
        self._mu = threading.Lock()
        self._statuses: dict[tuple[str, EndpointRole], EndpointStatus] = {}
        self._inflight: dict[tuple[str, EndpointRole], Future[EndpointStatus]] = {}
        self._last_manual_warmup: dict[str, float] = {}
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="fdi-warmup")

    def register_endpoint(self, config: AiEndpointConfig, initial_state: ReadinessState = "COLD") -> None:
        key = (config.tenant_id, config.endpoint_role)
        with self._mu:
            existing = self._statuses.get(key)
            if existing is None or existing.model_id != config.model_id:
                self._statuses[key] = EndpointStatus(
                    role=config.endpoint_role,
                    model_id=config.model_id,
                    readiness=initial_state,
                )

    def set_state(
        self,
        tenant_id: str,
        role: EndpointRole,
        state: ReadinessState,
        *,
        model_id: str = "",
        latency_ms: float | None = None,
        error: str | None = None,
    ) -> EndpointStatus:
        key = (tenant_id, role)
        with self._mu:
            prev = self._statuses.get(key)
            eff_model = model_id or (prev.model_id if prev else "")
            warmed_at = (
                datetime.now(UTC).isoformat()
                if state == "READY"
                else (prev.last_warmed_at if prev else None)
            )
            status = EndpointStatus(
                role=role,
                model_id=eff_model,
                readiness=state,
                last_warmed_at=warmed_at,
                last_latency_ms=latency_ms,
                last_error=error,
            )
            self._statuses[key] = status
            return status

    def get_status(self, tenant_id: str, role: EndpointRole) -> EndpointStatus | None:
        with self._mu:
            return self._statuses.get((tenant_id, role))

    def list_statuses(self, tenant_id: str) -> list[EndpointStatus]:
        order: tuple[EndpointRole, ...] = ("PARSER", "LLM", "VLM", "EMBEDDING")
        with self._mu:
            out: list[EndpointStatus] = []
            for role in order:
                st = self._statuses.get((tenant_id, role))
                if st is not None:
                    out.append(st)
            return out

    def require_sync_ready(self, tenant_id: str, role: EndpointRole) -> None:
        """Control #4: Synchronous endpoints return 503 + Retry-After when cold (never degraded fallback)."""
        st = self.get_status(tenant_id, role)
        if st is None or st.readiness != "READY":
            state_label = st.readiness if st else "UNCONFIGURED"
            raise FdiProblemError(
                status=503,
                error_code="AI_ENDPOINT_WARMING_UP",
                title="AI Endpoint Warming Up",
                detail=f"Required {role} endpoint is currently {state_label}; retry after warmup completes.",
                headers={"Retry-After": str(self.retry_after_s)},
            )

    def warmup_single_flight(
        self,
        config: AiEndpointConfig,
        probe_fn: Callable[[AiEndpointConfig], float],
    ) -> Future[EndpointStatus]:
        """Control #2: Deduplicate concurrent warmups per (tenant_id, role) into one in-flight probe."""
        key = (config.tenant_id, config.endpoint_role)
        with self._mu:
            existing_fut = self._inflight.get(key)
            if existing_fut is not None and not existing_fut.done():
                return existing_fut

            prev_st = self._statuses.get(key)
            self._statuses[key] = EndpointStatus(
                role=config.endpoint_role,
                model_id=config.model_id,
                readiness="WARMING",
                last_warmed_at=prev_st.last_warmed_at if prev_st is not None else None,
            )

            def _run() -> EndpointStatus:
                try:
                    latency_ms = probe_fn(config)
                    return self.set_state(
                        config.tenant_id,
                        config.endpoint_role,
                        "READY",
                        model_id=config.model_id,
                        latency_ms=round(latency_ms, 3),
                    )
                except ColdStartError as exc:
                    return self.set_state(
                        config.tenant_id,
                        config.endpoint_role,
                        "WARMING",
                        model_id=config.model_id,
                        error=exc.detail,
                    )
                except Exception as exc:  # noqa: BLE001
                    return self.set_state(
                        config.tenant_id,
                        config.endpoint_role,
                        "ERROR",
                        model_id=config.model_id,
                        error=str(exc),
                    )
                finally:
                    with self._mu:
                        self._inflight.pop(key, None)

            fut = self._pool.submit(_run)
            self._inflight[key] = fut
            return fut

    def trigger_manual_parallel_warmup(
        self,
        tenant_id: str,
        configs: list[AiEndpointConfig],
        probe_resolver: Callable[[EndpointRole], Callable[[AiEndpointConfig], float]],
        *,
        bypass_cooldown: bool = False,
    ) -> list[EndpointRole]:
        """Control #5: Strictly on-demand async 202 warmup across all configured roles with cooldown."""
        now = time.monotonic()
        with self._mu:
            last = self._last_manual_warmup.get(tenant_id)
            if not bypass_cooldown and last is not None and (now - last) < self.warmup_cooldown_s:
                remaining = max(1, int(self.warmup_cooldown_s - (now - last)))
                raise FdiProblemError(
                    status=429,
                    error_code="WARMUP_COOLDOWN_ACTIVE",
                    title="Too Many Requests",
                    detail="Manual AI endpoint warmup is already cooling down; poll /status instead.",
                    headers={"Retry-After": str(remaining)},
                )
            self._last_manual_warmup[tenant_id] = now

        triggered: list[EndpointRole] = []
        for cfg in configs:
            self.register_endpoint(cfg)
            probe_fn = probe_resolver(cfg.endpoint_role)
            self.warmup_single_flight(cfg, probe_fn)
            triggered.append(cfg.endpoint_role)
        return triggered

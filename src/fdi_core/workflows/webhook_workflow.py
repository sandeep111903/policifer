"""Deterministic Temporal Workflows & Sync Activities for Async Webhook Relay (R2/H6) & Secret Grace Expiry (R3/M4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

from src.fdi_core.ports.analyst_ports import (
    AnalystTrustRepositoryPort,
    EventDeliveryPort,
)
from src.fdi_core.ports.interfaces import SecretStorePort


@dataclass
class WebhookDeliveryInput:
    tenant_id: str
    event_id: str
    subscription_id: str


@dataclass
class WebhookDeliveryResult:
    event_id: str
    subscription_id: str
    delivered: bool
    http_status: int | None = None
    error: str | None = None


@dataclass
class WebhookSecretExpiryInput:
    tenant_id: str
    subscription_id: str
    previous_secret_ref: str
    grace_hours: int = 24


class WebhookActivities:
    """Stateless sync activities executed on Temporal's ThreadPoolExecutor (zero asyncio blocking)."""

    def __init__(
        self,
        *,
        analyst_repo: AnalystTrustRepositoryPort,
        secrets: SecretStorePort,
        events: EventDeliveryPort,
    ) -> None:
        self.analyst_repo = analyst_repo
        self.secrets = secrets
        self.events = events

    @activity.defn(name="deliver_webhook_activity")
    def deliver_webhook_activity(self, inp: WebhookDeliveryInput) -> WebhookDeliveryResult:
        ev = self.analyst_repo.get_outbox_event(inp.tenant_id, inp.event_id)
        if ev is None:
            return WebhookDeliveryResult(
                event_id=inp.event_id,
                subscription_id=inp.subscription_id,
                delivered=False,
                error="OUTBOX_EVENT_NOT_FOUND",
            )
        sub = self.analyst_repo.get_webhook(inp.tenant_id, inp.subscription_id)
        if sub is None or not sub.is_active:
            return WebhookDeliveryResult(
                event_id=inp.event_id,
                subscription_id=inp.subscription_id,
                delivered=False,
                error="SUBSCRIPTION_INACTIVE",
            )

        secrets: list[str] = []
        active_sec = self.secrets.get_secret(sub.active_secret_ref)
        if active_sec:
            secrets.append(active_sec)
        if sub.previous_secret_ref:
            prev_sec = self.secrets.get_secret(sub.previous_secret_ref)
            if prev_sec:
                secrets.append(prev_sec)

        ok, http_status, err = self.events.deliver(
            target_url=sub.target_url,
            webhook_id=ev.event_id,
            cloudevent=ev.cloudevent,
            secrets=secrets,
        )
        new_attempts = ev.attempts + 1
        if ok:
            self.analyst_repo.update_outbox_delivery(
                inp.tenant_id,
                ev.event_id,
                delivery_status="DELIVERED",
                attempts=new_attempts,
                last_error=None,
            )
            return WebhookDeliveryResult(
                event_id=ev.event_id,
                subscription_id=sub.subscription_id,
                delivered=True,
                http_status=http_status,
            )

        self.analyst_repo.update_outbox_delivery(
            inp.tenant_id,
            ev.event_id,
            delivery_status="PENDING",
            attempts=new_attempts,
            last_error=err,
        )
        non_retryable = bool(err and ("WEBHOOK_SSRF_BLOCKED" in err or "WEBHOOK_REDIRECT_BLOCKED" in err))
        raise ApplicationError(err or "Webhook delivery failed", non_retryable=non_retryable)

    @activity.defn(name="mark_outbox_dead_letter_activity")
    def mark_outbox_dead_letter_activity(self, inp: WebhookDeliveryInput, error_summary: str) -> None:
        ev = self.analyst_repo.get_outbox_event(inp.tenant_id, inp.event_id)
        if ev is None:
            return
        self.analyst_repo.update_outbox_delivery(
            inp.tenant_id,
            ev.event_id,
            delivery_status="DEAD_LETTER",
            attempts=max(1, ev.attempts),
            last_error=error_summary[:500],
        )

    @activity.defn(name="clear_previous_webhook_secret_activity")
    def clear_previous_webhook_secret_activity(self, inp: WebhookSecretExpiryInput) -> bool:
        return self.analyst_repo.clear_previous_webhook_secret(
            inp.tenant_id,
            inp.subscription_id,
            expected_previous_ref=inp.previous_secret_ref,
        )


@workflow.defn(name="WebhookDeliveryWorkflow")
class WebhookDeliveryWorkflow:
    """Async outbox relay with exponential backoff retries before DEAD_LETTER (zero DDL — R2/H6)."""

    @workflow.run
    async def run(self, inp: WebhookDeliveryInput) -> WebhookDeliveryResult:
        try:
            return await workflow.execute_activity(
                "deliver_webhook_activity",
                inp,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=2),
                    backoff_coefficient=2.0,
                    maximum_interval=timedelta(seconds=60),
                    maximum_attempts=5,
                ),
            )
        except ActivityError as exc:
            err_msg = str(exc.cause or exc)
            await workflow.execute_activity(
                "mark_outbox_dead_letter_activity",
                args=[inp, err_msg],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            return WebhookDeliveryResult(
                event_id=inp.event_id,
                subscription_id=inp.subscription_id,
                delivered=False,
                error=err_msg,
            )


@workflow.defn(name="WebhookSecretExpiryWorkflow")
class WebhookSecretExpiryWorkflow:
    """Durable 24h Temporal timer expiring rotated webhook `previous_secret_ref` (zero DDL — R3/M4)."""

    @workflow.run
    async def run(self, inp: WebhookSecretExpiryInput) -> bool:
        await workflow.sleep(timedelta(hours=max(1, inp.grace_hours)))
        return bool(
            await workflow.execute_activity(
                "clear_previous_webhook_secret_activity",
                inp,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        )

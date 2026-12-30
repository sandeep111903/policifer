"""Sprint 4.5 Temporal Determinism & Replayer Verification for WebhookDeliveryWorkflow & WebhookSecretExpiryWorkflow.

Executes both workflows end-to-end against Temporal's embedded time-skipping test server
(`WorkflowEnvironment.start_time_skipping()`), captures real protobuf `WorkflowHistory` logs,
and replays them via `temporalio.worker.Replayer` to guarantee 100% deterministic execution.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx
import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from src.fdi_core.adapters.memory_analyst_repo import InMemoryAnalystTrustRepository
from src.fdi_core.adapters.webhooks import StandardWebhookEventDeliveryAdapter
from src.fdi_core.ports.memory_adapters import InMemorySecretStore
from src.fdi_core.workflows.webhook_workflow import (
    WebhookActivities,
    WebhookDeliveryInput,
    WebhookDeliveryWorkflow,
    WebhookSecretExpiryInput,
    WebhookSecretExpiryWorkflow,
)


@pytest.mark.asyncio
async def test_webhook_delivery_workflow_retries_to_success_and_replays() -> None:
    repo = InMemoryAnalystTrustRepository()
    secrets = InMemorySecretStore()
    tid = "tenant-wh-retry"
    ref_active = secrets.put_secret("/fdi/mvp1/tenants/t/webhooks/active", "whsec_active_secret_123")
    sub = repo.create_webhook(
        tid,
        target_url="https://hooks.bank.example/fdi",
        event_types=["fdi.snapshot.frozen"],
        active_secret_ref=ref_active,
    )
    ev = repo.append_outbox_event(
        tid,
        subject_id="case-1",
        event_type="fdi.snapshot.frozen",
        correlation_id="corr-1",
        cloudevent={"id": "ce-1", "type": "fdi.snapshot.frozen"},
    )

    call_count = {"n": 0}

    def _flaky_receiver(_req: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True})

    events = StandardWebhookEventDeliveryAdapter(
        dns_resolver=lambda _h, _p: ["93.184.216.34"],
        http_transport=httpx.MockTransport(_flaky_receiver),
    )
    acts = WebhookActivities(analyst_repo=repo, secrets=secrets, events=events)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        with ThreadPoolExecutor(max_workers=2) as pool:
            async with Worker(
                env.client,
                task_queue="fdi-wh-test",
                workflows=[WebhookDeliveryWorkflow],
                activities=[acts.deliver_webhook_activity, acts.mark_outbox_dead_letter_activity],
                activity_executor=pool,
            ):
                handle = await env.client.start_workflow(
                    WebhookDeliveryWorkflow.run,
                    WebhookDeliveryInput(tenant_id=tid, event_id=ev.event_id, subscription_id=sub.subscription_id),
                    id=f"fdi-wh-{ev.event_id}-{sub.subscription_id}",
                    task_queue="fdi-wh-test",
                )
                res = await handle.result()
                assert res.delivered is True and res.http_status == 200
                assert call_count["n"] == 3
                saved_ev = repo.get_outbox_event(tid, ev.event_id)
                assert saved_ev is not None and saved_ev.delivery_status == "DELIVERED" and saved_ev.attempts == 3

                history = await handle.fetch_history()
                replayer = Replayer(workflows=[WebhookDeliveryWorkflow])
                await replayer.replay_workflow(history)


@pytest.mark.asyncio
async def test_webhook_delivery_workflow_dead_letters_non_retryable_ssrf_and_replays() -> None:
    repo = InMemoryAnalystTrustRepository()
    secrets = InMemorySecretStore()
    tid = "tenant-wh-dlq"
    ref_active = secrets.put_secret("/fdi/mvp1/tenants/t/webhooks/active", "whsec_active_secret_123")
    sub = repo.create_webhook(
        tid,
        target_url="https://rebind.bank.example/fdi",
        event_types=["*"],
        active_secret_ref=ref_active,
    )
    ev = repo.append_outbox_event(
        tid,
        subject_id="case-2",
        event_type="fdi.snapshot.frozen",
        correlation_id="corr-2",
        cloudevent={"id": "ce-2", "type": "fdi.snapshot.frozen"},
    )
    # DNS rebinds to AWS IMDS at delivery time -> non-retryable ApplicationError -> immediate DEAD_LETTER!
    events = StandardWebhookEventDeliveryAdapter(dns_resolver=lambda _h, _p: ["169.254.169.254"])
    acts = WebhookActivities(analyst_repo=repo, secrets=secrets, events=events)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        with ThreadPoolExecutor(max_workers=2) as pool:
            async with Worker(
                env.client,
                task_queue="fdi-wh-dlq",
                workflows=[WebhookDeliveryWorkflow],
                activities=[acts.deliver_webhook_activity, acts.mark_outbox_dead_letter_activity],
                activity_executor=pool,
            ):
                handle = await env.client.start_workflow(
                    WebhookDeliveryWorkflow.run,
                    WebhookDeliveryInput(tenant_id=tid, event_id=ev.event_id, subscription_id=sub.subscription_id),
                    id=f"fdi-wh-{ev.event_id}-{sub.subscription_id}",
                    task_queue="fdi-wh-dlq",
                )
                res = await handle.result()
                assert res.delivered is False and "WEBHOOK_SSRF_BLOCKED" in (res.error or "")
                saved_ev = repo.get_outbox_event(tid, ev.event_id)
                assert saved_ev is not None and saved_ev.delivery_status == "DEAD_LETTER" and saved_ev.attempts == 1

                history = await handle.fetch_history()
                await Replayer(workflows=[WebhookDeliveryWorkflow]).replay_workflow(history)


@pytest.mark.asyncio
async def test_webhook_secret_expiry_workflow_24h_timer_and_replays() -> None:
    repo = InMemoryAnalystTrustRepository()
    secrets = InMemorySecretStore()
    tid = "tenant-wh-exp"
    ref_old = secrets.put_secret("/fdi/mvp1/tenants/t/webhooks/v1", "whsec_old_123456")
    ref_new = secrets.put_secret("/fdi/mvp1/tenants/t/webhooks/v2", "whsec_new_654321")
    sub = repo.create_webhook(tid, target_url="https://hooks.bank.example/fdi", event_types=["*"], active_secret_ref=ref_old)
    rotated = repo.rotate_webhook_secret(tid, sub.subscription_id, new_secret_ref=ref_new)
    assert rotated.previous_secret_ref == ref_old

    events = StandardWebhookEventDeliveryAdapter(dns_resolver=lambda _h, _p: ["93.184.216.34"])
    acts = WebhookActivities(analyst_repo=repo, secrets=secrets, events=events)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        with ThreadPoolExecutor(max_workers=2) as pool:
            async with Worker(
                env.client,
                task_queue="fdi-wh-exp",
                workflows=[WebhookSecretExpiryWorkflow],
                activities=[acts.clear_previous_webhook_secret_activity],
                activity_executor=pool,
            ):
                handle = await env.client.start_workflow(
                    WebhookSecretExpiryWorkflow.run,
                    WebhookSecretExpiryInput(
                        tenant_id=tid,
                        subscription_id=sub.subscription_id,
                        previous_secret_ref=ref_old,
                        grace_hours=24,
                    ),
                    id=f"fdi-wh-expire-{sub.subscription_id}",
                    task_queue="fdi-wh-exp",
                )
                cleared = await handle.result()
                assert cleared is True
                after = repo.get_webhook(tid, sub.subscription_id)
                assert after is not None and after.previous_secret_ref is None and after.active_secret_ref == ref_new

                history = await handle.fetch_history()
                await Replayer(workflows=[WebhookSecretExpiryWorkflow]).replay_workflow(history)


def test_webhook_activities_edge_guards() -> None:
    repo = InMemoryAnalystTrustRepository()
    secrets = InMemorySecretStore()
    events = StandardWebhookEventDeliveryAdapter(dns_resolver=lambda _h, _p: ["93.184.216.34"])
    acts = WebhookActivities(analyst_repo=repo, secrets=secrets, events=events)
    tid = "tenant-edge"

    # Missing outbox event -> clean non-throwing failure result
    r_nf = acts.deliver_webhook_activity(WebhookDeliveryInput(tid, "missing-ev", "missing-sub"))
    assert r_nf.delivered is False and r_nf.error == "OUTBOX_EVENT_NOT_FOUND"
    acts.mark_outbox_dead_letter_activity(WebhookDeliveryInput(tid, "missing-ev", "missing-sub"), "err")

    # Inactive webhook subscription -> SUBSCRIPTION_INACTIVE
    sub = repo.create_webhook(tid, target_url="https://hooks.bank.example/fdi", event_types=["*"], active_secret_ref="r1")
    repo.deactivate_webhook(tid, sub.subscription_id)
    ev = repo.append_outbox_event(tid, subject_id="c1", event_type="fdi.test", correlation_id="c", cloudevent={"id": "1"})
    r_inact = acts.deliver_webhook_activity(WebhookDeliveryInput(tid, ev.event_id, sub.subscription_id))
    assert r_inact.delivered is False and r_inact.error == "SUBSCRIPTION_INACTIVE"
    assert timedelta(hours=24).total_seconds() == 86400

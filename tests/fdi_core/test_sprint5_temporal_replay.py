"""Deterministic Temporal Replayer Verification for all 4 Sprint 5 Governance Workflows."""

from __future__ import annotations

import asyncio
import inspect
import uuid
from concurrent.futures import ThreadPoolExecutor

from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from src.fdi_core.adapters.kie_dmn_adapter import (
    InMemoryDmnModelRepository,
    LocalReferenceDmnAdapter,
)
from src.fdi_core.adapters.memory_analyst_repo import InMemoryAnalystTrustRepository
from src.fdi_core.adapters.memory_case_repo import InMemoryCaseRuntimeRepository
from src.fdi_core.adapters.memory_governance_repo import InMemoryGovernanceRepository
from src.fdi_core.adapters.presigned_storage import InMemoryPresignedStorageAdapter
from src.fdi_core.ports.case_ports import PeriodFinancialState
from src.fdi_core.ports.memory_adapters import InMemoryTenantRepository
from src.fdi_core.workflows.governance_workflows import (
    ExitExportInput,
    ExitExportWorkflow,
    GoLiveWorkflowInput,
    GovernanceActivities,
    OnboardingGoLiveWorkflow,
    OverlayRecalcInput,
    OverlayRecalcWorkflow,
    PolicyRagIngestionInput,
    PolicyRagIngestionWorkflow,
)


def test_sprint5_governance_activities_are_sync_for_threadpool() -> None:
    for fn_name in (
        "parse_and_index_policy_rag_activity",
        "recalculate_policy_overlay_activity",
        "execute_go_live_probes_activity",
        "generate_exit_export_bundle_activity",
        "mark_governance_job_failed_activity",
    ):
        fn = getattr(GovernanceActivities, fn_name)
        assert not inspect.iscoroutinefunction(fn), f"{fn_name} must be sync def"


def test_sprint5_four_workflows_execute_and_replay_deterministically() -> None:
    async def _run() -> None:
        tenants = InMemoryTenantRepository()
        cases = InMemoryCaseRuntimeRepository()
        analyst = InMemoryAnalystTrustRepository(case_repo=cases)
        dmn_models = InMemoryDmnModelRepository()
        gov = InMemoryGovernanceRepository(dmn_models=dmn_models, cases=cases, analyst=analyst)
        storage = InMemoryPresignedStorageAdapter()

        tenant = tenants.create_tenant({
            "tenant_slug": "replay-bank",
            "legal_name": "Replay Bank N.V.",
            "country_code": "NL",
            "data_residency_mode": "SYNTHETIC_MVP",
        })
        tenants.save_storage_config(tenant.tenant_id, {"repository_name": "fdi-test-bucket", "base_prefix": "replay-bank/"})
        for role in ("PARSER", "LLM", "VLM", "EMBEDDING"):
            tenants.save_ai_endpoint(tenant.tenant_id, role, {"endpoint_url": "https://example.org", "model_id": "m"})
        tenants.save_defaults(tenant.tenant_id, {"primary_gaap": "DUTCH_GAAP"})

        cp = cases.create_counterparty(
            tenant.tenant_id,
            {"legal_name": "Replay BV", "country_code": "NL", "portfolio_id": "SME_NL"},
        )
        case = cases.create_case(
            tenant.tenant_id,
            {"counterparty_id": cp.counterparty_id, "portfolio_id": "SME_NL", "requested_periods": ["FY2025"]},
            created_by="spec-1",
        )
        cases.save_period_financials(
            tenant.tenant_id,
            case.case_id,
            [
                PeriodFinancialState(
                    period_label="FY2025",
                    scenario="ACTUAL",
                    currency="EUR",
                    scale="1",
                    extracted_fields={
                        "netResult": "120000",
                        "depreciation": "80000",
                        "interestExpense": "40000",
                        "ebitda": "350000",
                    },
                    field_bboxes={},
                    derived_fields={"grossDebt": "1200000"},
                    ratios={},
                    validation_report={"checks": []},
                    dmn_model_name="nl-bw2-sbr",
                    dmn_xml_sha256="a" * 64,
                )
            ],
        )
        gov.update_case_overlay_state(
            tenant.tenant_id,
            case.case_id,
            overlay_enabled=True,
            case_inputs={
                "postFinancingInterest": "50000",
                "postFinancingPrincipalRepayments": "100000",
                "otherAnnualObligations": "30000",
            },
        )
        pp = gov.create_policy_pack(
            tenant.tenant_id,
            pack_code="POL-NL",
            document_language="en",
            effective_from="2026-01-01",
            dmn_model_id=None,
            source_document_uris=[],
            created_by_actor_id="admin-1",
        )
        j_rag = cases.create_job(tenant.tenant_id, job_type="POLICY_RAG", case_id=None, document_id=None, temporal_workflow_id="wf-rag", correlation_id="c1", created_by="admin-1")
        j_ovl = cases.create_job(tenant.tenant_id, job_type="OVERLAY_RECALC", case_id=case.case_id, document_id=None, temporal_workflow_id="wf-ovl", correlation_id="c2", created_by="spec-1")
        j_ext = cases.create_job(tenant.tenant_id, job_type="EXIT_EXPORT", case_id=None, document_id=None, temporal_workflow_id="wf-ext", correlation_id="c3", created_by="admin-1")

        acts = GovernanceActivities(
            tenants=tenants,
            cases=cases,
            analyst=analyst,
            governance=gov,
            dmn_engine=LocalReferenceDmnAdapter(),
            presigned_storage=storage,
            bucket_resolver=lambda _tid: "fdi-test-bucket",
        )

        workflows = [
            PolicyRagIngestionWorkflow,
            OverlayRecalcWorkflow,
            OnboardingGoLiveWorkflow,
            ExitExportWorkflow,
        ]
        activities = [
            acts.parse_and_index_policy_rag_activity,
            acts.recalculate_policy_overlay_activity,
            acts.execute_go_live_probes_activity,
            acts.generate_exit_export_bundle_activity,
            acts.mark_governance_job_failed_activity,
        ]

        async with await WorkflowEnvironment.start_time_skipping() as env:
            with ThreadPoolExecutor(max_workers=4) as pool:
                async with Worker(
                    env.client,
                    task_queue="fdi-sprint5-replay-tq",
                    workflows=workflows,
                    activities=activities,
                    activity_executor=pool,
                ):
                    # 1. PolicyRagIngestionWorkflow
                    h1 = await env.client.start_workflow(
                        PolicyRagIngestionWorkflow.run,
                        PolicyRagIngestionInput(
                            tenant_id=tenant.tenant_id,
                            policy_pack_id=pp.policy_pack_id,
                            job_id=j_rag.job_id,
                            storage_object_key="replay-bank/policy.pdf",
                            file_name="Policy_v1.63.pdf",
                            document_language="en",
                            correlation_id="c1",
                            inline_text_pages=["Section 8.1 Banking Capacity Ratio BCR = (NW + AS_H + R_H - PO + C_H)/(R_N + AL_N + O)."],
                        ),
                        id=f"wf-rag-{uuid.uuid4()}",
                        task_queue="fdi-sprint5-replay-tq",
                    )
                    r1 = await h1.result()
                    assert r1.status == "COMPLETED" and r1.chunk_count >= 1
                    hist1 = await h1.fetch_history()

                    # 2. OverlayRecalcWorkflow
                    h2 = await env.client.start_workflow(
                        OverlayRecalcWorkflow.run,
                        OverlayRecalcInput(
                            tenant_id=tenant.tenant_id,
                            case_id=case.case_id,
                            job_id=j_ovl.job_id,
                            overlay_enabled=True,
                            policy_pack_id=pp.policy_pack_id,
                            correlation_id="c2",
                        ),
                        id=f"wf-ovl-{uuid.uuid4()}",
                        task_queue="fdi-sprint5-replay-tq",
                    )
                    r2 = await h2.result()
                    assert r2.status == "COMPLETED" and r2.ratios_saved == 6
                    hist2 = await h2.fetch_history()

                    # 3. OnboardingGoLiveWorkflow
                    h3 = await env.client.start_workflow(
                        OnboardingGoLiveWorkflow.run,
                        GoLiveWorkflowInput(
                            tenant_id=tenant.tenant_id,
                            tenant_slug=tenant.tenant_slug,
                            correlation_id="c3",
                        ),
                        id=f"wf-golive-{uuid.uuid4()}",
                        task_queue="fdi-sprint5-replay-tq",
                    )
                    r3 = await h3.result()
                    assert r3.status == "ACTIVE"
                    hist3 = await h3.fetch_history()

                    # 4. ExitExportWorkflow
                    h4 = await env.client.start_workflow(
                        ExitExportWorkflow.run,
                        ExitExportInput(
                            tenant_id=tenant.tenant_id,
                            tenant_slug=tenant.tenant_slug,
                            approval_id=str(uuid.uuid4()),
                            job_id=j_ext.job_id,
                            include_documents=True,
                            include_audit_chain=True,
                            correlation_id="c4",
                        ),
                        id=f"wf-ext-{uuid.uuid4()}",
                        task_queue="fdi-sprint5-replay-tq",
                    )
                    r4 = await h4.result()
                    assert r4.status == "COMPLETED" and len(r4.bundle_sha256) == 64
                    hist4 = await h4.fetch_history()

        replayer = Replayer(workflows=workflows)
        for hist in (hist1, hist2, hist3, hist4):
            await replayer.replay_workflow(hist)

    asyncio.run(_run())

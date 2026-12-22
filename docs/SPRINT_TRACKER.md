# Standalone FDI (`fdi_core`) — Live Sprint Tracker

> **Active Branch**: `fdi-core/development` *(Legacy `v1` frozen at `v1.0-baseline`)*
> **Playbook**: [`docs/SPRINT_PLAYBOOK.md`](SPRINT_PLAYBOOK.md)
> **Pre-Coding Gate**: Awaiting user review & sign-off on [`FDI_CORE_DATA_MODEL_DRAFT.md`](design/FDI_CORE_DATA_MODEL_DRAFT.md), [`FDI_CORE_API_CONTRACTS_DRAFT.md`](design/FDI_CORE_API_CONTRACTS_DRAFT.md), and [`TERRAFORM_AWS_MVP1_DRAFT.md`](design/TERRAFORM_AWS_MVP1_DRAFT.md).

| Sprint | Milestone | Target Scope | Branch | Status | Gate Type | Checkpoint Tag | Proof / Notes |
|---|---|---|---|---|---|---|---|
| **Sprint 0** | M0 | Key rotation, repo cleanup, Terraform AWS (`<= €25/mo`) & local Docker stack | `fdi-core/sprint-00-foundation` | **READY (Pending Review Sign-Off)** | Minor | `sprint-00-done` | CI secret gate (`m0-security-gate.yml`) & rotation runbook pushed (`5904de6`). Awaiting user key rotation + Terraform draft sign-off. |
| **Sprint 1** | M1A | `fdi_core` Alembic `0001` (`FORCE RLS` + WORM), Keycloak/OPA 4-Role RBAC & 6-Tab Onboarding APIs | `fdi-core/sprint-01-onboarding` | `PENDING` | Minor | `sprint-01-done` | Blocked until Data Model & API Contracts drafts approved. |
| **Sprint 2** | M1B | Unified Apache KIE DMN 1.5 Neutral Health Engine (`neutral-health-ifrs.dmn`) + locked `C-01..C-14` | `fdi-core/sprint-02-dmn-neutral` | `PENDING` | Minor | `sprint-02-done` | 100% Golden Vector parity gate. |
| **Sprint 3** | M1C | 4-Endpoint HTTPS AI Plane (`PARSER/LLM/VLM/EMBEDDING`), manual `/warmup`, 7 cold-start controls & Temporal Ingestion | `fdi-core/sprint-03-ai-ingestion` | `PENDING` | **Major** | `sprint-03-done` | Includes Temporal replay + cold-start single-flight tests. |
| **Sprint 4** | M1D–M2A | Row Remap/Split, Conflict Cards, Carry-Over, 5-W Override Lock, Verified Snapshots & CloudEvents | `fdi-core/sprint-04-analyst-trust` | `PENDING` | Minor | `sprint-04-done` | Includes WORM hash-chain & SSRF block tests. |
| **Sprint 5** | M2B | Policy Overlay DMN toggle, Policy RAG (`BGE-M3`), Prompt Registry, 4-Eyes Inbox & SBOM/KPI APIs | `fdi-core/sprint-05-governance` | `PENDING` | **Major** | `sprint-05-done` | Includes OPA + DB `maker != checker` SoD tests. |
| **Sprint 6** | M3A | React 19 FDI Studio UI (PDF.js BBoxes, `@kie-tools/dmn-editor`, 4-Role Workspaces) | `fdi-core/sprint-06-studio-ui` | `PENDING` | Minor | `sprint-06-done` | OpenAPI TypeScript codegen + 4-role UI walkthrough. |
| **Sprint 7** | M3B | ARM64 `t4g.medium` AWS Deploy, S3 Restore Drill, Load Test, SBOM/Trivy & Demo Gate | `fdi-core/sprint-07-demo-gate` | `PENDING` | **Major** | `mvp1-demo-ready` | Final MVP-1 bank-demo certification (`<= €25/mo`). |

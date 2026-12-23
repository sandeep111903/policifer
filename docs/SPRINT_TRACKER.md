# Standalone FDI (`fdi_core`) — Live Sprint Tracker

> **Active Branch**: `fdi-core/development` *(Legacy `v1` frozen at `v1.0-baseline`)*
> **Commit Rule**: All edits stay local until explicit user go-ahead to commit/push.
> **Playbook & UI Standard**: [`docs/SPRINT_PLAYBOOK.md`](SPRINT_PLAYBOOK.md) · [`docs/UI_DESIGN_SYSTEM.md`](UI_DESIGN_SYSTEM.md)
> **Pre-Dev Panel Review**: [`FDI_CORE_PRE_DEV_REVIEW.md`](file:///C:/Users/sande/.gemini/antigravity/brain/ea1a7970-f530-40fe-8f94-79d540bfe715/FDI_CORE_PRE_DEV_REVIEW.md) *(All 12 rectifications + 8 decisions locked)*

| Sprint | Milestone | Target Scope | Branch | Status | Gate Type | Checkpoint Tag | Proof / Notes |
|---|---|---|---|---|---|---|---|
| **Sprint 0** | M0 | Security hygiene, Terraform AWS MVP-1 (`<= €25/mo`), local Docker stack, ARM64 Kogito DMN scaffold | `fdi-core/sprint-00-foundation` | **DONE** | Minor | `sprint-00-done` | **Closed 2026-12-23**: 46 MVP-1 + 4 bootstrap AWS resources verified (`eu-central-1`, `i-0d9e40c8b116334aa` `t4g.medium` ARM64 Online via SSM); 7/7 live infra tests passed (incl. IAM negative `DenyDeleteBucket` & zero drift); 16.4 MB `ragdb` backup archived; legacy instances terminated; IAM `fdi-mvp1-deployer` active; 5-container core stack deployed via SSM. |
| **Sprint 1** | M1A | `fdi_core` Alembic `0001` (composite FKs, `FORCE RLS`, hardened WORM), `/fdi-platform/v1`, subdomain Auth & 6-Tab Onboarding | `fdi-core/sprint-01-onboarding` | **IN_PROGRESS** | Minor | `sprint-01-done` | Core cloud runtime bootstrapped on `i-0d9e40c8b116334aa`; next: Alembic `0001` + `/fdi-core/v1` & `/fdi-platform/v1` APIs. |
| **Sprint 2** | M1B | Golden Test Vectors + ARM64 Kogito/Quarkus Apache KIE DMN 1.5 Neutral Health Engine + locked `C-01..C-14` | `fdi-core/sprint-02-dmn-neutral` | `PENDING` | Minor | `sprint-02-done` | 100% Golden Vector parity gate. |
| **Sprint 3** | M1C | 4-Endpoint HTTPS AI Plane (`PARSER/LLM/VLM/EMBEDDING`), Presigned S3 POST, manual `/warmup`, 7 cold-start controls & Temporal Ingestion | `fdi-core/sprint-03-ai-ingestion` | `PENDING` | **Major** | `sprint-03-done` | Temporal replay + large PDF upload + cold-start tests. |
| **Sprint 4** | M1D–M2A | Row Remap/Split, Conflict Cards, Peer-FS Overrides/Waivers, Carry-Over, Verified Snapshots & Standard Webhooks | `fdi-core/sprint-04-analyst-trust` | `PENDING` | Minor | `sprint-04-done` | `If-Match` concurrency + peer-FS SoD + WORM chain + SSRF tests. |
| **Sprint 5** | M2B | Async Policy Overlay DMN toggle, Multilingual Policy RAG (`BGE-M3`), Prompt Registry, CRO Governance Inbox & SBOM/Audit APIs | `fdi-core/sprint-05-governance` | `PENDING` | **Major** | `sprint-05-done` | Mutually exclusive ADMIN/CRO SoD + async overlay + replay tests. |
| **Sprint 6** | M3A | BFF + React 19 **FDI Studio** & **FDI Control Center** UI (**WCAG 2.2 AA / EN 301 549**, PDF.js BBoxes, `@kie-tools/dmn-editor`) | `fdi-core/sprint-06-studio-ui` | `PENDING` | Minor | `sprint-06-done` | Zero Critical/Serious `axe-core` WCAG 2.2 AA violations. |
| **Sprint 7** | M3B | ARM64 `t4g.medium` AWS Deploy, 21:40 Backup/Restore Drill, Load Test, SBOM/Trivy & Demo Gate | `fdi-core/sprint-07-demo-gate` | `PENDING` | **Major** | `mvp1-demo-ready` | Final MVP-1 certification (`<= €25/mo`). |

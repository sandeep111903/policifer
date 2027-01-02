# Standalone FDI (`fdi_core`) — Sprint Development Playbook & 8-Sprint Breakdown

> **Status**: **LOCKED OPERATING MODEL (Revised Post-Panel Review — Sprint 0 Active)**
> **Development Branch**: `fdi-core/development` *(Legacy `v1` frozen on `origin/main` @ tag `v1.0-baseline`)*
> **Commit Governance**: **No automatic Git commits or pushes** — all changes remain local until explicit user go-ahead.
> **UI Standard (Mandatory Across All UI Work)**: Every screen in **FDI Studio** and **FDI Control Center** must adhere to [`docs/UI_DESIGN_SYSTEM.md`](UI_DESIGN_SYSTEM.md) (**WCAG 2.2 AA**, **EN 301 549**, **European Accessibility Act**, UK Public Sector Accessibility Regulations, zero-clutter institutional European banking layout).
> **Live Tracker**: [`docs/SPRINT_TRACKER.md`](SPRINT_TRACKER.md)

---

## 1. The 6-Step Repeatable Sprint Loop (Mandatory for Every Sprint)

1. **Step 1 — Sprint Kickoff & Spec Lock**: Confirm Sprint Goal, tickets, and schema/API touchpoints; branch off `fdi-core/development` (e.g., `fdi-core/sprint-00-foundation`).
2. **Step 2 — Contract-First Build Order**: Alembic migration → Pydantic v2 DTOs & `contracts/openapi-fdi-core.yaml` (`/fdi-core/v1/...` + `/fdi-platform/v1/...`) → Hexagonal Port Protocol → Adapter / Apache KIE DMN model → FastAPI route / Temporal workflow → Accessible UI screen (`UI_DESIGN_SYSTEM.md`).
3. **Step 3 — Automated Exit Gate (Definition of Done)**:
   - **Mandatory Local Pre-Push Compilation Gate (`INC-23`)**: Run `python scripts/fdi_core/pre_push_check.py` before every commit/push — runs Ruff across `src/`, `tests/`, `scripts/`, `db/alembic/versions/`, Mypy across `src/fdi_core` **and** `*_live_integration.py`, full `pytest tests/fdi_core/` **without `--ignore`** (always executing `tests/fdi_core/test_static_guards.py` for `INC-20`/`INC-21`/`INC-23` + OPA parity), and OpenAPI contract export.
   - **Minor / Every Sprint Gate**: `pytest` unit tests (`>= 85%` CI floor / `>= 90%` target on `src/fdi_core/`), Apache KIE DMN unit & Golden-Vector tests, OPA `opa test`, `oasdiff` contract diff, `ruff`, `mypy`, `gitleaks`, license guardrail check, `terraform validate` (when infra touched), and **ARM64 (`linux/arm64`) Docker build check**.
   - **Major / Milestone-End Gate** *(Sprints 3, 5, 7)*: Golden Filing E2E regression, **Temporal workflow replay tests**, cross-tenant **`FORCE RLS` + composite-FK negative tests**, `axe-core` WCAG 2.2 AA UI checks (Sprint 6–7), load/stress tests, and PostgreSQL S3 restore drill (Sprint 7).
4. **Step 4 — External Review Counter-Verification, Sprint Proof Report & Human Sign-Off**:
   - Whenever an independent external validation agent writes a sprint review into **`docs/reviews/`**, **never accept its findings blindly** — independently audit every claim against the live codebase, CI workflows, Product Plan, Blueprint, Playbook, and locked user decisions first; classify each finding (Confirmed Real Gap + root cause / Partially Valid / Spec Conflict or Approved Deferral / False Positive) and present the counter-audit before changing any code.
   - Present commands run, test pass counts, demo proof, and diff summary → **user approves before any commit/merge/push**.
5. **Step 5 — Lock, Tag & Push (Only on User Go-Ahead)**: Merge into `fdi-core/development`, tag checkpoint (`sprint-00-done`, ...), update `docs/SPRINT_TRACKER.md` + `docs/RESEARCH_AND_MEMORY_LOG.md`, and push.
6. **Step 6 — Short Retro & Pull Next Sprint**: Capture lessons learned (`/learn` or `GEMINI.md`), then open next sprint branch.

---

## 2. Detailed 8-Sprint MVP-1 Implementation Breakdown (Milestone 0 → Milestone 3)

### Sprint 0 — Security Hygiene, AWS Terraform Foundation & Local Stack *(Milestone 0 — ACTIVE)*
- **Goal**: Clean secret-free repo, cost-trap-free AWS Terraform MVP-1 (`<= €25/mo`), working local Docker Compose stack, and custom ARM64 Kogito/Quarkus DMN container scaffold.
- **Deliverables**:
  1. Replace AWS root CLI keys with least-privilege IAM user/profile; rotate 6 locally exposed credentials (`M0_CREDENTIAL_ROTATION_AND_CLEANUP.md`); sunset legacy `policifer-postgres` (`t3.micro` in `eu-north-1`) after confirming v1 data disposition; switch main local repo to `fdi-core/development` and purge stale `master` + `github-backup/policifer`.
  2. Build `infra/terraform/bootstrap/` + `infra/terraform/mvp1/`: public subnet only (NO NAT GW, NO SSM interface endpoints), free S3 Gateway endpoint, `t4g.medium` (`cpu_credits="standard"`, IMDSv2 hop limit `2`, 2 GB swap + `vm.swappiness=10` + `earlyoom`), EventBridge `21:40` SSM `pg_dump` → `22:00` stop + `23:00` DLM snapshots (keep 3), Cloudflare DNS boot updater (no Elastic IP), S3 Object Lock Governance (per-object anchors only), SSM Parameter Store SecureString (free), `$20` warning / `$27` cap AWS Budgets + Cost Anomaly Detection.
  3. Stand up local `docker-compose.fdi-core.yml`: Postgres 16 (`pgvector`, split roles `fdi_owner` / `fdi_migrator` / `fdi_app_rw` / `fdi_onboarding` / `fdi_maintenance`), **Temporal dev server on SQLite** (`~200 MB` RAM), **Keycloak `--optimized`** (`KC_CACHE=local`, capped heap), OPA (4-role + SoD starter Rego), Caddy, and custom ARM64 Kogito/Quarkus DMN service scaffold.
  4. Add `.github/workflows/minor-gate.yml` + `.gitattributes` (`*.sh eol=lf`).
- **Exit Proof**: `terraform validate` clean, `docker compose config` & containers healthy, `opa test` green, `gitleaks` CI green, AWS Budget SNS alert verified.

### Sprint 1 — `fdi_core` Alembic `0001`, Platform Control Plane, Auth & 6-Tab Onboarding *(Milestone 1A)*
- **Goal**: Lock hardened `fdi_core` schema (`0001`), platform control plane (`/fdi-platform/v1`), subdomain Keycloak/OPA auth, and 6-Tab Onboarding APIs.
- **Deliverables**:
  1. Alembic `0001_create_fdi_core_schema.py`: all confirmed `fdi_core` tables + `fdi_platform` read-only reference tables, composite tenant FKs (`(tenant_id, id)`), pooled-safe `FORCE RLS` (`NULLIF(current_setting(...),'')::uuid`), `tenants` revoked + `resolve_tenant(slug)`, hardened WORM (`BEFORE TRUNCATE`, `ENABLE ALWAYS`, NOLOGIN `fdi_owner`, serialized `chain_seq` + advisory lock + `audit_anchors` + `snapshot_anchors`), `row_version`, `entity_type = 'CORPORATE'`, `checker_actor_id <> maker_actor_id`, partial unique `ACTIVE` indexes, and `default_language`/`supported_languages[]`.
  2. FastAPI `/fdi-core/v1` + `/fdi-platform/v1` scaffold (`src/fdi_core/`): subdomain-based tenant/realm JWKS pinning (`iss`, `aud`, `azp`, RS256/ES256, `<= 5m` access token, BFF cookie support, step-up MFA `acr`), `INTEGRATION_CLIENT` machine auth, OPA DB-loaded `portfolio_id` + mutually exclusive `ADMIN`/`CREDIT_RISK_OFFICER`, scoped `(tenant, principal, endpoint)` idempotency (never caching `5xx`), `If-Match` optimistic concurrency, RFC 9457 errors, cursor pagination, and auto-exported `contracts/openapi-fdi-core.yaml` + `oasdiff`.
  3. Platform tenant creation (`PLATFORM_OPERATOR` + one-time first-Admin invite) + **FDI Control Center** Tabs 2–6 (`StoragePort`, write-only secret endpoints, 4 AI endpoints, GAAP/language seeding, Tab 6 Go-Live Gate).
- **Exit Proof**: Cross-tenant composite-FK & `FORCE RLS` negative tests pass; WORM `TRUNCATE/UPDATE/DELETE` & concurrent hash-chain tests pass; Onboarding + `/fdi-platform/v1` tests pass; `oasdiff` green.

### Sprint 2 — Unified Apache KIE DMN 1.5 Neutral Health Engine & Golden Vectors *(Milestone 1B)*
- **Goal**: Freeze v1 Golden Test Vectors, build the ARM64 Kogito/Quarkus DMN 1.5 service, and ship `neutral-health-ifrs.dmn` + locked `C-01..C-14`.
- **Deliverables**:
  1. Extract and freeze reference **Golden Test Vectors** (15–30 edge-case filings/vectors) from legacy v1 + synthetic test sets before porting.
  2. Build multi-arch ARM64/AMD64 Kogito/Quarkus Apache KIE DMN 1.5 REST service (`-Xmx256m`) loading `neutral-health-ifrs.dmn` (11 derived fields + 21 universal health ratios in FEEL `BigDecimal`).
  3. Wire `DecisionAndFormulaPort` + reused locked `C-01..C-14` (`checks.py`) + Neutral DMN read/draft/dry-run APIs.
- **Exit Proof**: **100% Golden Test-Vector parity** on all 11 derived fields & 21 ratios; ARM64 Kogito image passes DMN unit suite under 300 MB RSS.

### Sprint 3 — 4-Endpoint HTTPS AI Plane, Presigned S3 & Temporal Ingestion *(Milestone 1C — Major Gate)*
- **Goal**: Connect all 4 configurable Modal HTTPS endpoints (`PARSER`/Docling, `LLM`, `VLM` `Qwen2.5-VL-7B/32B`, `EMBEDDING`/`BAAI/bge-m3`), ship Direct-to-S3 Presigned POST uploads, 7 cold-start controls, and E2E ingestion.
- **Deliverables**:
  1. Configurable HTTPS adapters (`DocumentParserPort` incl. Modal Docling wrapper + chunked large-PDF parsing, `LLMProviderPort`, `VLMProviderPort`, `EmbeddingProviderPort` — zero `modal` SDK in AWS).
  2. 2-Step **Direct-to-S3 Presigned POST** upload + confirm (`<= 250 MB` policies / `<= 100 MB` filings), manual `/warmup` (`202 Accepted`), single-flight lock, `POST /jobs/{id}/retry`, failed-document SHA reuse, and Temporal `WARMING_UP` pause/retry.
  3. Corporate Counterparties, Cases, Temporal `DocumentIngestionWorkflow`, multi-period `financial_states`, exact-KNN case search (`BGE-M3` + FTS), and `GET /financials`.
- **Exit Proof (Major Gate)**: Cold-start & single-flight tests pass; **Temporal workflow replay test** passes; large PDF presigned upload test passes; synthetic filing (`HC-TD-0008`) ingested E2E.

### Sprint 4 — Analyst Trust Loop, Peer Overrides, Carry-Over & CloudEvents *(Milestone 1D–2A)*
- **Goal**: Ship Financial Specialist row control, Conflict Cards, **peer Financial Specialist** 4-eyes approval for material overrides & Tier-1 waivers, Carry-Over, Verified Snapshots, and Standard Webhooks.
- **Deliverables**:
  1. Row viewer + `POST /rows/remap` (Map/Split sum=100%/Combine/Exclude + `DRAFT` synonym proposal), Conflict Cards, 5-W Override Lock with `If-Match` concurrency + **peer `FINANCIAL_SPECIALIST`** approval routing (`actor != maker`, same portfolio) for every Tier-1 waiver (`C-01, C-03, C-04, C-05, C-08, C-10, C-12`), any failed Tier-1 or BCR input edit, and any change exceeding the tenant's **configurable materiality threshold (default `5%`)** [locked 2026-12-30; **Sprint 4/4.5 run on a fixed `5%` platform default — tenant configurability via the governed Policy Overlay DMN moves to Sprint 5**, decided 2026-12-30].
  2. Counterparty Carry-Over (`/carry-over/preview` & `/apply`), `GET/PATCH /missing-documents`, and presigned PDF.js viewer URL.
  3. Verified Snapshot Freeze (`POST /snapshots/freeze` pinning `case_version`, writing S3 Object Lock anchor first in **GOVERNANCE mode / 1-year retention** for MVP [locked 2026-12-30; full retention/destruction policy deferred post-MVP] + `snapshot_anchors`), JSON/XLSX export, **`INTEGRATION_CLIENT` machine auth (`private_key_jwt` RFC 7523 for MVP, tokens issued by the per-tenant Keycloak realm via `client_credentials` — FDI holds no sign-in state [moved to Keycloak 2026-12-30]; mTLS post-MVP)** [locked 2026-12-30], and `EventDeliveryPort` (DNS-pinned SSRF-safe Standard Webhooks + dual-secret rotation + delivery log/DLQ redeliver).
- **Exit Proof**: Concurrent `If-Match` conflict test (`412`), peer-FS SoD test, WORM chain integrity test, 3-year carry-over test, and SSRF-block webhook test pass.

### Sprint 4.5 — Analyst-Trust Hardening & Honest Major Gate *(Milestone 2A-H — Major Gate)*
- **Goal**: Close every Sprint 4 gap from the 2026-12-30 plan validation (`B1–B4`, `H1–H9`, `D1–D5`) and re-evaluation (`A1–A4`, `R1–R7`, 7 missing audit findings) with **zero DDL**, verified on a **real Postgres 16** and a **real Keycloak 26** (`INC-22`). Branch `fdi-core/sprint-04.5-hardening` (stacked on `fdi-core/sprint-04-analyst-trust`; one PR for both into `fdi-core/development`).
- **Deliverables**:
  1. **Identity & auth**: bank systems as per-tenant Keycloak confidential clients (`client_credentials` + `private_key_jwt`, **PEM-only for MVP**, protocol-mapper update on key rotation, list/disable route, MFA + WORM audit) *[B1/B2 — coded]*; balanced step-up MFA only on credential/egress mutations and binding transitions, mirrored in OPA *[H7]*; uniform `404` on object-level denies (`403` stays for role denies); Keycloak active-user check on `/decide` & `/freeze`; enforce `fdi_scopes` for `INTEGRATION_CLIENT`.
  2. **Analyst-trust integrity**: peer-FS approval on remap & conflict resolve *[B3 — coded]*; persisted provenance + override locks + re-extraction protection *[B4]*; field-level stale-approval check per type → request `EXPIRED` + `409 STALE_APPROVAL` with refresh metadata *[H1/R1]*; atomic decide (`409 ALREADY_DECIDED`) *[H2]*; one `PENDING` approval per cell; waivers bound to residual; edits to fields feeding `WAIVED` checks need peer approval; real `fin_table_rows.id` lineage + clean `EXCLUDE` *[H8/R6]*; Conflict Cards auto-created in ingestion *[A4]*; synonym `DRAFT` inserted in `canonical_fields` (`SYNONYM_PROMOTE` decide returns `409` until Sprint 5) *[A2]*; remove `PUT /admin/materiality-policy`, fixed `5%` platform default + read-only `GET` *[H4/A1]*; BCR constant list extended to the `Policy_v1.63` inputs present in the v2 dictionary.
  3. **Transactions & events**: Postgres ACID unit-of-work + transactional outbox with bounded `40001`/`40P01` retry *[H3]*; Temporal webhook relay (one workflow per event × subscription, exponential backoff, DLQ) over an IP-pinned transport *[H5/H6/R2]*; webhook secret path keyed by `subscription_id` + 24 h Temporal grace timer *[R3]*; snapshot freeze row lock, serialized versioning (`409` on race), `cases.status='FROZEN'`, `prev_snapshot_sha256`, and an `audit_anchors` S3 anchor at every freeze; `verify_audit_chain` recomputes hashes.
  4. **Contract & hygiene**: D3 route/event alignment (+ carry-over event added to catalog, `fdi.approval.requested`, `fdi.override.applied`, per-subject `sequence`), `x-fdi-permission` on all routes, `extra="forbid"`, `Idempotency-Key` on every mutating route with replay checked before `If-Match`, carry-over portfolio walls, `validation_results` waiver columns, real `target_entity_id`, actual `who_role`/`checker_role`, low-severity polish; **`SYNTHETIC_MVP`-only allowlist guard** at tenant creation and Tab 6 activation until WORM encryption ships *[H9/R4]*.
  5. **Standing CI integration gate**: GitHub Actions `pgvector/pgvector:pg16` service (Alembic `0001`/`0002`, runs as `fdi_app_rw`) + Keycloak 26 container test for bank-client provisioning and token verification *[INC-22]*.
- **Exit Proof (Major Gate)**: `ruff`/`mypy`/`pytest` (`>= 85%` CI floor, `>= 90%` Sprint 4.5 target), OPA, `oasdiff` (`0` breaking vs `development`), ARM64 builds; standing CI real-Postgres suite (`pgvector:pg16` as `fdi_app_rw`: WORM chain, `FORCE RLS` negatives, provenance/lock persisted, re-extraction skips locked cells, single-transaction rollback, concurrent decide `409`, stale approval → `EXPIRED`); Keycloak 26 container provisioning + `private_key_jwt` token + key-rotation mapper update + disable + active-user test; Temporal `Replayer` for the webhook relay & 24h secret expiry timer; delivery-time DNS-rebinding and webhook-route MFA negatives. *(Live AWS EC2 run intentionally skipped for Sprint 4.5 to save cloud spend; comprehensive live AWS check runs after Sprint 5.)*

### Sprint 5 — Governance, Async Policy Overlay DMN, Policy RAG & 4-Eyes Inbox *(Milestone 2B — Major Gate)*
- **Goal**: Enable async Policy Overlay `.dmn` toggle, multilingual Policy RAG onboarding (`BAAI/bge-m3` + pgvector iterative scan), Prompt Registry, **Credit Risk Officer** 4-Eyes Governance Inbox, and Security/SBOM & Auditor Export APIs.
- **Deliverables**:
  1. **Async `PATCH /fdi-core/v1/cases/{id}/overlay`** (`202 Accepted` + `OVERLAY_RECALC` job) + Policy Overlay `.dmn` (BCR, thresholds, `EXEMPT_IF`, UWC clauses) + post-onboarding Policy Pack APIs + multilingual Tab 5 Policy RAG (`document_language`, chunked 150-page parse).
  2. Immutable DB Prompt Registry (`/admin/prompts/*`), `CONFIG_CHANGE` 4-eyes approval for post-go-live Storage/AI/Webhook edits, and **Credit Risk Officer** Governance Inbox (`DMN`, `Policy Pack`, `Prompt`, `Synonym`, `Config Change`).
  3. Security/SBOM Vulnerability API (Dependency-Track), KPI API, `GET /audit/export` (audited), and DORA Exit Export workflow.
  4. **Jurisdiction Baseline Packs (Phase 2; Phase 1 docs land at Sprint 4 kickoff)**:
     - **Clause-by-clause Regulatory-to-DMN Translation (`docs/design/REGULATORY_TO_DMN_MAPPING.md`)**: Formal mapping of EU-Endorsed IFRS / IFRS 18 / FINREP, EBA/GL/2020/06, IAASB ISA 570, Dutch Book 2 BW + SBR, UK FRS 102, and German HGB §267 rules into DMN decision tables & synonym packs before authoring the NL/UK/DE `.dmn` files.
     - Alembic `0003_baseline_pack_columns` adding structured `country_code`, `primary_gaap`, `effective_from`/`effective_to`, `source_references` (EUR-Lex/EBA/national-law URLs) and `release_tag` to `fdi_platform.default_dmn_templates` (structured columns approved 2026-12-30; revision ID `<= 32` chars per `INC-20`).
     - Onboarding resolves the tenant's pack from Tab 1 `country_code` + Tab 4 `primary_gaap`; curated packs `NL_BW2_SBR`, `UK_FRS102`, `DE_HGB` added beside `neutral-health-ifrs`, each Golden-Vector tested and shipped as a versioned platform release.
     - Baseline-pack APIs: list/view available packs, clone into tenant `DRAFT`, show active pack + lineage, and upgrade to a newer release (all edits via Admin → CRO four-eyes; `C-01..C-14` locked).
     - **Configurable Benchmark Test Cases**: Tab 4 captures target borrower segments & dry-run tolerance to auto-assign matching Golden Test Vectors alongside `(country_code, primary_gaap)`; DMN Studio lets Admins add custom reference company profiles, generate **LLM-synthesized zero-PII candidate profiles** (strictly validated through locked `C-01..C-14` accounting checks + deterministic KIE DMN math before pinning), or pin frozen **Verified Snapshots** for Champion-vs-Challenger back-testing on every draft/upgrade dry-run.
     - **Decided 2026-12-30**: country-pack build order **NL → UK → DE**; migration `0003` also records the **baseline pack version** each tenant copy was cloned from (source-template lineage on `fdi_core.dmn_models`).
     - **Decide at Sprint 5 kickoff**: tenant adoption of new pack releases (recommended: "upgrade available" + diff + CRO approval, tenant edits re-applied and conflicts flagged).
  5. **Carried forward from Sprint 4 / 4.5 (tracked 2026-12-30)**:
     - **Tenant-configurable peer-review materiality threshold** as a governed rule in the tenant **Policy Overlay DMN** (`DRAFT` → Golden-Vector dry-run → Admin → CRO). FDI reads it at override time and fails closed (treats the change as material) if the DMN is unavailable. Until then: fixed `5%` platform default.
     - **BCR-sensitive field list** sourced from the Policy Overlay DMN / versioned registry (incl. `Policy_v1.63` `R_N`, `AL_N`, `O`, `PO`) instead of the Sprint 4.5 constant list.
     - **`SYNONYM_PROMOTE` Governance Inbox effect**: CRO approval promotes the `canonical_fields` `DRAFT` to a new `ACTIVE` version (replaces the Sprint 4.5 `409`).
     - **Bank-client `jwks_url` key source** with resolve-all-IPs SSRF validation (Sprint 4.5 is PEM-only).
     - **`CONFIG_CHANGE` 4-eyes** must also cover post-go-live webhook subscriptions and bank-client (`INTEGRATION_CLIENT`) changes.
- **Exit Proof (Major Gate)**: Mutually exclusive `ADMIN`/`CRO` & `maker != checker` OPA+DB tests pass; async overlay toggle & BCR exemption tests pass; Prompt rollback & Temporal replay tests pass.

### Sprint 5.5 — Governance Integrity & Honest Gate *(Milestone 2B-H — Major Gate, Closes Sprint 5)*
- **Goal**: Close all confirmed Sprint 5 governance bugs, spec-aligned neutral reference bands, missing build-plan items, and unlabelled stubs identified in the independent counter-audit ([`docs/reviews/SPRINT_5_SA_VALIDATION_COUNTER_AUDIT.md`](reviews/SPRINT_5_SA_VALIDATION_COUNTER_AUDIT.md)) before merging and tagging `sprint-05-done`.
- **Deliverables**:
  1. **Alembic `0004_neutral_ref_bands` & `0003` Hardening (`G-06`, `G-19`, `G-22`)**: Update `case_ratios.chk_cr_verdict` CHECK to neutral reference bands (`NONE | WITHIN_REFERENCE | ADVISORY_REFERENCE | OUTSIDE_REFERENCE | NOT_APPLICABLE_EXEMPT | POLICY_UNDEFINED`), add `prompt_registry` DB immutability trigger, change `0003` to `ON CONFLICT DO NOTHING`, add `BCR_PROJECTED` (`G-11`), and add CI static principle linter banning `PASS`/`BREACH` in overlay outputs.
  2. **P0 Governance Integrity & Snapshot Reproducibility (`G-07`, `G-08`, `G-13`)**: Guard `/policy-packs/{id}/confirm` to `DRAFT`-only (`409 POLICY_PACK_IMMUTABLE`); enforce `pp.status = 'ACTIVE'` in overlay resolution (`409 POLICY_PACK_NOT_ACTIVE`); pin active `policy_pack_id` at `POST /cases` creation & remove Specialist policy shopping; WORM-audit overlay & `case_inputs` changes; persist `policy_pack_id`, overlay DMN SHA, and source doc SHA list in `verified_snapshots`.
  3. **P1 Governance Completeness & RBAC (`G-14`, `G-16`, `G-17`, `G-19`, `G-22`, `G-24`)**: Gate post-go-live Webhooks (`POST`/`rotate-secret`) and Machine Clients (`POST`) behind `CONFIG_CHANGE` 4-eyes; SSRF-validate generic `/admin/config-changes` & require `role` on `AI_ENDPOINT`; grant `AUDITOR` `snapshot:read` + `policy_pack:read`; re-tier `C-13`/`C-14` to `TIER2_WARNING` and freeze `CHECK_SEVERITY`; preserve non-conflicting tenant edits + enforce dry-run gate on `/baseline-packs/upgrade`; tighten import-time fail-fast; sync Blueprint & Product Plan docs.
  4. **Honesty Pass (`G-15`, `G-20`, `G-21`)**: Label hash fallback embeddings `STUB_HASH_EMBEDDING_1024D`; verify S3 SHA on `/policy-packs/{id}/confirm` & mark `POLICY_RAG` `FAILED` (never placeholder `COMPLETED`) on zero parsed pages; label deterministic synthetic profiles `DETERMINISTIC_SYNTHETIC`; add explicit `source_mode="STATIC_BASELINE"` / `scanner_connected=false` on `/security/*`; return honest `dek_crypto_shredded=false` (`PENDING_SPRINT7_TENANT_DEK`) on `/offboard`.
- **Exit Proof**: `pre_push_check.py` 100% green (`>= 90%` coverage), standing real Postgres 16 + Alembic `0001→0004` + Keycloak 26 CI green with new negative tests (`ACTIVE` pack confirm `409`, `DRAFT` overlay `409`, snapshot reproducibility, prompt immutability trigger) → PR #3 → merge & tag `sprint-05-done`.

### Sprint 5.6 — "Real Numbers" Extraction Core *(Milestone 2C — Major Gate, Before UI)*
- **Goal**: Make messy European PDF-to-numbers extraction real through production adapters before building Sprint 6 UI (`G-01`, `G-02`, `G-03`, `G-04`, `G-09`, `G-17` residual line, `G-18` DNS/zero-retention, `PG-2`).
- **Deliverables**:
  1. Port `origin/main:src/fin/extraction/` (`table_extractor.py`, `scale_period.py`, `detect.py`, `page_finder.py`) behind `DocumentParserPort`, deploy live Modal Docling `/parse` HTTPS wrapper with real cell bboxes, and wire `HttpsVlmGateway` for scanned pages (`has_text_layer == false`).
  2. Apply `scale` multipliers, NL/EN number normalization (`1.234,50`, brackets), fiscal-year-end & `periodDays` detection, chronological prior-period linking, and per-statement `UNMAPPED_RESIDUAL` reconciliation.
  3. Port deterministic `synonym_pack` pre-matcher → LLM fallback → strict canonical `field_id` validation → persist cell confidence into `<0.70 / 0.70–0.89 / >=0.90` 3-tier queue & block freeze on `<0.70` required fields.
  4. Consult & apply Alembic `0005` adding `doc_class` and `assurance_tier` (`1..5`) on `documents`; implement 5-tier assurance precedence (clean upgrade, Conflict Card, Higher-Trust Source prompt); add resolve-all-IPs DNS check & zero-retention attestation on AI endpoints (`G-18`).
- **Exit Proof (Major Gate)**: ≥3 real public-domain NL/UK annual reports + HC-TD synthetic filings processed end-to-end through production adapters (no verifier doubles), achieving 100% deterministic C-check/derived accuracy, ≥95% field recall, and 0 scale errors.

### Sprint 5.7 — Single DMN Engine CI Parity & Formula Governance *(Milestone 2D — Major Gate, Before UI)*
- **Goal**: Enforce a single shared Apache KIE DMN 1.5 engine in CI and ship Formula Studio & declarative policy rule governance (`G-05`, `G-10` backend, `G-11` declarative rules, `G-12` MVP metadata/diff, `G-19` jurisdiction golden vectors).
- **Deliverables**:
  1. Standing GitHub Actions `kie-dmn-parity` job booting `infra/dmn-service` and verifying **all 5 `.dmn` packs** against Golden Vectors (IFRS + new NL/UK/DE + Policy Overlay vectors, incl. `garantievermogen` & GBP); demote `LocalReferenceDmnAdapter` to test oracle refusing edited XML (`G-05`, `G-19`).
  2. Formula Studio backend APIs (custom fields, immutable IFRS defaults visible, draft/revert), AST + multi-hop DAG cycle detection, and unit/dimension typing on canonical fields (`G-10`).
  3. Declarative rule model (`EXEMPT_IF`, reference bands, floors, staleness) compiled deterministically to DMN + Policy Owner BCR threshold sign-off (`G-11`); MVP Policy Pack lifecycle (`effective_to`, `SUPERSEDED`/`TEST_PROXY`, `POLICY_UNDEFINED`, version-to-version clause diff — keeping automated multi-PDF compiler in Phase 2/M4) (`G-12`).
- **Exit Proof (Major Gate)**: 100% Golden-Vector parity on live KIE DMN in CI across all 5 packs; AST/DAG cycle & unit mismatch negatives pass.

### Sprint 6 — FDI Studio & FDI Control Center UI *(Milestone 3A — UK/EU Accessible)*
- **Goal**: Deliver clean, uncluttered React 19 + TypeScript UIs strictly adhering to [`docs/UI_DESIGN_SYSTEM.md`](UI_DESIGN_SYSTEM.md) (**WCAG 2.2 AA** / **EN 301 549**) backed by the BFF session layer and hardened Sprint 5.5–5.7 contracts (`PG-4`).
- **Deliverables**:
  1. BFF auth wrapper (HttpOnly cookies, CSRF, step-up MFA prompt) + auto-generated TypeScript client from `contracts/openapi-fdi-core.yaml`; once the BFF authorization-code flow lands, disable the password grant (`directAccessGrantsEnabled`) on the `fdi-core` Keycloak client [tracked 2026-12-30].
  2. **FDI Control Center** (`Admin`): 6-Tab Onboarding Wizard, 4-Endpoint AI & Warmup Panel, Simple Formula Form + `@kie-tools/dmn-editor` wired to Formula Studio API & 4-layer gate (`G-10`), Prompt Studio, Security/SBOM Monitor wired to real scan feed (`G-20`), Maker-Checker small-tenant toggle (`G-16`), KPIs.
  3. **FDI Studio** (`Financial Specialist`): Carry-Over banner, tabular-numeral Multi-Year Spread + real-bbox PDF.js Viewer (`G-01`), confidence badges (`G-04`), unmapped residual line (`G-17`), Row Remap/Conflict drawers, Peer Override Approval tab, single Neutral vs. Active Policy Overlay toggle (neutral reference bands, zero pack picker), Freeze Snapshot, and immediate **one-click Refresh** on `409 STALE_APPROVAL` / `412 PRECONDITION_FAILED` [tracked 2026-12-30].
  4. **Governance Inbox** (`Credit Risk Officer`) & **Audit Workspace** (`Auditor`) with 1-click JSON/XLSX/PDF compliance export including old/new values + citations and DB-level `ADMIN`/`CRO` exclusivity (`G-16`).
- **Exit Proof**: TypeScript zero-error build; **`axe-core` WCAG 2.2 AA CI gate passes with 0 Critical/Serious violations**; full keyboard & 4-role Playwright walkthrough passes.

### Sprint 7 — ARM64 AWS Deploy, Major Regression & Bank Demo Gate *(Milestone 3B — Final MVP-1 Gate)*
- **Goal**: Deploy to AWS `t4g.medium` (`<= €25/mo`), verify 21:40 backup + restore drill, and certify the **4-Point Pre-Demo Readiness Gate** (`PG-1`) & Blueprint M3 sovereignty deliverables (`PG-3`).
- **Deliverables**:
  1. Terraform apply + GitHub Actions deploy to `t4g.medium` (ARM64) with Caddy TLS 1.3 + Cloudflare DNS boot updater + SSM-only admin access + `21:40` `pg_dump` / `22:00` stop / `23:00` DLM snapshots.
  2. Live **PostgreSQL S3 restore drill** into a clean container + WORM hash-chain verification + `earlyoom`/memory soak test (`< 3.0 GB` peak RSS).
  3. Full **Major Regression Suite & 4-Point Pre-Demo Readiness Gate (`PG-1`, `PG-3`)**: Public + Synthetic Golden Pack E2E accuracy report (`G-01..G-04`), live DMN-on-KIE parity across all packs (`G-05`), zero pass/fail badge linter (`G-06`), EU-VPC vLLM parity check (`PG-3`), live BGE-M3 Policy RAG (`G-15`), Temporal replay, cross-tenant `FORCE RLS`, `k6`/`Locust` load + cold-start stress test, Syft SBOM/AI-BOM + Trivy + OWASP ZAP baseline (`G-20`), and operational runbooks.
  4. **Carried forward (`G-21`, `G-23`)**: Tenant-DEK AES-256-GCM envelope encryption for WORM `*_enc` columns (`verified_snapshots.payload_enc`, `override_audit_log.what_old/new_value_enc`), lift `SYNTHETIC_MVP`-only allowlist guard, convert `/offboard` to Temporal `TenantOffboardSagaWorkflow` with real KMS DEK crypto-shredding + authenticated second operator & full S3 DORA exit bundle, and load-test per-tenant WORM advisory-lock contention.
- **Exit Proof**: 4-Point Pre-Demo Readiness Gate PASS, zero Critical/High CVEs, zero WCAG AA blockers, verified restore proof, monthly AWS run-rate verified `<= €25/mo`.

---

## 3. Post-MVP Backlog (Tracked, Not Scheduled)
- mTLS (RFC 8705) for bank systems alongside `private_key_jwt`; RFC 8693 token exchange so `who_actor_id` records the human specialist behind a bank-system call.
- Connection pooling (`psycopg_pool`) and optional Debezium CDC outbox relay if write volume makes the per-tenant WORM lock a bottleneck.
- Full document retention/destruction policy beyond the 1-year S3 Object Lock `GOVERNANCE` MVP setting.

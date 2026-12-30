# Standalone FDI (`fdi_core`) — Hardened REST API & DTO Contracts Specification

> **Status**: **LOCKED (Post-Security Panel Review — All 4 Blockers & 8 High Findings Rectified, Ready for Sprint 1 OpenAPI 3.1 Generation)**
> **Versioned Prefixes**: **`/fdi-platform/v1/...`** *(Platform Control Plane)* · **`/fdi-core/v1/...`** *(Tenant Runtime & **FDI Control Center**)*
> **Contract Artifact**: Auto-exported to `contracts/openapi-fdi-core.yaml` (with `x-fdi-permission` per route + CI `oasdiff` gate + TypeScript client codegen for **FDI Studio** & **FDI Control Center**).

---

## 1. Cross-Cutting Auth, Security, Concurrency & Contract Standards (Panel-Hardened)

### A. Zero-Trust Subdomain Realm Resolution & Session Security (Security Blockers #1, #5, #6)
1. **Tenant Resolution Before Token Parse**: Tenant is resolved strictly from the **request host subdomain** (`https://{tenant_slug}.api.<domain>/fdi-core/v1/...`) or mTLS client cert — NEVER by trusting an unverified `iss` or `tenant_slug` claim inside the JWT! FastAPI calls `fdi_core.resolve_tenant(slug)` to load the expected `keycloak_realm`, computes the exact expected `iss` against a fixed internal Keycloak base URL, and fetches JWKS solely from that internal URL.
2. **Strict JWT Validation**: Pin `aud = "fdi-core"`, validate `azp`, allow **ONLY `RS256` / `ES256`** (reject `none`/`HS*`), require `iss` realm == host tenant, and derive `tenant_slug`/roles strictly from hardcoded Keycloak realm mappers (federated IdP `role_claim_map` runs inside Keycloak broker mappers, never in FastAPI).
3. **Short-Lived Tokens, BFF & Step-Up MFA**:
   - Access tokens **`<= 5 minutes`**. **FDI Studio** & **FDI Control Center** use a **BFF (Backend-for-Frontend)** issuing `HttpOnly` + `SameSite=Lax` + CSRF-protected cookies, refresh-token rotation with reuse detection, and backchannel logout.
   - **Step-Up MFA (`acr=mfa` + `auth_time <= 5 min`, RFC 9470 time-boxed "sudo mode")** required strictly on binding transitions and credential/egress mutations: `/approvals/{id}/decide`, `/snapshots/freeze`, `/exit-export`, and Admin secret/webhook/machine-client changes (`POST/DELETE /admin/webhooks`, `/rotate-secret`, `POST /admin/machine-clients`). Maker requests (such as submitting a Tier-1 waiver or override draft) run on the normal authenticated session to avoid unnecessary analyst friction [locked 2026-12-30]. Missing step-up returns `401 insufficient_user_authentication` (RFC 9470).
   - High-impact routes (`/decide`, `/freeze`) verify active user status via Keycloak introspection (cached `<= 60s`).
4. **Machine-to-Machine Bank LOS / Pega Clients**: Per-tenant Keycloak confidential clients (`client_credentials` + `private_key_jwt` or mTLS RFC 8705) assigned role **`INTEGRATION_CLIENT`** with narrow scopes (`cases:write`, `documents:write`, `snapshots:read`) — **prohibited** from approving, freezing, or waiving. Supports RFC 8693 token exchange so `who_actor_id` records the human specialist.

### B. Object-Level RBAC, Mutual Exclusivity & Separation of Duties (Security Blockers #3 & #4)
| Role Code | Workspace | Core Permissions & Hard SoD Rules |
|---|---|---|
| `PLATFORM_OPERATOR` | `/fdi-platform/v1` | Network-restricted, MFA-required platform realm role. Sole owner of tenant creation, suspension, offboarding, `sod_enforced`, `data_residency_mode`, and time-boxed dual-authorized break-glass. |
| `FINANCIAL_SPECIALIST` | **FDI Studio** | Open cases, presigned upload, remap/split, resolve conflicts, apply 5-W overrides, toggle async Policy Overlay, freeze snapshots. **Peer `FINANCIAL_SPECIALIST` (`sub != maker`, same `portfolio_id`) approves Material Case Overrides & Tier-1 Waivers.** |
| `ADMIN` | **FDI Control Center** | Configure Tabs 2–5, write-only secret rotation, `/warmup`, draft DMN/Policy/Prompt/Synonym/Config changes, view SBOM/KPIs. **Mutually exclusive with `CREDIT_RISK_OFFICER` in OPA; cannot approve own drafts.** |
| `CREDIT_RISK_OFFICER` | **Governance Inbox** | Approves/rejects **DMN edits, Policy Packs, Prompts, Synonyms, post-go-live `CONFIG_CHANGE`, and Exit Exports** (`sub != maker`). Read-only case context access for governance review. |
| `AUDITOR` | **Audit Workspace** | Strict read-only access across cases, documents *(metadata + optional download per tenant policy)*, jobs, approval history, redacted admin config, WORM audit logs, SBOM/CVE view, and audited `/audit/export`. *(Exempt from portfolio walls across the tenant.)* |

- **OPA Resource Checks**: OPA evaluates DB-loaded `portfolio_id` and child-object ownership (`snapshot_id` belongs to case's counterparty; `table_row_id`/`cid`/`check_id` belong to `{case_id}`) — returning **uniform `404`** on deny (zero BOLA/IDOR leakage).
- **Write-Only Secret Endpoints**: Callers NEVER supply arbitrary vault paths; write-only endpoints store secrets under server-derived `/fdi/{tenant_id}/...` paths and validate prefixes.

### C. Standard Headers, Scoped Idempotency, Concurrency, Pagination & Limits
- **Headers**: `Authorization: Bearer <jwt>`, `Idempotency-Key: <uuid-v4>` (scoped to **`(tenant, principal, endpoint)`**, 24h TTL, **`IN_PROGRESS` lock**, **NEVER caches `5xx`**, mandatory on ALL mutating/create/decide/freeze/override/remap/waive/upload-confirm routes), `If-Match: "<row_version>"` (optimistic concurrency returning `428`/`412` on concurrent edits to `cases`/`financial_states`/`conflict_cards`), `X-Correlation-ID` / `traceparent`.
- **Strict Input & Rate Limits**: Pydantic `extra="forbid"`, monetary amounts as **decimal strings** (never JSON floats), JSON `<= 1 MB`, DMN XML `<= 2 MB` parsed via `defusedxml`, `top_k <= 50`, `SPLIT` weights must sum to `100.0`, per-tenant & per-principal rate limits (`429 + RateLimit + Retry-After`), SSRF egress validator applied to BOTH webhook URLs AND Admin-supplied AI/Storage `endpoint_url`s.
- **Cursor Pagination**: All list routes accept `?cursor=<opaque_signed>&limit<=200&sort=<allowlist>`.
- **RFC 9457 Errors (`application/problem+json`)**: Generic external `detail` (zero internal vendor names or document snippets); uniform `error_code` + `correlation_id`.
- **Versioning & Deprecation**: `/fdi-core/v1/...` with `Deprecation` + `Sunset` headers and 6-month overlap before any `/v2`.

---

## 2. Outbound Event Catalog (Standard Webhooks / CloudEvents v1.0)

Signed over `id.timestamp.body` (`X-FDI-Signature` with key ID + `<= 5 min` replay tolerance + **dual active secrets** during rotation); DNS-pinned SSRF-blocked HTTPS:443 egress proxy (no redirects); at-least-once delivery with per-`subject` `sequence` (consumers dedupe on CloudEvents `id`); thin payloads (no internal S3 URIs):
- `fdi.job.warming_up` · `fdi.job.completed` · `fdi.job.failed`
- `fdi.snapshot.frozen` · `fdi.override.applied` · `fdi.waiver.decided` · `fdi.case.carry_over_applied`
- `fdi.approval.requested` · `fdi.approval.decided` · `fdi.webhook.ping`
- `fdi.config.activated` · `fdi.tenant.lifecycle_changed` · `fdi.cve.detected`

---

## 3. Complete Endpoint Groups (Platform Control Plane + 9 Tenant Groups)

### Group 0 — Platform Control Plane (`/fdi-platform/v1` — `PLATFORM_OPERATOR`, MFA + 4-Eyes)
| Method & Route | Purpose |
|---|---|
| `POST /fdi-platform/v1/tenants` *(Idempotent)* | Create tenant (`ONBOARDING`) with immutable `tenant_slug`, `country_code`, `default_language`, `supported_languages[]`, `data_residency_mode`, `sod_enforced`; provisions Keycloak Realm + Temporal Namespace; emails expiring **one-time first-Admin invite**. |
| `POST /fdi-platform/v1/tenants/{tenant_id}/suspend` & `/offboard` | 4-eyes tenant suspension or DORA/GDPR offboarding (DEK crypto-shredding + retention gate). |
| `POST /fdi-platform/v1/break-glass` | Time-boxed, dual-authorized, read-only-by-default emergency session (immediately alerts tenant `AUDITOR`). |

### Group 1 — FDI Control Center Onboarding & Config (`/fdi-core/v1/admin/...` — `ADMIN`; post-`ACTIVE` edits require `CONFIG_CHANGE` CRO approval)
| Method & Route | Purpose |
|---|---|
| `PUT /fdi-core/v1/admin/onboarding/idp` | **Tab 1**: Configure tenant Keycloak broker OIDC/SAML & `role_claim_map` (write-only `client_secret`). |
| `PUT /fdi-core/v1/admin/onboarding/storage` & `POST .../secrets/rotate` | **Tab 2**: Bind/auto-create `StoragePort` bucket + write-only credential storage (`test_connection()`). |
| `PUT /fdi-core/v1/admin/onboarding/ai-endpoints/{role}` & `POST .../secrets/rotate` | **Tab 3**: Configure 1 of 4 roles (`PARSER` \| `LLM` \| `VLM` \| `EMBEDDING`) with SSRF egress validation, Apache-2.0 license gate, and write-only key/HMAC storage. |
| `PUT /fdi-core/v1/admin/onboarding/defaults` | **Tab 4**: `primary_gaap`, `default_currency`, `fiscal_year_convention`, language packs; seeds 53 fields, `neutral-health-ifrs.dmn`, and prompts. |
| `POST /fdi-core/v1/admin/policy-packs/upload-intent` & `.../confirm` | **Tab 5 & Ongoing**: 2-step **Direct-to-S3 Presigned POST** (`<= 250 MB` / 150+ pages, `document_language`) + confirm launching chunked Modal Docling + `BAAI/bge-m3` RAG job & mandatory CRO approval for any `.dmn` overlay. |
| `POST /fdi-core/v1/admin/onboarding/activate` *(Idempotent)* | **Tab 6**: Runs Temporal Go-Live Gate (RLS probe, Storage probe, Neutral DMN Golden test, WORM test) → `ACTIVE`. |
| `GET/POST/DELETE /fdi-core/v1/admin/webhooks` + `/test-ping` + `/deliveries` + `/dlq/{id}/redeliver` + `/rotate-secret` | Full webhook subscription, delivery-log, DLQ redelivery & dual-secret rotation lifecycle. |

### Group 2 — Identity, Counterparties & Carry-Over
- `GET /fdi-core/v1/me` — Returns authenticated actor profile, role, effective OPA permissions, and allowed `portfolio_ids` *(user/role lifecycle delegated explicitly to Keycloak/IdP)*.
- `GET/POST /fdi-core/v1/counterparties` — List (cursor-paginated) & create corporate counterparty (`entity_type="CORPORATE"`, required `portfolio_id`).
- `GET /fdi-core/v1/counterparties/{id}/snapshots` · `GET /fdi-core/v1/cases/{id}/carry-over/preview` · `POST /fdi-core/v1/cases/{id}/carry-over/apply` *(Idempotent)*.

### Group 3 — Cases, Direct-to-S3 Document Intake & Durable Jobs
- `GET/POST /fdi-core/v1/cases` *(Idempotent; supports `?external_case_ref=` for LOS lookups + cursor pagination)*.
- `POST /fdi-core/v1/cases/{id}/documents/upload-intent` → **S3 Presigned POST policy** (`content-length-range <= 100 MB`, signed SHA-256, `<= 10 min` TTL, server-derived quarantine key) + `POST .../documents/{doc_id}/confirm` *(Idempotent; re-verifies size/SHA/MIME/scan; failed-job SHA reuses `document_id`)*; optional single-call multipart for `<= 15 MB`.
- `GET /fdi-core/v1/cases/{id}/documents` · `GET .../documents/{doc_id}/viewer-url` *(short-lived `<= 5 min` presigned PDF.js URL, audited)* · `DELETE .../documents/{doc_id}` *(quarantine/soft-delete before freeze)*.
- `GET /fdi-core/v1/jobs` · `GET /fdi-core/v1/jobs/{job_id}` · `POST /fdi-core/v1/jobs/{job_id}/retry` *(Idempotent)* · `POST /fdi-core/v1/jobs/{job_id}/cancel`.
- `GET/PATCH /fdi-core/v1/cases/{id}/missing-documents` *(mark `REQUESTED` / `WAIVED`)*.

### Group 4 — Financial Spread, Async Policy Overlay & Search
- `GET /fdi-core/v1/cases/{id}/financials` *(returns `ETag`/versions, 53 fields, bboxes, `C-01..C-14`, Neutral DMN ratios, and Policy Overlay if enabled)*.
- **`PATCH /fdi-core/v1/cases/{id}/overlay`** *(**Asynchronous `202 Accepted`**, requires `If-Match` + `Idempotency-Key` → spawns `OVERLAY_RECALC` Temporal job running Apache KIE DMN Policy Overlay without blocking UI)*.
- `POST /fdi-core/v1/cases/{id}/search` *(exact-KNN `BAAI/bge-m3` + FTS within case; `top_k <= 50`; returns `503 + Retry-After` if embedding endpoint is cold)*.

### Group 5 — Row Remap, Conflicts, Peer-Approved Overrides & WORM Audit
- `GET /fdi-core/v1/cases/{id}/documents/{doc_id}/rows` · `POST /fdi-core/v1/cases/{id}/rows/remap` *(Idempotent + `If-Match`; `SPLIT` weights sum to 100; `propose_synonym_promotion=true` creates `DRAFT` in `canonical_fields` routed to CRO)*.
- `GET /fdi-core/v1/cases/{id}/conflicts` · `POST /fdi-core/v1/cases/{id}/conflicts/{cid}/resolve` *(Idempotent + `If-Match`)*.
- `POST /fdi-core/v1/cases/{id}/overrides` *(Idempotent + `If-Match`; decimal string `new_value`; material delta routes to **peer `FINANCIAL_SPECIALIST`** approval — `sub != maker`, same portfolio)*.
- `POST /fdi-core/v1/cases/{id}/exceptions/{check_id}/waive` *(Idempotent; Maker submission runs on normal session — Tier-1 waivers require **peer `FINANCIAL_SPECIALIST`** approval with step-up MFA on `/decide`)*.
- `GET /fdi-core/v1/cases/{id}/audit-trail` *(cursor-paginated + server-verified `chain_head_hash`)* · `GET /fdi-core/v1/audit/export?from=&to=` *(`AUDITOR`, audited export)*.

### Group 6 — Verified Snapshots & Exit Export
- `POST /fdi-core/v1/cases/{id}/snapshots/freeze` *(Idempotent + `If-Match` pinning `case_row_version` + step-up MFA; writes S3 Object Lock anchor first → WORM insert → `snapshot_anchors`)*.
- `GET /fdi-core/v1/snapshots/{id}/export` *(returns `<= 5 min` presigned `Content-Disposition: attachment` URL, audited)* · `POST /fdi-core/v1/admin/exit-export` *(Idempotent + step-up MFA + CRO 4-eyes approval)*.

### Group 7 — FDI Control Center: DMN Studio, Policy Packs & Prompt Registry (`ADMIN`)
- `GET/POST /fdi-core/v1/admin/dmn-models`, `POST .../{id}/dry-run` *(XML/FEEL/completeness + Golden Vectors + Benchmark Impact Diff)*, `POST .../{id}/submit` *(Idempotent)*.
- `GET /fdi-core/v1/admin/policy-packs`, `POST .../{id}/submit` *(Idempotent — mandatory CRO approval)*.
- `GET/POST /fdi-core/v1/admin/prompts/draft`, `/{id}/evaluate`, `/{id}/submit`, `/{id}/rollback` *(Idempotent)*.

### Group 8 — Unified 4-Eyes Approval Inbox (`CREDIT_RISK_OFFICER` for governance; peer `FINANCIAL_SPECIALIST` for case overrides/Tier-1 waivers)
- `GET /fdi-core/v1/approvals/pending` *(cursor-paginated, filtered to caller's eligible role & portfolio)* · `GET /fdi-core/v1/approvals/{id}` · `POST /fdi-core/v1/approvals/{id}/cancel` *(maker only)*.
- `POST /fdi-core/v1/approvals/{id}/decide` *(Idempotent + step-up MFA + Keycloak active-user check + OPA & DB `checker != maker`)*.

### Group 9 — AI Warmup, Security/SBOM Monitor, KPIs & Health
- `POST /fdi-core/v1/admin/ai-endpoints/warmup` *(rate-limited cooldown; `202 Accepted` async parallel warmup of all 4 roles)* · `GET .../status`.
- `GET /fdi-core/v1/admin/security/vulnerabilities` & `/sbom` *(proxied from Dependency-Track/CI artifacts; `ADMIN` & `AUDITOR`)*.
- `GET /fdi-core/v1/admin/metrics/kpis` · `GET /fdi-core/v1/health/live` *(public minimal `{"status":"ok"}`)* · `GET /fdi-core/v1/health/ready` *(internal-only, zero dependency internals leaked)*.

---

## 4. Sprint 3.5 Locked Implementation Contract Alignment (Reconciled 2026-12-30 — Decision #3)

Per stakeholder Decision #3, `contracts/openapi-fdi-core.yaml` (auto-verified in CI via `oasdiff` + OpenAPI drift gate) is the authoritative contract matching our finalized Sprints 1–3 implementation:

| Surface | Locked Implementation Contract (`contracts/openapi-fdi-core.yaml`) |
|---|---|
| **Tab 2 Storage Response** | `OnboardingStorageResponse`: `{ storage_config_id, connection_verified, object_lock_mode }` |
| **Tab 4 Defaults** | Req: `{ primary_gaap, default_currency, fiscal_year_convention }` · Res: `{ seeded_fields, neutral_dmn_version: int, prompt_pack_version: int }` *(webhooks configured separately in Sprint 4)* |
| **Document Intake** | 2-Step Direct-to-S3 Presigned POST (`POST .../documents/upload-intent` -> `UploadIntentResponse` + `POST .../documents/{id}/confirm` -> `ConfirmUploadResponse`) |
| **Financials Spread (`GET /cases/{id}/financials`)** | `CaseFinancialsResponse`: `{ case_id, row_version, overlay_enabled, periods: PeriodFinancialsResponse[] }` + `ETag: "<row_version>"` header |
| **Case Search Hit (`POST /cases/{id}/search`)** | `CaseSearchHit`: `{ chunk_id, document_id, page_no, chunk_index, score, vector_score, fts_score, snippet }` (`503 + Retry-After: 30` when `EMBEDDING` is cold) |
| **Manual AI Warmup (`POST /admin/ai-endpoints/warmup`)** | No request body; `202 Accepted` -> `{ status: "ACCEPTED", mode: "ON_DEMAND_MANUAL", triggered_roles[], endpoints[] }` |
| **DMN Dry-Run (`POST /admin/dmn-models/{id}/dry-run`)** | `DmnDryRunResponse`: `{ model_id, baseline_model_id, baseline_xml_sha256, candidate_xml_sha256, validation, golden_summary, impact_diff }` |
| **Cursor Pagination** | All list routes (`/counterparties`, `/cases`, `/documents`, `/jobs`, `/admin/dmn-models`) accept `?limit=1..200&cursor=<opaque>` and return `next_cursor: str \| null` |
| **Standard RFC 9457 `error_code` Values** | `NATURAL_PERSON_PROHIBITED`, `WORM_IMMUTABLE`, `PRECONDITION_REQUIRED`, `PRECONDITION_FAILED`, `INVALID_CURSOR`, `AI_ENDPOINT_UNAVAILABLE`, `AI_ENDPOINT_WARMING`, `DMN_VALIDATION_FAILED`, `IDEMPOTENCY_PAYLOAD_MISMATCH`, `IDEMPOTENCY_IN_PROGRESS`, `INSUFFICIENT_USER_AUTHENTICATION`, `RESOURCE_NOT_FOUND`, `TENANT_SUSPENDED` |
| **Bank-System Clients (`INTEGRATION_CLIENT`, hardened Sprint 4.5)** | `POST /fdi-core/v1/admin/machine-clients` *(ADMIN + step-up MFA + `Idempotency-Key`)* provisions a confidential client in the tenant Keycloak realm (`client_credentials`, `clientAuthenticatorType=client-jwt`, RS256/ES256, **SPKI PEM-only for MVP** [`jwks_url` with SSRF pinning in Sprint 5], `<= 300 s` tokens, `aud=fdi-core`, `tenant_slug` / `allowed_portfolios` / `fdi_scopes` claim mappers). Re-registration returns `409 MACHINE_CLIENT_EXISTS` unless `replace_existing_key=true` (reconciles mappers via `/protocol-mappers/models`, WORM audited). `GET /fdi-core/v1/admin/machine-clients` lists active/disabled clients; `POST /fdi-core/v1/admin/machine-clients/{client_id}/disable` *(ADMIN + step-up MFA + `Idempotency-Key`)* revokes access. Bank systems call Keycloak `/token` directly; FDI verifies via realm JWKS and enforces `fdi_scopes` in OPA (`403 MACHINE_ROLE_NOT_EXCLUSIVE`, `401 MACHINE_TOKEN_NOT_SERVICE_ACCOUNT`, `403 MACHINE_CLIENT_NO_PORTFOLIOS`). |

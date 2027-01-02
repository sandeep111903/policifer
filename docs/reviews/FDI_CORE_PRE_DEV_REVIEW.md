# Standalone FDI (`fdi_core`) — Pre-Development Architecture Review

> **Review Panel**: Enterprise Architect (lead) · Database Administrator · API Security Architect · Cloud Infrastructure Admin
> **Scope**: [FDI_CORE_DATA_MODEL_DRAFT.md](file:///C:/Users/sande/.gemini/antigravity/worktrees/Policifer/solar_flux_surges_20h42/docs/design/FDI_CORE_DATA_MODEL_DRAFT.md) · [FDI_CORE_API_CONTRACTS_DRAFT.md](file:///C:/Users/sande/.gemini/antigravity/worktrees/Policifer/solar_flux_surges_20h42/docs/design/FDI_CORE_API_CONTRACTS_DRAFT.md) · [TERRAFORM_AWS_MVP1_DRAFT.md](file:///C:/Users/sande/.gemini/antigravity/worktrees/Policifer/solar_flux_surges_20h42/docs/design/TERRAFORM_AWS_MVP1_DRAFT.md) · [FDI_ARCHITECTURE_BLUEPRINT.md](file:///C:/Users/sande/.gemini/antigravity/worktrees/Policifer/solar_flux_surges_20h42/docs/FDI_ARCHITECTURE_BLUEPRINT.md)
> **Status**: Review only — no drafts edited, nothing committed or pushed.

## Verdict

> [!IMPORTANT]
> **The architecture direction is sound, but none of the three drafts are ready to build from yet.** Every reviewer found **structural blockers**, all fixable on paper in **one revision pass** (no technology changes). After that pass, Sprint 0 (infra) and Sprint 1 (schema + onboarding) can start cleanly.

| Area | Blockers | High | Medium/Low | Ready after fixes? |
|---|---|---|---|---|
| Database schema (DBA) | 7 | 6 | 8 | Yes — clean Alembic `0001` |
| API, auth & DTOs (Security) | 4 | 8 | 6 | Yes — generate OpenAPI 3.1 |
| AWS infrastructure (IT Admin) | 1 | 6 | 7 | Yes — stays ≤ €25/mo |

---

## 1. Already Decided During Your Review (Applied in the Revision Pass)

1. All 27 core tables ship in Alembic `0001` (incl. `kpi_events`, `case_missing_docs`); keep standard `0001_` naming.
2. DB-level `CHECK (entity_type='CORPORATE')` and `CHECK (checker_actor_id <> maker_actor_id)`.
3. **Material case overrides → approved by a peer Financial Specialist** (Credit Risk Officer approves only DMN / Policy Pack / Prompt / Synonym governance).
4. **Policy overlay toggle runs asynchronously.**
5. Idempotency: never cache `5xx`; add `POST /jobs/{id}/retry`; reuse failed-document `document_id`.
6. Direct-to-S3 presigned upload for large files (50–250 MB policies) + chunked Modal parse.
7. Tenant `default_language` / `supported_languages[]`; per-document `document_language`; multilingual policy → canonical DMN fields.
8. Keep `fdi.approval.decided` event name.
9. Rename "Admin Studio" to a non-generic name *(name pending — see Decision 1)*.

---

## 2. Blockers (Must Fix Before Any Code)

### Database
| # | Finding | Fix |
|---|---|---|
| DB-1 | **Cross-tenant FK hole** — FK checks bypass RLS, so a document can reference another tenant's case. | `UNIQUE (tenant_id, id)` on every parent; **composite FKs** `(tenant_id, case_id) → cases(tenant_id, id)`. |
| DB-2 | RLS policy breaks on pooled connections (`''::uuid` error). | `USING/WITH CHECK (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true),'')::uuid))`; separate narrow policies for outbox relay / purge jobs. |
| DB-3 | `tenants` table readable/writable by the app role (exposes every bank's IdP & webhook config). | Revoke from `fdi_app_rw`; `SECURITY DEFINER resolve_tenant(slug)`; separate `fdi_onboarding` role. |
| DB-4 | WORM bypass via `TRUNCATE`, `DISABLE TRIGGER`, replica mode. | App role INSERT/SELECT only; `BEFORE TRUNCATE` trigger; `ENABLE ALWAYS`; NOLOGIN `fdi_owner`; pgaudit. |
| DB-5 | Audit hash chain can **fork** under concurrent writes; `case_id NOT NULL` blocks governance audit. | `chain_seq` + advisory lock + DB-computed `sha256()`; `clock_timestamp()`; nullable `case_id`; `audit_anchors` table. |
| DB-6 | `verified_snapshots.s3_anchor_uri` needs an UPDATE that WORM forbids. | Write S3 first then INSERT, or insert-only `snapshot_anchors`. |
| DB-7 | Six tables only described as "same as v1"; table count inconsistent (26 vs 27 vs 31). | Full column/constraint spec for every table + one confirmed manifest. |

### API & Auth
| # | Finding | Fix |
|---|---|---|
| API-1 | **Realm/JWKS selection undefined** — trusting the token's own `iss`/`tenant_slug` lets an attacker forge tenants. | Resolve tenant from **host** (`{slug}.api…`) → expected issuer from DB; fixed internal JWKS URL; pin `aud`, `azp`, RS256/ES256 only. |
| API-2 | **No platform control plane** — a tenant Admin can't create a tenant whose realm doesn't exist yet. | Separate `/fdi-platform/v1/...` API + `PLATFORM_OPERATOR` role (MFA, network-restricted, 4-eyes on create/suspend/offboard); one-time invite for first tenant Admin. |
| API-3 | **Object-level / portfolio authorization** — RLS only isolates tenants, not portfolios or child objects (IDOR). | OPA input loads resource attributes from DB; required `portfolio_id` denormalized to cases/documents/snapshots; child-ownership checks; 404 on deny. |
| API-4 | **Separation-of-duties bypasses** — Admin can disable SoD, one user can hold Admin+CRO, post-go-live config edits need no approval, caller-supplied secret paths. | SoD platform-only; mutually exclusive roles; `CONFIG_CHANGE` approval type; write-only secret endpoints under server-derived `fdi/{tenant_id}/…`; Tier-1 waivers need peer approval. |

### Infrastructure
| # | Finding | Fix |
|---|---|---|
| INF-1 | **AWS cost traps** — NAT Gateway (~€35/mo), SSM interface endpoints (~€24/mo), t4g "unlimited" CPU credits. | Public subnet + SG egress 443/80; free S3 Gateway endpoint only; `cpu_credits = "standard"`. |

---

## 3. High-Priority Findings (Fix in the Same Pass)

**Database**
- **ON DELETE rules** for every FK (parents `RESTRICT`, document children `CASCADE`, source refs `SET NULL (col)`).
- **~20 API fields have no column** (tenant IdP config table, `requested_periods`, upload status/size, `approval_requests.created_at`/`target_entity_type`, `case_chunks.case_id`/bboxes, job types `OVERLAY_RECALC`/`WARMUP`, etc.).
- **Missing partial uniques** — one `ACTIVE` version per DMN model / policy pack / prompt / field; one `OPEN` conflict per cell.
- **Vector search under RLS** — HNSW recall collapses with tenant/case filters → exact KNN per case; pgvector ≥0.8 iterative scan for policy chunks.
- **GDPR vs WORM** — pseudonymous actor IDs (`sub`), crypto-shred PII with per-tenant key, `retention_until` + owner-only purge.
- **Platform-level rows** (locked prompts, 53 seed fields, IFRS default DMN) need a read-only platform table, not per-tenant copies.

**API & Auth**
- Short-lived tokens (≤5 min) + **BFF pattern** for FDI Studio + **step-up MFA** on approve / freeze / waive / exit-export / config.
- **Machine clients** (bank LOS/Pega): client-credentials + `private_key_jwt`/mTLS, `INTEGRATION_CLIENT` role that can never approve or freeze.
- Idempotency scoped to `(tenant, principal, endpoint)` + mandatory on all mutating routes.
- **Optimistic concurrency** (`ETag`/`If-Match` + `row_version`) so two specialists can't overwrite each other's cell edits.
- Webhook hardening (DNS pinning, Standard Webhooks signing, dual secrets) + subscription/delivery-log/redeliver endpoints.
- Tenant-level WORM audit log + `GET /audit/export`; missing lifecycle endpoints (`/me`, list cases/documents/jobs with cursor pagination, job cancel, tenant suspend/offboard, secret rotation, break-glass).
- Per-route permission table in OpenAPI (`x-fdi-permission`).

**Infrastructure**
- **RAM is tight**: realistic 3.0–3.3 GB → fits only with Keycloak `--optimized` + capped JVM heaps, **Temporal dev server on SQLite**, API+worker merged, `mem_limit` per container, 2 GB swap + `earlyoom`.
- **Backups vs auto-stop**: nightly dump never runs on a stopped host → dump at 21:40 via SSM, stop at 22:00; daily EBS snapshots.
- **Changing public IP breaks DNS/TLS** → own domain on Cloudflare DNS (free) + boot-time A-record update; no Elastic IP.
- **Object Lock trap**: Compliance mode is undeletable even by root → Governance mode, per-object retention on anchors only.
- **No ready arm64 KIE DMN image** → build our own Kogito/Quarkus DMN service (adds work to Sprint 0/2).

---

## 4. Corrected MVP-1 Monthly Cost (eu-central-1, ~330 hrs/month)

| Item | €/month |
|---|---|
| `t4g.medium` (auto-stop) | 11.7 |
| Public IPv4 (running hours only) | 1.5 |
| EBS gp3 30 GB + 3 daily snapshots | 3.15 |
| S3 + KMS key | 1.7 |
| Secrets (→ €0 with SSM Parameter Store) | 0–1.5 |
| CloudWatch (3 metrics, 7-day logs) + ECR | 1.15 |
| DNS (Cloudflare) | 0 |
| **Total ex-VAT** | **≈ €19.5–21** |
| Incl. 21% NL VAT (if no VAT ID) | ≈ €23.6–25.6 ⚠️ |

> [!WARNING]
> VAT alone can push MVP-1 past €25. Mitigations: SSM Parameter Store instead of Secrets Manager, no Elastic IP, budget alert lowered to **$20**.

---

## 5. Enterprise Architect — Other Gaps Before Development

1. **UI design standard not yet codified** — you asked for UK/EU design & accessibility rules: **WCAG 2.2 AA**, **EN 301 549**, **European Accessibility Act (2025)**, UK Public Sector Accessibility Regs, GOV.UK-style clarity. Needs a short `docs/UI_DESIGN_SYSTEM.md` + a line in the Sprint Playbook *(not written yet)*.
2. **Golden test vectors don't exist yet** — Sprint 2's "100% parity" needs a frozen reference set (inputs + expected outputs) extracted from v1 + synthetic filings before coding.
3. **Data Processing & Modal terms** — confirm Modal stays on synthetic data only (Class 1) until an EU DPA is in place.
4. **API versioning** — move to `/fdi-core/v1/...` now (cheap today, painful later).
5. **Licensing check** of the custom Kogito DMN build and Keycloak themes (all Apache-2.0, low risk — just record it in the AI/SBOM).
6. **Commit rule** — no commits/pushes without your explicit go-ahead *(being followed)*.

---

## 6. Decisions Needed From You

| # | Decision | Recommendation |
|---|---|---|
| 1 | New name for "Admin Studio" | **FDI Control Center** *(or your choice)* |
| 2 | Add a separate **platform control plane** (`/fdi-platform`, `PLATFORM_OPERATOR`) | **Yes** — required for tenant creation |
| 3 | Tenant routing by **subdomain** (`{tenant}.api.yourdomain`) | **Yes** — safest realm resolution |
| 4 | **Temporal dev server on SQLite** for MVP-1 (Postgres-backed in Pilot) | **Yes** — saves ~400 MB RAM |
| 5 | **SSM Parameter Store** instead of Secrets Manager for MVP-1 | **Yes** — saves €1.5/mo |
| 6 | Own **domain + Cloudflare DNS** for TLS | **Yes** — do you have a domain? |
| 7 | **BFF** (backend-for-frontend, HttpOnly cookies) for FDI Studio | **Yes** |
| 8 | Add `/v1` version segment → `/fdi-core/v1/...` | **Yes** |

Once you confirm these, the revision pass updates all three drafts (plus the Blueprint and Sprint Playbook) locally, and I'll ask before committing anything.

# Sprint 4 Validation Report — Plan vs. Implementation

**Branch**: `origin/fdi-core/sprint-04-analyst-trust` @ `dd74788` (not merged) · **Reviewed**: 2026-12-30
**Sources checked**: `SPRINT_PLAYBOOK.md` §Sprint 4, `FDI_CORE_API_CONTRACTS_DRAFT.md`, `FDI_CORE_DATA_MODEL_DRAFT.md`, `FDI_STANDALONE_PRODUCT_PLAN.md`, `GEMINI.md`, Alembic `0001`, and all Sprint 4 code and tests.
**Method**: I did the API-contract review myself. Two independent read-only auditors reviewed (1) Postgres schema alignment and (2) security and governance.

> [!IMPORTANT]
> **Verdict: partly aligned. Not ready to merge.** CI is green and the playbook exit tests pass, but those tests run against in-memory adapters. The review found **4 blockers** and **~10 high-severity gaps**. Some break the locked peer-approval rule, and some only show up with multiple workers, after a restart, or on real Postgres. My earlier "VERIFIED" status overstated readiness, so the tracker should go back to **IN REVIEW**.

---

## 1. What is aligned with the plan ✅

| Locked decision / deliverable | Status |
|---|---|
| Zero DDL in Sprint 4. Every SQL table, column and CHECK value exists in `0001` | ✅ Confirmed by the DB auditor (no invented tables or columns) |
| Peer FS approval for Tier-1 waivers (`C-01/03/04/05/08/10/12` only, enforced by regex), BCR inputs, failed-Tier-1 fields, and edits above the threshold (`>` 5% default) | ✅ On the **`/overrides`** route (see B3 for bypasses) |
| maker ≠ checker in OPA, local evaluator, both repos and DB `chk_approval_sod`. Same portfolio. Step-up MFA on `decide` and `freeze` | ✅ |
| S3 Object Lock **GOVERNANCE / 365 days**, anchor written first, then `verified_snapshots` + `snapshot_anchors` (same transaction), pins `case.row_version` | ✅ Matches playbook and contract |
| Freeze gate: 0 unwaived Tier-1 failures, 0 open conflicts, 0 pending approvals | ✅ |
| `private_key_jwt` RFC 7523: RS256/ES256 allow-list, `iss==sub==client_id`, ≤300 s lifetime, `jti` required. `INTEGRATION_CLIENT` cannot approve, freeze or waive | ✅ Logic correct (see B2 for persistence) |
| SSRF: HTTPS only, private, loopback and IMDS ranges blocked, redirects blocked. Standard Webhooks HMAC with dual secrets. CloudEvents 1.0 | ✅ Partial (see H5/H6) |
| `Idempotency-Key` + `If-Match` on remap, resolve, overrides, waivers, carry-over apply and freeze. Cursor pagination. RFC 9457. **5xx never cached** (both stores release on ≥500) | ✅ |
| WORM `override_audit_log` writes use the DB trigger chain (same pattern as the Tab-6 probe) | ✅ |
| 3-year carry-over, missing-doc chaser, PDF.js viewer URL, `SPLIT == 100%`, `SYNONYM_PROMOTE` routed to CRO | ✅ |

---

## 2. Blockers 🛑

| # | Finding | Evidence | Why it matters |
|---|---|---|---|
| **B1 ✅ PARTIALLY FIXED / LOCKED** | **Materiality threshold and machine clients live only in process memory** | `postgres_analyst_repo.py` L36-44 | **Machine clients:** already moved to Keycloak locally (removed from repo). **Materiality:** locked to move into governed tenant DMN (D1a/H4) and remove `_materiality_cache` + `PUT /admin/materiality-policy` in Sprint 4.5 |
| **B2 ✅ FIXED LOCALLY** | **M2M `jti` replay cache and issued `fdi_m2m_` tokens are in memory** | Replaced `machine_auth.py` with per-tenant Keycloak `client_credentials` + `private_key_jwt` | Keycloak enforces `jti` replay protection & issues stateless short-lived (`<= 300s`) JWTs verified by `KeycloakJwksActorResolver` (35/35 local tests green; live Keycloak 26 check pending AWS start) |
| **B3 ✅ FIXED LOCALLY** | **Row remap and conflict resolution bypass peer approval** | `routes_sprint4.py` (`remap_case_rows`, `resolve_case_conflict`, `decide_approval_request`) | Now runs `evaluate_override_materiality` on every remap/conflict mutation; material/BCR/failed-Tier-1 changes return `202 PENDING_PEER_APPROVAL` and only apply after peer FS approves with MFA |
| **B4 (APPROVED FOR FIX)** | **Override and carry-over provenance is not persisted** | `postgres_repos.py` L1979 hardcodes `EXTRACTED` / `DOCUMENT` | Rule now locked in `GEMINI.md`; Sprint 4.5 will persist `OVERRIDDEN`/`SPECIALIST_OVERRIDE`/`is_override_locked`/`override_lock_tier`/`CARRIED_OVER`/`CARRIED_SNAPSHOT`/`carried_from_snapshot_id` and block re-extraction overwrites |

## 3. High 🔶

| # | Finding |
|---|---|
| **H1 ✅ LOCKED FOR 4.5** | Approval apply has **no staleness check**. **Decision (2026-12-30):** field-level staleness check on `/decide` (compare live field value vs `old_value` captured at request time + check case not `FROZEN`); on mismatch return **`409 STALE_APPROVAL`** with refresh metadata (`current_value`, `expected_old_value`, `current_case_row_version`, `refresh_required: true`) so FDI Studio shows an immediate **one-click Refresh** action (plus `If-Match` refresh on general edits) |
| **H2 ✅ LOCKED FOR 4.5** | `decide` / `resolve` UPDATEs lack `AND status='PENDING'/'OPEN'`, so two checkers can both approve. **Fix locked:** atomic conditional `UPDATE ... WHERE status='PENDING' AND maker_actor_id <> %s` (`409 ALREADY_DECIDED` on race) + single transaction with H3 |
| **H3 ✅ LOCKED FOR 4.5** | Each repo call commits its own transaction (snapshot → audit → outbox), so there is **no transactional outbox**. **Decision (2026-12-30):** adopt industry-standard **Postgres ACID Unit-of-Work + Transactional Outbox** (single `tenant_tx` per route for domain write + version bump + WORM audit + outbox insert, keeping S3/DMN/HTTP strictly outside the DB tx; bounded retry on Postgres `40001`/`40P01` serialization/deadlock errors; client retries safely via `Idempotency-Key` since 5xx is never cached). *Trade-off noted for post-MVP:* WORM `pg_advisory_xact_lock` serializes per-tenant writes — review `psycopg_pool` + CDC/Debezium relay if high write TPS emerges post-MVP |
| **H4 ✅ LOCKED FOR 4.5** | `PUT /admin/materiality-policy` bypasses CRO governance. **Finalized Decision (2026-12-30):** **remove the standalone `PUT /admin/materiality-policy` endpoint completely**; materiality threshold is governed exclusively through tenant DMN versioning (`DRAFT` → Golden-Vector dry-run → Admin→CRO four-eyes). Optional read-only `GET` only if UI needs to read the active DMN threshold |
| **H5 ✅ LOCKED FOR 4.5** | Webhook **DNS pinning is not real** (rebinding TOCTOU). **Decision (2026-12-30):** connect directly to the validated IP (custom httpx transport with pinned IP + `Host` header + TLS SNI hostname) |
| **H6 ✅ LOCKED FOR 4.5** | Webhook delivery is **synchronous inside the request**, with no retry/backoff. **Decision (2026-12-30):** request transaction writes to `outbox_events` only; background worker relays with exponential backoff retries before `DEAD_LETTER` |
| **H7 ✅ LOCKED (Option B — Balanced)** | **Decision (2026-12-30):** Minimize friction — reserve time-boxed (5-min RFC 9470) step-up MFA strictly for **credential/egress mutations** (`POST /admin/machine-clients` [done], `POST /admin/webhooks`, `POST /admin/webhooks/{id}/rotate-secret`, webhook `DELETE`) and **binding state transitions** (`POST /approvals/{id}/decide`, `POST /cases/{id}/snapshots/freeze` [done], plus `/exit-export`), mirrored in OPA `policy.rego` + WORM audit. **Maker waiver/override submissions do NOT require step-up MFA** (no effect until peer approves with MFA) |
| **H8 ✅ LOCKED FOR 4.5** | Row-mapping lineage silently dropped in Postgres. **Fix locked (2026-12-30, zero DDL):** resolve real `fin_table_rows.id` UUIDs in row viewer & `save_row_mappings`, persist `EXCLUDE` against the source row's prior `financial_state_id` + deduct its contribution (with peer-FS materiality check) or WORM-audit unmapped exclusions, and raise instead of silent `continue` when a target `financial_state_id` is missing *(ordering bug already fixed in B3)* |
| **H9 ✅ LOCKED (D4 — Deferred to Sprint 7 + Guard)** | Encrypted-by-design WORM columns (`payload_enc`, `what_*_value_enc`) are written in plaintext. **Decision (2026-12-30):** formally defer tenant-DEK AES-256-GCM envelope encryption to **Sprint 7 hardening**, and add a hard runtime guard in Sprint 4.5 blocking real-data tenants (`EU_VPC_ONLY` / `BYOC`) from activation/snapshot freeze until encryption is enabled (`SYNTHETIC_MVP` only until then) |

## 4. Contract drift vs. `FDI_CORE_API_CONTRACTS_DRAFT.md` (my review)

| Contract | Implemented | Note |
|---|---|---|
| `POST /cases/{id}/exceptions/{check_id}/waive` + step-up MFA | `POST /cases/{id}/waivers`, **no MFA** | Path drift + missing MFA |
| `GET /cases/{id}/documents/{doc_id}/rows` | `GET /cases/{id}/rows` | Path drift |
| `GET /cases/{id}/audit-trail` (`chain_head_hash`) | `GET /cases/{id}/audit-log` (`chain_valid`) | Path and field drift. `verify_audit_chain` doesn't recompute hashes |
| Webhooks `DELETE`, `/test-ping`, `/deliveries`, `/dlq/{id}/redeliver` | `/admin/outbox`, `/admin/outbox/{id}/redeliver`. No DELETE or test-ping | Partial |
| `GET /approvals/{id}`, `GET /counterparties/{id}/snapshots` | Missing / `GET /snapshots?counterparty_id=` | Missing / drift |
| Events `fdi.override.applied`, `fdi.waiver.decided`, `fdi.approval.requested/decided` + per-subject `sequence` | `fdi.override.approved`, `fdi.waiver.approved`, `fdi.case.carry_over_applied`. No `sequence` | Catalog drift |
| M2M via **per-tenant Keycloak confidential clients** + RFC 8693 token exchange | **Fixed locally:** moved to per-tenant Keycloak confidential clients (`client-jwt`); custom `/auth/machine/token` removed *(RFC 8693 token exchange remains post-MVP)* | ✅ Aligned for MVP |
| `x-fdi-permission` on every route | **0 of 27** Sprint 4 operations (Sprints 1-3 have 29) | Missing |
| Pydantic `extra="forbid"`, uniform `404` on OPA deny, Keycloak active-user check on decide/freeze | Not applied in Sprint 4 schemas, `403`, not implemented | Gaps |

## 5. Medium / Low Findings (Complete Breakdown)

**Already closed by locked Sprint 4.5 decisions (4 items):**
- Custom token endpoint quirks (`M9`) → removed via **D2 / B2** (Keycloak M2M).
- Tier-1 waiver missing step-up MFA (`M3`) → resolved by **H7 Option B** (Maker runs without MFA; Checker approves with MFA).
- `require_peer_for_*` flags ignored (`M2a`) → removed via **H4 / D1a** (standalone `PUT /admin/materiality-policy` removed; governed in DMN).
- Missing SQL state guard on `decide`/`resolve` (`DB M-1`) → covered by **H2**.

**Open Medium findings (11 items — zero DDL, proposed to bundle into Sprint 4.5):**
1. **Idempotency checked after `If-Match` (`Sec M1`)**: retry of a succeeded call gets `412` instead of cached replay (fix: replay lookup before `If-Match`, re-emit `ETag`, call `release_on_server_error` explicitly).
2. **Carry-over ignores portfolio walls (`Sec M5`)**: verify `latest.portfolio_id` against `actor.allowed_portfolios` and `case.portfolio_id`.
3. **Bank-system `fdi_scopes` not enforced (`Sec M6`)**: pass Keycloak token `fdi_scopes` into OPA so `INTEGRATION_CLIENT` only gets granted scopes.
4. **Webhook secret path collision & eternal previous secret (`Sec M7`)**: key SSM path by `subscription_id` (not `target_url` hash) and expire rotated `previous_secret_ref` after a 24h grace window.
5. **Hardcoded & incomplete BCR field list (`Sec M2b`)**: source BCR-sensitive fields (including `Policy_v1.63` `R_N`, `AL_N`, `O`, `PO`) from tenant active DMN/registry instead of a hardcoded Python set.
6. **Snapshot freeze concurrency, status & chain (`Sec M4` + `DB M-6` + `DB L-1`)**: lock case row `FOR UPDATE` inside the H3 transaction, serialize `snapshot_version` via advisory lock (map collision to `409`), flip `cases.status = 'FROZEN'`, and include `prev_snapshot_sha256` linkage.
7. **Unused waiver columns on `validation_results` (`DB M-3`)**: write `waived_by_actor_id`, `waiver_rationale`, `waived_at`, and `waiver_document_id` on upsert.
8. **`verify_audit_chain` doesn't recompute hashes (`DB M-4`)**: recompute SHA-256 payload digest matching `compute_audit_chain` to catch direct DB content tampering.
9. **Conflict cards never auto-created in ingestion (`DB M-2`)**: open a Conflict Card automatically when a second ingested PDF disagrees on an existing period cell.
10. **Synthetic `uuid5` `target_entity_id` on `approval_requests` (`DB M-5`)**: persist real `financial_states.id` / `validation_results.id` UUIDs when available, keeping human-readable keys in `diff_summary`.
11. **Missing contract routes, event names & `x-fdi-permission` (`Sec M8`)**: covered by **D3** below (`DELETE /webhooks`, `/test-ping`, `/deliveries`, `GET /approvals/{id}`, `GET /counterparties/{id}/snapshots`, CloudEvent names + `sequence`, `x-fdi-permission` on all routes).

**Low findings (polish during Sprint 4.5):**
- Pass `bundle_override_actors` through `_authorize` into OPA; align local evaluator vs OPA on `materiality:configure` (removed with H4); set `ConfigDict(extra="forbid")` on Sprint 4 schemas; enforce `MAP` weight=100 & `COMBINE` >=2 rows; add NAT64 `64:ff9b::/96` + IPv4-mapped IPv6 to SSRF blocklist; record actual `who_role` instead of hardcoded string; map bad `resolved_document_id` FK to `404`/`422`; add missing negative tests (delivery-time DNS rebinding, concurrent decide, stale approval, MFA on webhook routes, live Postgres `fdi_app_rw` run).

---

## 6. Decisions needed from you

| # | Decision | Options | Recommendation |
|---|---|---|---|
| **D1a ✅ LOCKED** | Materiality threshold & `PUT /admin/materiality-policy` | — | **Remove standalone `PUT /admin/materiality-policy` completely.** Threshold is a per-tenant, policy-governed DMN decision rule (default 5%) in `dmn_models`, edited via `DRAFT` → dry-run → Admin → CRO four-eyes. No new table. Also resolves H4 |
| **D1 ✅ RESOLVED** | Where to persist machine clients and `jti` (B1/B2) | — | No longer needed: Keycloak (D2) holds clients and enforces `jti`; materiality moves to DMN (D1a). **No DB migration required** |
| **D2 ✅ LOCKED & CODED** | M2M architecture | Keep custom `private_key_jwt` issuer vs per-tenant **Keycloak confidential clients** | **Keycloak** — coded & verified locally (`35/35` tests pass); live Keycloak 26 check pending AWS start |
| **D3 ✅ LOCKED** | Contract drift (§4) | Update contract vs rename unreleased Sprint 4 routes | **Locked (2026-12-30):** rename unreleased Sprint 4 routes & CloudEvent names to match `FDI_CORE_API_CONTRACTS_DRAFT.md` (`/exceptions/{check_id}/waive`, `/documents/{doc_id}/rows`, `/audit-trail`, webhook `DELETE`/`/test-ping`/`/deliveries`/`/dlq/{id}/redeliver`, `GET /approvals/{id}`, `GET /counterparties/{id}/snapshots`, per-subject `sequence`), add `x-fdi-permission` to all Sprint 4 routes, remove `PUT /admin/materiality-policy`, and keep documented `POST /missing-documents` |
| **D4 ✅ LOCKED** | Encryption of WORM `*_enc` columns (H9) | Implement now vs formal deferral + guard | **Locked (2026-12-30):** formally defer tenant-DEK envelope encryption to **Sprint 7 hardening**, with a Sprint 4.5 runtime guard blocking real-data tenants (`EU_VPC_ONLY`/`BYOC`) until encryption is enabled |
| **D5 ✅ LOCKED** | Webhook delivery model (H5/H6) | Async outbox relay (Temporal/worker + backoff + IP-pinned transport) now, or later | **Now** — locked 2026-12-30 (closes H5, H6, and pairs with H3 transactional outbox) |

## 7. Proposed next step
See the **[Sprint 4.5 plan re-evaluation](file:///C:/Users/sande/.gemini/antigravity/brain/ea1a7970-f530-40fe-8f94-79d540bfe715/SPRINT_4_5_PLAN_REEVALUATION.md)** (2026-12-30). It confirms the zero-DDL claim, adds 4 scope moves (A1–A4), 7 refinements to locked items (R1–R7), 7 missing audit findings, 5 method deviations (incl. INC-22), revised Major-gate exit proofs, and decisions Q1–Q8. Coding of the remaining 4.5 scope waits for those answers. B2 (Keycloak) and B3 (remap/conflict peer approval) are already coded locally and uncommitted.

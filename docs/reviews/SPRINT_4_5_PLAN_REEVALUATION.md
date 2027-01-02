# Sprint 4.5 Hardening Plan — Architecture & Lead-Dev Re-evaluation

**Reviewed**: 2026-12-30 · **Baseline**: Sprint 4 @ `dd74788` (pushed, not merged) + locked decisions in [SPRINT_4_VALIDATION_REPORT.md](file:///C:/Users/sande/.gemini/antigravity/brain/ea1a7970-f530-40fe-8f94-79d540bfe715/SPRINT_4_VALIDATION_REPORT.md)
**Checked against**: `SPRINT_PLAYBOOK.md` (Sprints 4–7), `FDI_CORE_API_CONTRACTS_DRAFT.md`, `FDI_CORE_DATA_MODEL_DRAFT.md`, `GEMINI.md`, Alembic `0001` DDL (re-read column by column), both audit reports, and the local B2/B3 code.

> [!IMPORTANT]
> **Verdict: the plan covers every blocker (B1–B4) and every high item (H1–H9). It is not yet complete or fully consistent with the original plan.** I found:
> - 4 places where the plan quietly moves scope out of Sprint 4.
> - 7 locked decisions that need a refinement before coding.
> - 7 audit findings that never made it into the plan.
> - 5 deviations from our own delivery method.
>
> The good news: the zero-DDL claim holds. Every column the fixes need already exists in `0001`.

---

## 1. Zero-DDL check (verified against `0001`)

| 4.5 item | Needs | Exists in `0001`? |
|---|---|---|
| B4 provenance / override lock | `status='OVERRIDDEN'`, `field_type='CARRIED_OVER'`, `provenance_type IN ('SPECIALIST_OVERRIDE','CARRIED_SNAPSHOT')`, `is_override_locked`, `override_lock_tier IN ('SPECIALIST','PEER_DUAL_CONTROL')`, `pending_approval_id`, `carried_from_snapshot_id` | ✅ All present, and the CHECK constraints allow these exact values |
| H1 stale approval | A terminal state for stale requests | ✅ `approval_requests.status` allows `EXPIRED` |
| M7 waiver columns | `waived_by_actor_id`, `waiver_rationale`, `waived_at`, `waiver_document_id` | ✅ |
| M9 conflict auto-creation | `financial_states.conflict_state`, `status='CONFLICT'`, `conflict_cards` | ✅ |
| D3 per-subject `sequence` | `outbox_events.subject_seq` | ✅ (never populated today) |
| Synonym DRAFT (contract) | `canonical_fields.status IN ('DRAFT','PENDING_APPROVAL',...)` | ✅ |
| Chain-head anchoring | `audit_anchors` table | ✅ (never written today) |
| H6 backoff scheduling | `next_attempt_at` / per-subscription delivery state | ❌ **Not present.** See R2 for a zero-DDL design |
| M4 secret grace expiry | `previous_secret_expires_at` | ❌ **Not present.** See R3 for a zero-DDL design |
| D1a materiality in DMN | A DMN layer for governance parameters | ⚠️ `dmn_models.layer` only allows `NEUTRAL_HEALTH`/`POLICY_OVERLAY`. See A1 |

---

## 2. Scope moved out of Sprint 4 (needs your explicit acknowledgement)

| # | What changes | Why | Recommendation |
|---|---|---|---|
| **A1** | **Materiality configurability moves from Sprint 4 to Sprint 5.** | The DMN submit → CRO approve → activate workflow and the Policy Overlay layer are Sprint 5 deliverables. Adding the rule to `neutral-health-ifrs.dmn` would change its frozen SHA-256 (`d188c149…`) and force a re-run of the 22 Golden Vectors. | 4.5 uses a **fixed platform default of 5%**: a constant, not mutable per-process state. When the DMN is unreachable later, fail closed (treat as material). Sprint 5 adds the rule to the tenant **Policy Overlay DMN**. Update the Sprint 4 and Sprint 5 playbook text. |
| **A2** | **Synonym promotion is half-built.** The contract says remap creates a `DRAFT` in `canonical_fields`, routed to the CRO. The code only creates an approval request, and the CRO's "approve" does nothing (`decide` only handles `MATERIAL_OVERRIDE`/`TIER1_WAIVER`). | A CRO sees "APPROVED", but the synonym is never promoted. | 4.5: insert the `canonical_fields` DRAFT, and **either** implement the promote effect **or** reject `decide` on `SYNONYM_PROMOTE` with `409` until the Sprint 5 Governance Inbox exists. |
| **A3** | **Deferred work is not written into the later sprints.** Sprint 7 has no WORM envelope-encryption item and no step to lift the H9 guard. Sprint 6 has no `409 STALE_APPROVAL` one-click Refresh UX. | Deferrals that aren't in a sprint get lost. | Add both to the playbook now. |
| **A4** | **Conflict Cards is a playbook deliverable with no production creation path.** The freeze gate's "0 open conflicts" check always passes vacuously. | Listed as Medium (M9), but it is a missing deliverable. | **Raise to High.** Ingestion opens a card when two documents disagree beyond tolerance, and sets `financial_states.conflict_state='OPEN'` / `status='CONFLICT'`. |

---

## 3. Locked decisions that need a refinement before coding

| # | Locked item | Gap found | Refinement |
|---|---|---|---|
| **R1** | **H1** stale approval | (a) If `/decide` returns `409` and leaves the request `PENDING`, the freeze gate (which blocks on pending approvals) stays blocked until the maker cancels. (b) Staleness is only defined for a single field. | On mismatch, set the request to **`EXPIRED`** atomically, clear `pending_approval_id`, and return `409 STALE_APPROVAL` with refresh metadata. Define staleness per type: **multi-field `ROW_REMAP`** (every `field_changes.old_value`), **conflict card still `OPEN`**, **Tier-1 waiver**: the check is still `FAILED`/`PENDING_WAIVER` with the same residual. |
| **R2** | **H6** async relay | `outbox_events` has no `next_attempt_at` and one `delivery_status` per event, even when there are several subscriptions. | **Temporal relay (zero DDL):** one workflow per (event, subscription), with workflow-ID = `event_id:sub_id` (dedupes duplicate dispatch), an activity retry policy with exponential backoff, and the result aggregated onto the outbox row. `/deliveries` reads the outbox plus Temporal. *(Alternative: a small migration adding `next_attempt_at` and a deliveries table.)* |
| **R3** | **M4** secret grace window | There is no expiry column. | A Temporal durable timer clears `previous_secret_ref` after 24 h (zero DDL). Key the SSM path by `subscription_id`. |
| **R4** | **H9/D4** guard | "Block `EU_VPC_ONLY`/`BYOC`" is a blocklist. Real data enters at **upload**, not at freeze. | Use an **allowlist**: only `SYNTHETIC_MVP` may pass tenant creation and **Tab 6 activation** until encryption ships. That blocks every runtime path. |
| **R5** | **D2** Keycloak (my code) | (a) **`jwks_url` SSRF**: `validate_egress_url` does not resolve hostnames, so a name pointing to `169.254.169.254` passes and **Keycloak** fetches it from inside our network. (b) Keycloak generally **ignores `protocolMappers` on a client `PUT`**, so a key rotation that also changes `allowed_portfolios` likely won't update the claim. (c) There is no list or disable route for bank clients (needed for DORA revocation). | (a) Resolve the hostname and check every IP (reuse the webhook validator), or allow **PEM only** for MVP. (b) Update mappers through `/protocol-mappers/models`, and verify against live Keycloak. (c) Add `GET` list and `POST …/disable` (MFA, audited). |
| **R6** | **H8** real row UUIDs | The memory adapter's parsed rows have no UUID (only `row_ref`). | Change the port: `get_parsed_tables` returns the `fin_table_rows.id` UUID in both adapters, so tests and production behave the same. |
| **R7** | **D3** events | `fdi.case.carry_over_applied` is not in the contract catalog. `fdi.approval.requested` and `fdi.override.applied` (on direct apply) are never emitted. | Add carry-over to the contract catalog, add the two missing emission points, and use `outbox_events.subject_seq` for `sequence`. |

---

## 4. Audit findings missing from the plan (now added)

1. **Uniform `404` on object-level denies** (portfolio wall or child ownership) and a **Keycloak active-user check on `/decide` and `/freeze`**. Both are in contract §1A.3/§1B (Sec L5). Role-level denies stay `403`.
2. **`Idempotency-Key` missing** on missing-docs `POST`/`PATCH`, approval `cancel`, outbox `redeliver`, and webhook `POST`/`rotate-secret`. Missing-docs also lacks an audit entry and status-transition validation (Sec L3).
3. **`checker_role`** stores the required role instead of the approver's actual role (DB L-4).
4. **`audit_anchors` is never written.** There is no chain-head anchoring anywhere in the plan (DB Info). **Recommend:** write an anchor at every snapshot freeze.
5. **Duplicate pending approvals.** Nothing stops a second material change on the same cell while one is pending. Enforce one `PENDING` per (case, period, field) and set `financial_states.pending_approval_id`.
6. **Waiver binding.** An approved Tier-1 waiver survives even if the check's residual changes later. Bind the waiver to the residual and inputs, and invalidate it on change.
7. **Edits to fields feeding a `WAIVED` Tier-1 check** should also need peer approval. My B3 helper currently covers `FAILED` and `PENDING_WAIVER` only.

---

## 5. Deviations from our delivery method

| # | Deviation | Fix |
|---|---|---|
| **M-1** | **INC-21's preventive rule ("validate SQL against a real Postgres 16") was not followed in Sprint 4.** The Postgres adapter was only tested with a fake psycopg. That is why Sprint 4 was wrongly marked VERIFIED. | Add a **CI integration job**: a GitHub Actions `services: pgvector/pgvector:pg16` container running Alembic `0001`/`0002` plus the Sprint 4/4.5 scenario as `fdi_app_rw`, and a **Keycloak 26 container** test for client provisioning. This costs nothing on AWS and becomes part of every gate from 4.5 on. Logged as **INC-22**. |
| **M-2** | **Sprint 4.5 is not in the playbook or tracker.** Step 1 (kickoff and spec lock) was skipped. | Add a playbook section and a tracker row with goal, deliverables and exit proofs. **Gate = Major**, like 3.5, because it touches transactions, concurrency and auth. |
| **M-3** | **B2 and B3 were coded before the branch existed and are uncommitted** in a scratch worktree (12 untracked entries). This breaks the one-branch-per-sprint rule. | With your go-ahead: create `fdi-core/sprint-04.5-hardening` from `origin/fdi-core/sprint-04-analyst-trust@dd74788` and commit B2 + B3 + docs as its first commit. |
| **M-4** | **Merge path is undefined.** Sprint 4 is unmerged, and 4.5 stacks on it. | Merge 4.5 into the Sprint 4 branch, open one PR into `fdi-core/development`, and tag `sprint-04-done` + `sprint-04.5-done`. |
| **M-5** | **Contract-first order.** | Do the D3 OpenAPI/DTO changes first, then ports (unit-of-work, provenance fields), then adapters, then routes. |

---

## 6. Traceability — every Sprint 4 gap → 4.5 item

| Sprint 4 gap | 4.5 item | Status |
|---|---|---|
| B1 materiality / machine clients in memory | D1a/A1 fixed default (Sprint 5 DMN) + D2 Keycloak | Clients: **coded**. Materiality: **locked**, with A1 scope change |
| B2 `jti` / tokens in memory | D2 Keycloak | **Coded**, with R5 fixes pending, then live check |
| B3 remap/conflict bypass peer approval | B3 | **Coded** (35/35 tests). Plus §4.5–4.7 |
| B4 provenance not persisted | B4 + GEMINI rule | **Locked** (zero DDL verified) |
| H1 staleness | H1 + R1 | **Locked**, refinement R1 |
| H2 double approval | H2 | **Locked** |
| H3 no transactional outbox | H3 unit-of-work | **Locked** |
| H4 materiality `PUT` bypass | Remove `PUT` | **Locked** |
| H5 DNS rebinding | IP-pinned transport | **Locked** |
| H6 synchronous webhooks | Async relay + R2 | **Locked**, design R2 |
| H7 admin MFA | Option B | **Locked** |
| H8 row-mapping drops | H8 + R6 | **Locked**, refinement R6 |
| H9 plaintext `*_enc` | D4 deferral + R4 allowlist guard + A3 | **Locked**, refinements R4 and A3 |
| Contract drift | D3 + R7 | **Locked**, refinement R7 |
| M1–M11 | Bundle (M9 raised to High per A4) | **Proposed** |
| Missing items §4 (7) | Added | **New** |
| Method §5 (5) | Added | **New** |

---

## 7. Revised Sprint 4.5 exit proofs (Major gate)

1. `ruff`, `mypy`, `pytest` (≥ 85% coverage), OPA tests, `oasdiff` with 0 breaking changes vs `development`, and ARM64 builds.
2. **CI real-Postgres integration suite** as `fdi_app_rw`: WORM trigger chain, `FORCE RLS` cross-tenant negatives, provenance/lock columns persisted, re-extraction skips locked cells, a single-transaction rollback test, a concurrent `decide` race returning `409`, and stale approval → `EXPIRED`.
3. **CI Keycloak 26 test**: provision a bank client, fetch a token with `private_key_jwt`, verify the API accepts it, and confirm key rotation updates the mappers.
4. Temporal replay test for the new webhook relay workflow.
5. A delivery-time DNS-rebinding negative test, and MFA negatives on the webhook routes.
6. Optional: one live AWS probe run (needs your go-ahead to start EC2).

---

## 8. Decisions — all locked 2026-12-30 (accepted as recommended)

| # | Question | Decision |
|---|---|---|
| **Q1** | Materiality configurability | ✅ Fixed `5%` platform default in 4.5; tenant-configurable via governed Policy Overlay DMN in **Sprint 5** |
| **Q2** | Webhook relay | ✅ **Temporal** relay (zero DDL) |
| **Q3** | Synonym promote | ✅ Insert `canonical_fields` DRAFT in 4.5; `decide` returns `409` until the **Sprint 5** Governance Inbox |
| **Q4** | Bank-client key source | ✅ **PEM only** for MVP; `jwks_url` with SSRF validation in **Sprint 5** |
| **Q5** | CI integration job | ✅ Real Postgres 16 + Keycloak 26 as a standing gate from 4.5 on |
| **Q6** | Deny status codes | ✅ `404` for object-level denies, `403` for role denies |
| **Q7** | `audit_anchors` | ✅ Written at every snapshot freeze in 4.5 |
| **Q8** | Branch + commit | ✅ Create `fdi-core/sprint-04.5-hardening` and commit B2 + B3 + docs |

## 9. Disposition of every finding (nothing untracked)

| Finding | Where it is handled | Tracked in |
|---|---|---|
| A1 materiality configurability | Fixed 5% in **4.5**; governed DMN rule in **Sprint 5** | Playbook §4.5 + Sprint 5 item 5; tracker |
| A2 synonym promotion | DRAFT insert in **4.5**; approve effect in **Sprint 5** | Playbook §4.5 + Sprint 5 item 5 |
| A3 deferred work not written down | Encryption → **Sprint 7**; refresh UX → **Sprint 6** | Playbook Sprints 6/7; tracker |
| A4 Conflict Card creation | **4.5** (raised to High) | Playbook §4.5 |
| R1 stale approval → `EXPIRED` | **4.5** | Playbook §4.5 |
| R2 Temporal webhook relay | **4.5** | Playbook §4.5 |
| R3 secret grace timer | **4.5** | Playbook §4.5 |
| R4 `SYNTHETIC_MVP` allowlist guard | **4.5**; guard lifted with encryption in **Sprint 7** | Playbook §4.5 + Sprint 7 |
| R5a `jwks_url` SSRF | PEM-only in **4.5**; `jwks_url` in **Sprint 5** | Playbook §4.5 + Sprint 5 |
| R5b mapper update on rotation / R5c list & disable | **4.5** | Playbook §4.5 |
| R6 real row UUIDs | **4.5** | Playbook §4.5 |
| R7 event catalog | **4.5** | Playbook §4.5 |
| §4.1 uniform 404 + active-user check | **4.5** | Playbook §4.5 |
| §4.2 missing `Idempotency-Key` | **4.5** | Playbook §4.5 |
| §4.3 `checker_role` | **4.5** | Playbook §4.5 |
| §4.4 `audit_anchors` | **4.5** | Playbook §4.5 |
| §4.5 duplicate pending approvals | **4.5** | Playbook §4.5 |
| §4.6 waiver binding | **4.5** | Playbook §4.5 |
| §4.7 `WAIVED`-check fields | **4.5** | Playbook §4.5 |
| BCR list from registry (M5) | Constant list extended in **4.5**; sourced from overlay DMN in **Sprint 5** | Playbook §4.5 + Sprint 5 |
| `CONFIG_CHANGE` for webhooks & bank clients | **Sprint 5** | Playbook Sprint 5 item 5 |
| Password grant on `fdi-core` client | **Sprint 6** (with BFF) | Playbook Sprint 6; tracker |
| WORM lock contention (H3 trade-off) | Load test in **Sprint 7**; pooling/CDC post-MVP | Playbook Sprint 7 + Post-MVP backlog |
| mTLS, RFC 8693, retention policy | **Post-MVP** | Playbook §3 backlog |
| M-1 real-DB testing (INC-22) | **4.5** CI gate | Incident log + playbook §4.5 |
| M-2 4.5 not tracked | Done | Playbook §4.5 + tracker row |
| M-3 uncommitted work | Branch + commit | Q8 |
| M-4 merge path | 4.5 → Sprint 4 branch → one PR | Tracker row |
| M-5 contract-first order | **4.5** build order | Playbook loop Step 2 |

# Sprint 4.5 Hardening — Step-by-Step Contract-First Build Plan

**Branch**: `fdi-core/sprint-04.5-hardening` (stacked on `origin/fdi-core/sprint-04-analyst-trust` @ `dd74788`, kickoff commit `374f95b`)
**Gate Level**: **Major** (Zero DB DDL — 100% verified against Alembic `0001` & `0002`)
**Coverage Target**: **`>= 90%`** on `src/fdi_core` (CI floor raised to `>= 85%`)
**Live AWS Check**: **Skipped for Sprint 4.5** (EC2 `i-0d9e40c8b116334aa` stays stopped; comprehensive AWS live check runs after Sprint 5). Real **Postgres 16 (`fdi_app_rw`)** + **Keycloak 26** proofs run in a free, standing GitHub Actions CI integration job (`INC-22`).
**Merge Rule**: Hold commit, push, PR, and merge (`4.5 -> Sprint 4 -> 1 PR into fdi-core/development -> tag sprint-04-done + sprint-04.5-done`) until explicit user sign-off on the final Proof Report.

---

## Already Completed on `374f95b` (Kickoff Baseline)

| Item | Status | Notes |
|---|---|---|
| **B2** (Keycloak M2M `private_key_jwt`, deleted in-app `machine_auth.py`) | ✅ Coded | R5 fixes (PEM-only, rotation mapper update, list/disable) completed in Phases 1 & 4 |
| **B3** (Remap & conflict resolution peer-FS approval + `save_row_mappings` ordering) | ✅ Coded | §4.5–4.7 (single pending per cell, waiver binding, `WAIVED`-field edits) completed in Phase 3 |
| **Docs & Governance** (`GEMINI.md`, `INC-22`, `SPRINT_PLAYBOOK.md`, `SPRINT_TRACKER.md`, `RESEARCH_AND_MEMORY_LOG.md`) | ✅ Committed | Contract doc updated alongside Phase 1 OpenAPI export |

---

## Phase 1 — Contract-First OpenAPI 3.1, DTOs, Guards & Route Surface
**Scope IDs**: `D3`, `R7`, `H4/A1/Q1`, `R4/H9/D4`, `Q4/R5a`, `Sec M1`, `§4.2`, `Low (extra="forbid", MAP/COMBINE)`

1. **DTO & Schema Hardening (`src/fdi_core/schemas/analyst_trust.py`)**:
   - Add `model_config = ConfigDict(extra="forbid")` to **all** Sprint 4 request/response Pydantic models.
   - **PEM-only (`Q4/R5a`)**: Remove `jwks_url` from `MachineClientCreateRequest`, make `public_key_pem: str` required, set `MachineClientResponse.key_source: Literal["PUBLIC_KEY"] = "PUBLIC_KEY"`. Add `MachineClientListItem`, `MachineClientListResponse`, and `MachineClientDisableResponse`.
   - **Row-remap input validation**: Add `@model_validator` on `RowRemapRequest` enforcing `MAP` weight `== 100.0` (single allocation), `SPLIT` weights sum to `100.0` (`>= 2` allocations), `COMBINE` `len(table_row_ids) >= 2` with single `100.0` allocation, and `EXCLUDE` empty allocations.
   - **Materiality (`A1/H4`)**: Keep `MaterialityPolicyConfig` as a **read-only** response DTO (`source: Literal["PLATFORM_DEFAULT_MVP"] = "PLATFORM_DEFAULT_MVP"`, `materiality_threshold_pct: float = 5.0`); remove write semantics.
   - **Audit Trail (`D3`)**: Add `chain_head_hash: str | None = None` alongside `chain_valid: bool` on `AuditLogListResponse`.
   - **Webhooks (`D3`)**: Add `WebhookDeleteResponse`, `WebhookTestPingResponse`, `WebhookDeliveryListResponse`.
2. **WORM Plaintext Guard (`R4/H9/D4`) — `src/fdi_core/main.py` & `src/fdi_core/adapters/postgres_repos.py`**:
   - Enforce an explicit **`SYNTHETIC_MVP`-only allowlist** at **both** `POST /fdi-platform/v1/tenants` and `POST /fdi-core/v1/admin/onboarding/activate` (reject `EU_VPC_ONLY` / `BYOC` with `422 ENCRYPTION_REQUIRED_FOR_REAL_DATA` until Sprint 7 envelope encryption ships).
3. **Route Renames, Removals, Additions & `x-fdi-permission` (`src/fdi_core/routes_sprint4.py`)**:
   - **Remove**: `PUT /fdi-core/v1/admin/materiality-policy` (`H4/D1a`).
   - **Rename (0 breaking diffs vs `origin/fdi-core/development`)**:
     - `GET /fdi-core/v1/cases/{case_id}/rows` → `GET /fdi-core/v1/cases/{case_id}/documents/{doc_id}/rows`
     - `POST /fdi-core/v1/cases/{case_id}/waivers` → `POST /fdi-core/v1/cases/{case_id}/exceptions/{check_id}/waive`
     - `GET /fdi-core/v1/cases/{case_id}/audit-log` → `GET /fdi-core/v1/cases/{case_id}/audit-trail`
     - `POST /fdi-core/v1/admin/outbox/{event_id}/redeliver` → `POST /fdi-core/v1/admin/webhooks/dlq/{event_id}/redeliver`
   - **Add**:
     - `GET /fdi-core/v1/approvals/{approval_id}`
     - `GET /fdi-core/v1/counterparties/{counterparty_id}/snapshots` (plus `GET /fdi-core/v1/snapshots/{snapshot_id}` / `/export`)
     - `DELETE /fdi-core/v1/admin/webhooks/{subscription_id}`
     - `POST /fdi-core/v1/admin/webhooks/{subscription_id}/test-ping`
     - `GET /fdi-core/v1/admin/webhooks/{subscription_id}/deliveries`
     - `GET /fdi-core/v1/admin/machine-clients` & `POST /fdi-core/v1/admin/machine-clients/{client_id}/disable`
   - **Attach `openapi_extra={"x-fdi-permission": "..."}`** to every single Sprint 4 operation (assert `100%` coverage in unit test).
4. **Idempotency Ordering & Coverage (`Sec M1`, `§4.2`)**:
   - Refactor `_idempotency_begin` / `_idempotency_end` helper in `routes_sprint4.py` so **idempotency lookup runs BEFORE `If-Match`**, replay re-emits `ETag` when present in cached body (`case_row_version` / `row_version`), and every mutating route wraps execution in `try/except` calling `release_on_server_error` on any exception.
   - Require `Idempotency-Key` on `POST/PATCH /missing-documents`, `POST /approvals/{id}/cancel`, `POST /admin/webhooks`, `DELETE /admin/webhooks/{id}`, `POST /admin/webhooks/{id}/rotate-secret`, `POST /admin/webhooks/dlq/{id}/redeliver`, `POST /admin/machine-clients/{client_id}/disable`.
5. **Contract Export & Check**:
   - Update `docs/design/FDI_CORE_API_CONTRACTS_DRAFT.md` (add `fdi.case.carry_over_applied`, PEM-only MVP note, machine-client list/disable).
   - Export `contracts/openapi-fdi-core.yaml` via `scripts/fdi_core/export_openapi.py` and confirm `0` breaking diffs against `origin/fdi-core/development`.

---

## Phase 2 — Hexagonal Ports & Postgres ACID Unit-of-Work (`Zero DDL`)
**Scope IDs**: `H3`, `H2`, `B4`, `H8/R6`, `M7`, `M8`, `M10`, `Q7`, `A2`

1. **Domain Records & Port Protocols**:
   - `src/fdi_core/ports/ai_ports.py`: Add `table_row_id: str | None = None` to `ParsedTableRow` (`R6`) so both Postgres (`fin_table_rows.id`) and Memory repos expose real row UUIDs.
   - `src/fdi_core/ports/case_ports.py`:
     - Add `FieldProvenanceMeta` dataclass (status, `field_type`, `provenance_type`, `carried_from_snapshot_id`, `source_document_id`, `is_override_locked`, `override_lock_tier`, `pending_approval_id`, `conflict_state`, `financial_state_id`).
     - Extend `PeriodFinancialState` with `field_provenance: dict[str, FieldProvenanceMeta] = field(default_factory=dict)` (default-safe for existing callers).
     - Add optional `tx: Any = None` parameter to `CaseRuntimeRepositoryPort` write/lock methods + `lock_case_for_update(tenant_id, case_id, *, tx=None)` + `set_case_status(tenant_id, case_id, status, *, tx=None)` + `find_financial_state_id(tenant_id, case_id, period_label, field_id, *, tx=None)` + `set_field_pending_approval(...)` + `set_field_conflict_state(...)` + `insert_canonical_field_draft(...)`.
   - `src/fdi_core/ports/analyst_ports.py`:
     - Remove `get_materiality_threshold_pct` / `set_materiality_threshold_pct` (`B1/H4/A1`); add `PLATFORM_DEFAULT_MATERIALITY_PCT = 5.0` and expand `BCR_SENSITIVE_FIELD_IDS` with `Policy_v1.63` fields in v2 dictionary (`M5`).
     - Add `subject_seq: int | None = None` on `OutboxEventRecord`; `prev_snapshot_sha256: str | None = None` on `VerifiedSnapshotRecord`; `AuditAnchorRecord` dataclass.
     - Add optional `tx: Any = None` + `unit_of_work(tenant_id)` context manager on `AnalystTrustRepositoryPort`, plus `expire_approval(...)`, `save_audit_anchor(...)`, `get_latest_audit_anchor(...)`, `deactivate_webhook(...)`, `clear_previous_webhook_secret(...)`, `find_pending_approval_for_cell(...)`.
   - `src/fdi_core/ports/interfaces.py`:
     - Add `list_integration_clients(realm)` and `disable_integration_client(realm, client_id)` and `is_user_active(realm, user_sub)` to `IdentityProviderPort`; remove `jwks_url` from `IntegrationClientSpec`.
     - Add `fdi_scopes: frozenset[str] = field(default_factory=frozenset)` to `ActorPrincipal`.
2. **Postgres Unit-of-Work & Bounded Retry (`src/fdi_core/adapters/postgres_repos.py` & `postgres_analyst_repo.py`)**:
   - Add `run_in_tenant_uow(app_dsn, tenant_id, fn, *, max_retries=3)` catching Postgres `40001` (`SerializationFailure`) and `40P01` (`DeadlockDetected`) with jittered exponential backoff (`H3`).
   - Add `_use_cursor(app_dsn, tenant_id, tx)` helper so every repo method joins an active `tx` cursor when passed, or opens its own `tenant_tx` when standalone.
   - **B4 Provenance Persistence (`postgres_repos.py`)**:
     - `save_extracted_periods`: `ON CONFLICT ... DO UPDATE ... WHERE NOT fdi_core.financial_states.is_override_locked` so re-extraction **never** overwrites locked cells!
     - `save_period_financials`: read per-field `FieldProvenanceMeta` to write true `status`, `field_type`, `provenance_type`, `carried_from_snapshot_id`, `is_override_locked`, `override_lock_tier`, `pending_approval_id`, `conflict_state`; populate `validation_results` columns `waived_by_actor_id`, `waiver_rationale`, `waived_at`, `waiver_document_id` (`M7`).
     - `get_case_financials`: hydrate `field_provenance` (including real `financial_states.id` UUIDs for `M10`) and waiver metadata back into `PeriodFinancialState`.
     - `get_parsed_tables`: `SELECT id::text AS table_row_id, ...` and populate `ParsedTableRow.table_row_id` (`H8/R6`).
   - **H2, M8, M6, Q7 (`postgres_analyst_repo.py`)**:
     - Delete `_materiality_cache` & materiality methods (`B1`).
     - `decide_approval`: single atomic `UPDATE ... WHERE tenant_id = %s AND id = %s AND status = 'PENDING' AND maker_actor_id <> %s RETURNING *` (zero rows -> inspect current state -> `409 ALREADY_DECIDED` / `403 SOD_VIOLATION` / `404`).
     - `expire_approval`: atomic `UPDATE ... SET status = 'EXPIRED', decided_at = now() WHERE tenant_id = %s AND id = %s AND status = 'PENDING' RETURNING *`.
     - `resolve_conflict_card`: atomic `UPDATE ... WHERE tenant_id = %s AND id = %s AND status = 'OPEN' AND row_version = %s RETURNING *`.
     - `save_row_mappings`: require valid `financial_state_id` (raise `422` instead of silent `continue`), bind real `table_row_id` UUID (`H8`).
     - `verify_audit_chain`: recompute exact `compute_audit_chain()` SHA-256 formula (`concat_ws('|', ...)` matching `0001` lines 1010–1025) over every row (`M8`) and return `(valid, count, head_hash)`.
     - `save_verified_snapshot`: use `pg_advisory_xact_lock(hashtextextended('snap:' || tenant_id || ':' || cp_id, 0))`, map `UniqueViolation` to `409 SNAPSHOT_VERSION_CONFLICT`, return `prev_snapshot_sha256` (`M6`).
     - `save_audit_anchor`: insert into WORM `fdi_core.audit_anchors` (`Q7`).
     - `append_outbox_event`: compute monotonic per-subject `subject_seq` (`COALESCE(MAX(subject_seq), 0) + 1` under per-subject advisory lock) and inject `"sequence": subject_seq` into `cloudevent_json` (`R7`).
     - `patch_missing_doc`: catch `ForeignKeyViolation` on `resolved_document_id` -> `422 INVALID_DOCUMENT_REFERENCE`.
3. **In-Memory Adapter Parity (`memory_case_repo.py`, `memory_analyst_repo.py`, `memory_adapters.py`)**:
   - Mirror every Phase 2 contract (deterministic UUID `table_row_id`, provenance & override-lock skip on `save_extracted_periods`, transactional rollback snapshot inside `unit_of_work`, atomic `decide`/`expire`/`resolve`, SHA-256 audit recomputation, `subject_seq`, `audit_anchors`, `canonical_fields` DRAFT).

---

## Phase 3 — Analyst-Trust Integrity, Provenance, Conflict Auto-Creation & Snapshots
**Scope IDs**: `B4`, `H1/R1`, `H2`, `H8`, `A2/Q3`, `A4`, `M2`, `M5`, `M6`, `M7`, `M10`, `§4.3–4.7`, `Q7`, `Low`

1. **Re-Extraction Lock Protection & Conflict Card Auto-Creation (`src/fdi_core/workflows/activities.py`, `A4` & `B4`)**:
   - Inject `analyst_repo: AnalystTrustRepositoryPort | None = None` into `IngestionActivities` (wired in `worker_main.py`).
   - In `map_and_extract_activity`: load existing case financials BEFORE writing extracted periods.
     - If an existing cell has `is_override_locked == True`, **skip** overwriting it (preserve analyst/peer override verbatim, log skipped cell in job step metadata).
     - If an existing unlocked cell from a **different** `source_document_id` disagrees beyond tolerance (`abs(new - old) > max(1.0, 0.005 * abs(old))`), **auto-create a Conflict Card** (`analyst_repo.create_conflict_card`) with both candidate sources/values and mark `financial_states.conflict_state = 'OPEN'`, `status = 'CONFLICT'`, preserving the higher-trust/existing value until resolved.
2. **All Sprint 4 Mutating Routes Wrapped in Single ACID Unit-of-Work (`src/fdi_core/routes_sprint4.py`, `H3`)**:
   - External I/O (S3 anchor upload, DMN evaluation, Keycloak calls) happens **outside** the DB transaction; all Postgres writes (domain state + `row_version` bump + `validation_results` + `override_audit_log` + `outbox_events` + `audit_anchors`) commit atomically inside `run_in_tenant_uow` (or roll back together).
3. **Overrides, Remaps, Conflicts & Waivers (`B3/B4/H1/R1/H8/A2/§4.3-4.7`)**:
   - **Fixed `5.0%` default + extended `BCR_SENSITIVE_FIELD_IDS`** (`A1/M5`); include **`WAIVED`** Tier-1 check fields in `_tier1_protected_fields` (`§4.7`).
   - **Single `PENDING` approval per cell (`§4.5`)**: Before creating a `MATERIAL_OVERRIDE` / remap / conflict approval, check for an existing `PENDING` approval on the same `(case_id, period_label, field_id)` -> return `409 PENDING_APPROVAL_EXISTS`; otherwise link `financial_states.pending_approval_id`.
   - **Direct vs. Peer Override Provenance (`B4`)**:
     - Direct non-material override: set `status='OVERRIDDEN'`, `field_type='MANUAL'`, `provenance_type='SPECIALIST_OVERRIDE'`, `is_override_locked=True`, `override_lock_tier='SPECIALIST'`, `pending_approval_id=None`; emit **`fdi.override.applied`** (`R7`).
     - Material override / remap / conflict: keep current value untouched, set `pending_approval_id=approval_id`, emit **`fdi.approval.requested`** (`R7`).
     - Peer-approved override / remap / conflict (inside `/decide`): set `status='OVERRIDDEN'`, `provenance_type='SPECIALIST_OVERRIDE'`, `is_override_locked=True`, `override_lock_tier='PEER_DUAL_CONTROL'`, `pending_approval_id=None`; emit **`fdi.approval.decided`** + **`fdi.override.applied`**.
   - **H8 `EXCLUDE` Handling**: For `action == "EXCLUDE"`, locate the row's prior mapped `financial_state_id` + `contributed_value`, subtract its contribution (subject to materiality/peer-FS check), persist `row_mappings(action='EXCLUDE')` against that `financial_state_id`, and append WORM audit entry (if row was previously unmapped, record a WORM audit entry with `entity_type='ROW_EXCLUSION'`).
   - **A2/Q3 Synonym Promotion**: On `propose_synonym=True`, insert a `DRAFT` row into `fdi_core.canonical_fields` and create the `SYNONYM_PROMOTE` approval request with that real UUID as `target_entity_id`; in `/decide`, reject `SYNONYM_PROMOTE` with `409 SYNONYM_GOVERNANCE_INBOX_PENDING` ("Synonym promotion approval activates in Sprint 5 Governance Inbox").
   - **H1/R1 Stale Approval Detection -> Atomic `EXPIRED` + `409 STALE_APPROVAL`**:
     - On `POST /approvals/{id}/decide` (`decision="APPROVE"`):
       - Reject if case is `FROZEN` (`409 STALE_APPROVAL`).
       - `MATERIAL_OVERRIDE` (single field): verify live field value == `diff_summary["old_value"]`.
       - `MATERIAL_OVERRIDE` (`ROW_REMAP`): verify EVERY entry in `diff_summary["field_changes"]` matches live value.
       - `MATERIAL_OVERRIDE` (`CONFLICT_RESOLVE`): verify conflict card is still `OPEN` AND live field value matches `old_value`.
       - `TIER1_WAIVER`: verify check is still `FAILED`/`PENDING_WAIVER` with identical `residual` and input values (`§4.6`).
       - On any mismatch: atomically transition approval to **`EXPIRED`**, clear `financial_states.pending_approval_id`, append WORM audit entry, and raise `409 STALE_APPROVAL` with `extensions={"current_value": ..., "expected_old_value": ..., "current_case_row_version": ..., "refresh_required": True}`.
   - **§4.6 Waiver Binding & Invalidation**: Store `waived_residual` and `waived_input_values` in `validation_results.details` + populate `waived_by_actor_id`, `waiver_rationale`, `waived_at`, `waiver_document_id` (`M7`); during `_recalculate_case_periods`, automatically clear `WAIVED` -> `FAILED` if residual or inputs changed!
   - **Actual Roles & Real Entity UUIDs (`§4.3`, `M10`, `Low`)**: Pass actual `who_role` / `checker_role` (from `actor.roles` matching the authorized role) and real `financial_states.id` / `validation_results.id` UUIDs as `target_entity_id` / `entity_id`.
4. **Carry-Over, Missing-Docs & Verified Snapshots (`M2`, `M6`, `Q7`, `§4.2`)**:
   - **Carry-Over (`M2`, `B4`)**: Verify `latest.portfolio_id` matches `case.portfolio_id` AND `actor.allowed_portfolios` (uniform `404` on deny); persist carried cells with `field_type='CARRIED_OVER'`, `provenance_type='CARRIED_SNAPSHOT'`, `carried_from_snapshot_id=latest.snapshot_id`; emit `fdi.case.carry_over_applied`.
   - **Missing-Docs (`§4.2`)**: Enforce allowed state machine (`MISSING -> REQUESTED | RECEIVED | WAIVED`, `REQUESTED -> RECEIVED | WAIVED`), append WORM audit entry, validate `resolved_document_id` belongs to the same case.
   - **Snapshot Freeze (`M6`, `Q7`)**:
     - Lock case row `FOR UPDATE`, verify `row_version` matches `If-Match`, verify `status != 'FROZEN'`, verify 0 unwaived Tier-1 blockers, 0 open conflicts, 0 pending approvals.
     - Include `prev_snapshot_sha256` from latest counterparty snapshot in canonical payload before hashing and uploading S3 Object Lock (`GOVERNANCE`, 365 days) anchor.
     - Inside single UoW tx: insert `verified_snapshots` + `snapshot_anchors`, flip `cases.status = 'FROZEN'`, append WORM `SNAPSHOT_FREEZE` audit entry, write S3 audit anchor & insert `fdi_core.audit_anchors(upto_chain_seq, head_hash, s3_anchor_uri)` (`Q7`), append `fdi.snapshot.frozen` outbox event.

---

## Phase 4 — Auth Hardening, Balanced Step-Up MFA & Keycloak Polish
**Scope IDs**: `H7 (Option B)`, `R5b`, `R5c`, `M3 (fdi_scopes)`, `Q6 (404 vs 403)`, `§4.1 (Keycloak active-user check)`, `Low (bundle_override_actors)`

1. **Keycloak Admin Adapter (`src/fdi_core/adapters/live_infra_adapters.py` & `ports/memory_adapters.py`)**:
   - Remove `jwks_url` branch from `build_integration_client_representation` (`Q4/R5a`).
   - **R5b (Rotation Mapper Update)**: On `replace_existing=True` (`PUT /clients/{uuid}`), explicitly reconcile `fdi-audience`, `fdi-tenant_slug`, `fdi-allowed_portfolios`, `fdi-fdi_scopes` via `GET/PUT/POST /admin/realms/{realm}/clients/{uuid}/protocol-mappers/models` so updated portfolios/scopes always take effect in Keycloak 26!
   - **R5c (List & Disable)**: Implement `list_integration_clients(realm)` (filters `attributes["fdi.integration_client"] == "true"`) and `disable_integration_client(realm, client_id)` (`PUT` `enabled=False`).
   - **§4.1 (Active-User Check)**: Implement `is_user_active(realm, user_sub)` querying Keycloak admin user endpoint (`GET /admin/realms/{realm}/users/{sub}`) with an in-memory TTL cache (`<= 60s`), rejecting disabled/deleted users with `401 USER_INACTIVE` on `/approvals/{id}/decide` and `/cases/{id}/snapshots/freeze`.
2. **OPA Rego & Local Evaluator Parity (`infra/local/opa/policy.rego`, `infra/local/opa/policy_test.rego`, `src/fdi_core/security/auth.py`, `src/fdi_core/security/live_auth.py`)**:
   - Remove `materiality:configure` (`H4`).
   - **H7 Option B (Balanced Step-Up MFA)**: Split Admin actions so routine read/draft actions work on normal session while credential/egress mutations (`webhook:manage`, `machine_client:manage`) require `step_up_mfa_ok` in **both** `policy.rego` AND `evaluate_policy_local` AND `require_step_up_mfa(actor)` in routes (plus `/decide`, `/freeze`, `/exit-export`). Maker waiver/override submissions do **not** require step-up MFA.
   - **M3 (`fdi_scopes`)**: Parse `fdi_scopes` claim into `ActorPrincipal.fdi_scopes` in `validate_jwt_claims`; pass `actor.fdi_scopes` to OPA; map action→scope (`case:create` -> `cases:write`, `case:read` -> `cases:read`, `document:upload` -> `documents:upload`, `snapshot:read` -> `snapshots:read`, `job:read` -> `cases:read` or `jobs:read`) and require scope match for `INTEGRATION_CLIENT`.
   - **Low (`bundle_override_actors`)**: Pass `bundle_override_actors` through `_authorize()` and `evaluate_policy_local()` as well as `HttpOpaAuthorizer`.
   - **Q6 (Uniform `404` vs `403`)**: Return `404 RESOURCE_NOT_FOUND` on every object-level deny (portfolio wall mismatch, tenant mismatch on resource, child-object ownership mismatch) and `403 FORBIDDEN` strictly on role/permission/SoD denies (never leaking existence of another portfolio's case/snapshot/approval).
   - Update `infra/local/opa/policy_test.rego` with tests for balanced webhook/machine-client MFA, `fdi_scopes`, `bundle_override_actors`, and removal of `materiality:configure`.

---

## Phase 5 — IP-Pinned Temporal Webhook Relay & Secret Expiry (`Zero DDL`)
**Scope IDs**: `H5`, `H6/R2`, `R3/M4`, `R7`, `Low (NAT64/IPv4-mapped IPv6)`

1. **Real IP-Pinned SSRF-Safe Transport (`src/fdi_core/adapters/webhooks.py`)**:
   - Extend `BLOCKED_NETWORKS` with NAT64 `64:ff9b::/96` and `64:ff9b:1::/48`, plus unwrap IPv4-mapped IPv6 (`ip_obj.ipv4_mapped`) before checking all blocked/private ranges (`Low`).
   - Implement `_PinnedIpTransport` (wrapping `httpx.HTTPTransport` / `httpcore`) that resolves DNS once, validates **every** returned IP, connects directly to the pinned validated IP address while setting `Host: <orig_host>` and TLS `extensions={"sni_hostname": orig_host.encode("ascii")}` with `follow_redirects=False` (`H5`) — eliminating the DNS-rebinding TOCTOU window completely.
2. **Temporal Webhook Delivery & Secret Grace Expiry Workflows (`src/fdi_core/workflows/webhook_workflow.py` + `worker_main.py` + `live_infra_adapters.py`)**:
   - **`WebhookDeliveryWorkflow` (`R2/H6`)**:
     - Deterministic `workflow_id = f"fdi-wh-{event_id}-{subscription_id}"` (prevents duplicate dispatch).
     - Runs `deliver_webhook_activity` with Temporal `RetryPolicy(initial_interval=2s, backoff_coefficient=2.0, maximum_interval=60s, maximum_attempts=5)` using IP-pinned delivery + active/previous secrets from `SecretStorePort`.
     - Updates `outbox_events` (`DELIVERED` on 2xx; `DEAD_LETTER` after final retry exhaustion, recording `attempts` and `last_error`).
   - **`WebhookSecretExpiryWorkflow` (`R3/M4`)**:
     - Started on `POST /admin/webhooks/{subscription_id}/rotate-secret` with deterministic `workflow_id = f"fdi-wh-expire-{subscription_id}-{rotation_nonce}"`.
     - Sleeps 24 hours via Temporal durable timer (`workflow.sleep(timedelta(hours=24))`), then runs `clear_previous_webhook_secret_activity` clearing `previous_secret_ref = NULL` if it still matches the rotated-out ref.
   - **SSM Secret Path (`M4`)**: Key webhook secrets by `subscription_id` (`derive_secret_path(tenant_id, "webhooks", f"{subscription_id}_v{nonce}")`), never by `target_url` hash.
   - **Decoupled Dispatch (`H6`)**: Request handlers insert `outbox_events` inside the Phase 3 ACID UoW transaction and trigger Temporal workflow dispatch **after** transaction commit (never synchronous HTTP inside the request path, except explicit `POST /admin/webhooks/{id}/test-ping`).
   - Register both new workflows & activities in `EmbeddedTemporalWorkerRegistry` and `run_standalone_worker` (`worker_main.py`), plus add deterministic **Temporal Replayer test** (`tests/fdi_core/test_sprint45_temporal_replay.py`).

---

## Phase 6 — Standing Real-Postgres 16 + Keycloak 26 CI Gate & Final Verification
**Scope IDs**: `Q5`, `INC-22`, `90%+ coverage target`, all Major-gate negative tests

1. **Unit & Negative Test Expansion (`tests/fdi_core/test_sprint45_hardening.py` + updated `test_sprint4_analyst_trust.py`)**:
   - All renamed/added contract routes, `100%` `x-fdi-permission` OpenAPI assertion, `extra="forbid"` rejection, `Idempotency-Key` replay-before-`If-Match` (`200/201` + re-emitted `ETag` instead of `412`), `SYNTHETIC_MVP` allowlist guard on tenant creation & Tab 6 activation.
   - `B4` provenance & override-lock + re-extraction skip, `A4` auto conflict-card creation on conflicting second PDF, `H1/R1` stale approval -> `EXPIRED` + `409 STALE_APPROVAL` across single-field, `ROW_REMAP`, `CONFLICT_RESOLVE`, and `TIER1_WAIVER`, `§4.5` duplicate pending block, `§4.6` waiver invalidation on residual change, `§4.7` edit to `WAIVED`-check field requires peer approval, `H8` `EXCLUDE` deduction & real UUIDs, `A2/Q3` `canonical_fields` DRAFT + `409` on `SYNONYM_PROMOTE` decide.
   - `H5` **delivery-time DNS-rebinding negative test** (first resolve returns public IP at registration, re-resolve at delivery returns `169.254.169.254` / NAT64 `64:ff9b::a9fe:a9fe` -> blocked before connect), `H7` MFA negative tests on `POST/DELETE /admin/webhooks`, `/rotate-secret`, `POST /admin/machine-clients`, `/disable`, `M3` `fdi_scopes` deny test, `Q6` `404` vs `403` verification, `§4.1` inactive Keycloak user rejection on `/decide` & `/freeze`, `M8` direct tampered-payload hash-chain failure detection.
   - Temporal Replayer test for `WebhookDeliveryWorkflow` & `WebhookSecretExpiryWorkflow`.
2. **Real Postgres 16 (`fdi_app_rw`) + Keycloak 26 Integration Suite (`tests/fdi_core/test_sprint45_live_integration.py`)**:
   - Runs automatically when `FDI_INTEGRATION_POSTGRES_ADMIN_URL` / `FDI_INTEGRATION_KEYCLOAK_URL` are set (skipped cleanly in offline unit runs).
   - **Postgres 16 (`pgvector/pgvector:pg16`, Alembic `0001`+`0002`, executed strictly as `fdi_app_rw`)**:
     - `FORCE RLS` cross-tenant isolation negative across Sprint 4 tables.
     - WORM trigger (`trg_audit_chain`, `block_worm_mutation`) + `verify_audit_chain()` SHA-256 recomputation + `audit_anchors` write on freeze.
     - `B4` provenance columns (`OVERRIDDEN`, `SPECIALIST_OVERRIDE`, `is_override_locked`, `CARRIED_OVER`, `CARRIED_SNAPSHOT`) persisted & verified via SQL; re-extraction skips locked cell.
     - `H3` single-transaction rollback proof (forced mid-route failure rolls back financial state, audit log, and outbox together).
     - `H2` concurrent dual-thread `decide_approval` race: exactly 1 succeeds (`APPROVED`), 1 returns `409 ALREADY_DECIDED`.
     - `H1/R1` stale approval transitions to `EXPIRED` in Postgres and unblocks freeze gate.
   - **Keycloak 26 (`quay.io/keycloak/keycloak:26.0`)**:
     - Provision tenant realm + bank-system client via `KeycloakAdminRealmAdapter` (PEM RS256).
     - Mint real `private_key_jwt` assertion -> exchange at Keycloak `/token` -> verify live JWT via `KeycloakJwksActorResolver` against FastAPI.
     - Rotate key + update `allowed_portfolios` / `fdi_scopes` (`replace_existing=True`) -> fetch new token -> verify updated claims in live JWT (`R5b`).
     - List clients & disable client (`R5c`) -> verify token exchange fails.
     - Active-user introspection (`§4.1`): disable human user -> `/decide` rejects with `401 USER_INACTIVE`.
3. **Standing GitHub Actions CI Job (`.github/workflows/minor-gate.yml`)**:
   - Raise `--cov-fail-under=85` on `python-unit-and-lint` (targeting **`>= 90%`** locally & in CI).
   - Add standing `postgres-keycloak-integration` job using GitHub Actions `services:` (`pgvector/pgvector:pg16` + `quay.io/keycloak/keycloak:26.0`), executing Alembic `0001`+`0002`, creating `fdi_app_rw` & `fdi_onboarding`, and running `pytest tests/fdi_core/test_sprint45_live_integration.py -v` on every `fdi-core/**` push and PR (`Q5`, `INC-22`).
4. **Final Local Major-Gate Proof & Hand-Off**:
   - Run `ruff`, `mypy`, `pytest --cov=src/fdi_core` (confirming **`>= 90%`**), `opa test`, `export_openapi.py` + `git diff`, `oasdiff breaking` vs `origin/fdi-core/development`.
   - Present the **Sprint 4.5 Proof Report** and wait for explicit user approval before committing, pushing, running CI, and merging `4.5 -> Sprint 4 -> development`.

# Standalone FDI — `fdi_core` (`/fdi-core`) REST API & DTO Contracts (Consultation Draft)

> **Status**: **DRAFT FOR REVIEW & SIGN-OFF** *(Zero FastAPI routes or Pydantic DTOs have been coded yet. Legacy `/v1/...` routes stay frozen at `v1.0-baseline`.)*
> **Contract Standard**: **OpenAPI 3.1** (auto-exported to `contracts/openapi-fdi-core.yaml` + CI `oasdiff` gate + TypeScript client codegen for FDI Studio)
> **Aligned Blueprint**: [`docs/FDI_ARCHITECTURE_BLUEPRINT.md`](../FDI_ARCHITECTURE_BLUEPRINT.md)

---

## 1. Cross-Cutting Contract Standards (Applies to Every `/fdi-core` Route)

### A. Required & Standard HTTP Headers
| Header | Requirement | Purpose |
|---|---|---|
| `Authorization: Bearer <jwt>` | **Required on all routes** (except `/fdi-core/health/live`) | Issued by tenant's **Keycloak Realm**; carries `sub`, `tenant_slug`, `role`, `portfolio_ids`. |
| `Idempotency-Key: <uuid-v4>` | **Mandatory** on `POST /fdi-core/cases`, `/fdi-core/cases/{id}/documents`, `/fdi-core/cases/{id}/snapshots/freeze`, `/fdi-core/approvals/{id}/decide` | Prevents duplicate Docling/LLM runs or double freezes on retries (24h TTL; returns `409 Conflict` if reused with a different payload). |
| `X-Correlation-ID` / `traceparent` | Auto-generated if omitted; echoed in all responses | Propagated end-to-end across `FastAPI → Temporal → Apache KIE DMN → Modal` and CloudEvents. |

### B. 4-Role RBAC Matrix (Enforced by OPA)
| Role Code | Display Title | Core Permissions |
|---|---|---|
| `FINANCIAL_SPECIALIST` | **Financial Specialist** | Open cases, upload docs, trigger jobs, remap/split rows, resolve conflicts, apply 5-W overrides, toggle Policy Overlay view, freeze Verified Snapshots. |
| `ADMIN` | **Admin** *(Maker)* | Run 6-tab Tenant Onboarding, configure Storage & 4 AI endpoints, trigger `/warmup`, draft Neutral/Policy DMN edits, draft Prompt/Synonym updates, view Vulnerability/SBOM & KPIs. **Cannot approve own drafts.** |
| `CREDIT_RISK_OFFICER` | **Credit Risk Officer** *(Checker)* | Inspect diff reports & visual DMN diffs in Approval Inbox; **Approve / Reject** DMN edits, Policy Packs, Prompts, Synonyms, and material overrides (`actor_id != maker_id`). |
| `AUDITOR` | **Auditor** | Strict read-only access to cases, WORM 5-W audit logs, Verified Snapshots, DMN versions, SBOM/CVE portal, and 1-click compliance/exit exports. |

### C. Uniform Error Envelope (RFC 9457 `application/problem+json`)
```json
{
  "type": "https://fdi.internal/errors/ai-endpoint-unavailable",
  "title": "AI Endpoint Temporarily Unavailable",
  "status": 503,
  "detail": "Modal PARSER endpoint exceeded 180s cold-start wait window.",
  "error_code": "AI_ENDPOINT_UNAVAILABLE",
  "correlation_id": "01JGQ9M8K2...",
  "retry_after_seconds": 30
}
```
Standard `error_code` values: `AI_ENDPOINT_UNAVAILABLE`, `AI_ENDPOINT_WARMING`, `TIER1_BLOCKERS_OPEN`, `MAKER_CHECKER_VIOLATION`, `NATURAL_PERSON_BLOCKED`, `EGRESS_POLICY_VIOLATION`, `IDEMPOTENCY_PAYLOAD_MISMATCH`, `DMN_VALIDATION_FAILED`, `WORM_IMMUTABLE`.

---

## 2. Outbound Event Catalog (CloudEvents v1.0 — HMAC-SHA256 Signed)

Delivered via `EventDeliveryPort` (Transactional Outbox + Temporal retries; HTTP headers `X-FDI-Signature: sha256=...` and `X-FDI-Timestamp`):

| Event `type` | Trigger | Key `data` Fields |
|---|---|---|
| `fdi.job.warming_up` | Pre-flight detected cold Modal endpoint | `job_id`, `case_id`, `cold_roles[]`, `estimated_wait_s` |
| `fdi.job.completed` | Ingestion + DMN evaluation finished | `job_id`, `case_id`, `document_id`, `tier1_blockers`, `open_conflicts` |
| `fdi.job.failed` | Terminal error or warmup cap exceeded | `job_id`, `case_id`, `error_code`, `step` |
| `fdi.snapshot.frozen` | Specialist sealed Verified Snapshot | `snapshot_id`, `counterparty_id`, `case_id`, `periods[]`, `payload_sha256`, `s3_anchor_uri` |
| `fdi.approval.requested` | Admin submitted draft for 4-eyes sign-off | `approval_id`, `request_type`, `maker_actor_id`, `target_entity_id` |
| `fdi.approval.decided` | Credit Risk Officer approved or rejected | `approval_id`, `status`, `checker_actor_id`, `activated_version` |
| `fdi.cve.detected` | Scheduled scan found Critical/High CVE | `cve_id`, `severity`, `service`, `package`, `fixed_version`, `sla_due_date` |

---

## 3. Complete `/fdi-core` Endpoint Groups & DTO Contracts (9 Groups)

### Group 1 — Tenant Onboarding (6-Tab Wizard) & Tenant Config (`ADMIN`)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `POST /fdi-core/admin/onboarding/tenants` | **Tab 1**: Initialize tenant (`ONBOARDING`) with immutable `tenant_slug` | Req: `{ tenant_slug, legal_name, country_code, idp_protocol, idp_issuer_url, client_id, client_secret_ref, role_claim_map, sod_enforced, data_residency_mode }`<br>Res `201`: `{ tenant_id, tenant_slug, status: "ONBOARDING", keycloak_realm, temporal_namespace }` |
| `PUT /fdi-core/admin/onboarding/storage` | **Tab 2**: Bind/auto-create `StoragePort` repository | Req: `{ provision_mode, provider, repository_name, region, endpoint_url?, base_prefix, kms_key_arn?, object_lock_mode?, credential_ref }`<br>Res `200`: `{ storage_config_id, connection_verified: true, tested_at }` |
| `PUT /fdi-core/admin/onboarding/ai-endpoints/{role}` | **Tab 3**: Configure 1 of 4 roles (`PARSER` \| `LLM` \| `VLM` \| `EMBEDDING`) | Req: `{ provider_type, endpoint_url, model_id, compute_tier, timeout_s, max_cold_start_wait_s, options, api_key_ref, hmac_secret_ref? }`<br>Res `200`: `{ config_id, endpoint_role, egress_check: "PASSED", license_check: "APACHE_2_0_OR_MIT" }` |
| `PUT /fdi-core/admin/onboarding/defaults` | **Tab 4**: Accounting GAAP, currency, webhook allow-list & seed neutral DMN/prompts | Req: `{ primary_gaap, default_currency, fiscal_year_convention, webhook_url?, webhook_secret_ref?, webhook_allowlist[] }`<br>Res `200`: `{ seeded_fields: 53, neutral_dmn_id, prompt_pack_version: "1.0" }` |
| `POST /fdi-core/admin/onboarding/policy-bundle` | **Tab 5 (Optional)**: Upload Policy PDFs (+ optional `.dmn`) to populate `policy_rag_chunks` via `BAAI/bge-m3` | Req: `multipart/form-data` (`files[]`, `pack_code`, `version`, `dmn_xml?`)<br>Res `202`: `{ policy_pack_id, rag_job_id, approval_request_id? }` |
| `POST /fdi-core/admin/onboarding/activate` | **Tab 6**: Trigger Temporal Go-Live Verification Gate (`ONBOARDING → ACTIVE`) | Res `200`: `{ status: "ACTIVE", checks: { rls_isolation: "PASS", storage_probe: "PASS", neutral_dmn_golden: "PASS", worm_audit: "PASS" } }` |

### Group 2 — Counterparties & Multi-Year Carry-Over (`FINANCIAL_SPECIALIST`, `AUDITOR` read)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `POST /fdi-core/counterparties` | Register corporate counterparty *(blocks natural persons)* | Req: `{ external_ref?, legal_name, entity_type: "CORPORATE", registration_number?, company_registration_date?, country_code, nace_code?, portfolio_id? }`<br>Res `201`: `CounterpartyDTO` |
| `GET /fdi-core/counterparties/{id}/snapshots` | List prior Verified Snapshots available for carry-over | Res `200`: `{ counterparty_id, snapshots: [{ snapshot_id, case_id, periods_covered[], sealed_at, payload_sha256 }] }` |
| `GET /fdi-core/cases/{case_id}/carry-over/preview` | Preview period-by-period fill plan (`Snapshot → Attached Doc → Missing`) | Res `200`: `{ periods: [{ period_label, source: "VERIFIED_SNAPSHOT" \| "CASE_DOCUMENT" \| "MISSING", snapshot_id?, field_count }] }` |
| `POST /fdi-core/cases/{case_id}/carry-over/apply` | Apply selected prior Verified Snapshot periods into current case | Req: `{ snapshot_id, periods_to_import[] }`<br>Res `200`: `{ imported_fields, carried_periods[] }` |

### Group 3 — Cases, Document Intake & Durable Jobs (`FINANCIAL_SPECIALIST`)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `POST /fdi-core/cases` *(Idempotent)* | Open a new multi-year review case | Req: `{ counterparty_id, external_case_ref?, requested_periods[], overlay_enabled?: false, case_inputs? }`<br>Res `201`: `CaseDTO` |
| `POST /fdi-core/cases/{case_id}/documents` *(Idempotent)* | Upload document (Cat 1–5) & launch Temporal ingestion workflow | Req: `multipart/form-data` (`file`, `doc_category`, `doc_class?`, `assurance_type?`, `scenario?`) — *never accepts caller S3 bucket/key*<br>Res `202`: `{ document_id, job_id, status: "QUEUED", correlation_id }` |
| `GET /fdi-core/jobs/{job_id}` | Poll job progress (strictly `FORCE RLS` tenant-scoped) | Res `200`: `{ job_id, case_id, status: "WARMING_UP" \| "PARSING" \| ..., current_step, progress_pct, heartbeat_at, error_code? }` |
| `GET /fdi-core/cases/{case_id}/missing-documents` | List missing periods/categories & chaser status | Res `200`: `{ missing_docs: [{ id, period_label, required_doc_category, reason, status }] }` |

### Group 4 — Financial Spread, Neutral Health vs. Policy Overlay (`FINANCIAL_SPECIALIST`, `AUDITOR` read)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `GET /fdi-core/cases/{case_id}/financials` | Full multi-year spread (53 core fields + provenance bboxes + `C-01..C-14` + DMN ratios) | Query: `?include_overlay=false\|true&scenarios=ACTUAL,INTERIM`<br>Res `200`: `{ case_id, periods[], fields: { [field_id]: { [period_id]: CellValueDTO } }, checks: CheckResultDTO[], neutral_ratios: RatioDTO[], policy_overlay?: { policy_pack_version, ratios: RatioDTO[], exemptions[] }, tier1_blocker_count }` |
| `PATCH /fdi-core/cases/{case_id}/overlay` | Toggle Neutral Health View vs. Active Bank Policy Overlay | Req: `{ overlay_enabled: true \| false, case_inputs? }`<br>Res `200`: `{ overlay_enabled, pinned_policy_pack_version, recalculated_at_ms }` *(evaluates Apache KIE DMN in ~5–15ms)* |
| `POST /fdi-core/cases/{case_id}/search` | Hybrid `pgvector` (`BAAI/bge-m3`) + FTS search across case notes & narratives | Req: `{ query, period_labels?, top_k?: 8 }` *(returns `503 + Retry-After` if embedding endpoint is cold)*<br>Res `200`: `{ hits: [{ chunk_id, document_id, page_start, bboxes, snippet, score }] }` |

### Group 5 — Row-Level Remap, Conflict Cards, Exceptions & 5-W Overrides (`FINANCIAL_SPECIALIST`)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `GET /fdi-core/cases/{case_id}/documents/{doc_id}/rows` | Inspect raw extracted table rows + current canonical mapping + unmapped residuals | Res `200`: `{ tables: [{ table_ref, statement_type, rows: [{ row_id, label_orig, values, bbox, mapped_field_id?, action, confidence }] }] }` |
| `POST /fdi-core/cases/{case_id}/rows/remap` | Remap, split (`weight_pct`), combine, or exclude raw rows → instant DMN recalc | Req: `{ operations: [{ table_row_id, action: "MAP"\|"SPLIT"\|"COMBINE"\|"EXCLUDE", target_field_id?, weight_pct? }], rationale, propose_synonym_promotion?: false }`<br>Res `200`: `{ updated_states[], recalculated_ratios[], synonym_approval_id? }` |
| `GET /fdi-core/cases/{case_id}/conflicts` & `POST /fdi-core/cases/{case_id}/conflicts/{cid}/resolve` | View & resolve multi-document Conflict Cards (showing all candidate docs, pages, bboxes & confidences) | Resolve Req: `{ chosen_candidate_idx, rationale }`<br>Res `200`: `{ conflict_id, status: "RESOLVED", updated_state, audit_entry_hash }` |
| `POST /fdi-core/cases/{case_id}/overrides` | Apply **5-W Override Lock** on a cell *(materiality threshold triggers 4-eyes check)* | Req: `{ period_id, field_id, new_value, rationale, evidence_ref? }`<br>Res `200` / `202`: `{ state_id, is_override_locked: true, materiality_approval_id?, audit_entry_hash }` |
| `POST /fdi-core/cases/{case_id}/exceptions/{check_id}/waive` | Waive a Tier 2 warning (or submit Tier 1 exception waiver) with mandatory 5-W rationale | Req: `{ rationale, supporting_doc_id? }`<br>Res `200`: `{ check_id, status: "WAIVED", audit_entry_hash }` |
| `GET /fdi-core/cases/{case_id}/audit-trail` | Read-only hash-chained 5-W audit log (`FINANCIAL_SPECIALIST`, `CREDIT_RISK_OFFICER`, `AUDITOR`) | Res `200`: `{ chain_verified: true, entries: [AuditEntryDTO] }` |

### Group 6 — Verified Snapshots & 1-Click Exit Export (`FINANCIAL_SPECIALIST`, `AUDITOR`)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `POST /fdi-core/cases/{case_id}/snapshots/freeze` *(Idempotent)* | Freeze immutable Verified Snapshot (**blocked with `422 TIER1_BLOCKERS_OPEN` if any Tier 1 blocker or open conflict remains**) | Req: `{ signoff_note? }`<br>Res `201`: `{ snapshot_id, snapshot_version, payload_sha256, s3_anchor_uri, sealed_at }` |
| `GET /fdi-core/snapshots/{snapshot_id}/export` | Download full audit pack (JSON + Excel spread + PDF evidence references + DMN XML snapshot) | Query: `?format=json\|xlsx\|bundle_zip`<br>Res `200`: Signed download / stream |
| `POST /fdi-core/admin/exit-export` | DORA 1-click full tenant exit export *(requires step-up MFA + 4-eyes approval)* | Res `202`: `{ export_job_id, approval_request_id }` |

### Group 7 — Admin Studio: Unified DMN Models, Policy Packs & Prompt Registry (`ADMIN`)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `GET /fdi-core/admin/dmn-models` & `POST /fdi-core/admin/dmn-models/draft` | List Neutral Health / Policy Overlay `.dmn` models (with immutable IFRS defaults) & save a draft (via Simple Formula Form or `@kie-tools/dmn-editor`) | Draft Req: `{ model_key, layer, version, dmn_xml }`<br>Res `201`: `{ dmn_model_id, xml_sha256, status: "DRAFT" }` |
| `POST /fdi-core/admin/dmn-models/{id}/dry-run` | Run Apache KIE DMN unit + Golden Test-Vector dry-run returning before/after diff | Res `200`: `{ passed: true, vectors_tested, diffs: [{ vector_id, ratio_id, before, after }] }` |
| `POST /fdi-core/admin/dmn-models/{id}/submit` | Submit verified DMN draft to **Credit Risk Officer** Approval Inbox | Res `202`: `{ approval_request_id, status: "PENDING_APPROVAL" }` |
| `POST /fdi-core/admin/prompts/draft` / `/{id}/evaluate` / `/{id}/submit` / `/{id}/rollback` | Full immutable DB Prompt Registry lifecycle (Golden-Filing eval + Red-Team + 4-eyes promotion + 1-click rollback) | Standard draft/eval/approval DTOs |

### Group 8 — 4-Eyes Approval Inbox (`CREDIT_RISK_OFFICER` decides; `ADMIN`/`AUDITOR` read)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `GET /fdi-core/approvals/pending` | List pending 4-eyes requests (DMN edits, Policy Packs, Prompts, Synonyms, Material Overrides) | Res `200`: `{ items: [{ approval_id, request_type, maker_actor_id, created_at, diff_summary }] }` |
| `POST /fdi-core/approvals/{id}/decide` *(Idempotent)* | Approve or Reject (`OPA` + Postgres `CHECK` enforce `actor_id != maker_actor_id` and role = `CREDIT_RISK_OFFICER`) | Req: `{ decision: "APPROVED" \| "REJECTED", rationale }`<br>Res `200`: `{ approval_id, status, activated_version?, audit_entry_hash }` |

### Group 9 — AI Warmup, Security/SBOM Vulnerability Portal & KPIs (`ADMIN`, `AUDITOR` read)
| Method & Route | Purpose | Key Request / Response DTOs |
|---|---|---|
| `POST /fdi-core/admin/ai-endpoints/warmup` | **Manual on-demand** parallel warmup of all 4 Modal endpoints (`PARSER`, `LLM`, `VLM`, `EMBEDDING`) | Req: `{ roles?: ["PARSER","LLM","VLM","EMBEDDING"] }`<br>Res `202`: `{ warmup_id, status: "WARMING" }` |
| `GET /fdi-core/admin/ai-endpoints/status` | Poll live readiness of all 4 endpoints | Res `200`: `{ endpoints: [{ role, model_id, status: "COLD"\|"WARMING"\|"READY", last_warmed_at }] }` |
| `GET /fdi-core/admin/security/vulnerabilities` & `/sbom` | Built-in Vulnerability & CycloneDX SBOM/AI-BOM monitor (Dependency-Track / Trivy / OSV-Scanner) | Res `200`: `{ summary: { critical, high, medium, low }, findings: [{ cve_id, severity, service, package, fixed_version, sla_due_date, vex_status }] }` |
| `GET /fdi-core/admin/metrics/kpis` | Time-to-spread, auto-accept accuracy, override rate, cold-start wait metrics | Query: `?from=...&to=...`<br>Res `200`: `KpiSummaryDTO` |

---

## 4. Key Review Questions Before Generating `contracts/openapi-fdi-core.yaml`

1. **Route Granularity**: Does splitting Group 1 (6-Tab Onboarding) into one endpoint per tab fit how you want the Admin Studio Wizard to save & validate progress step-by-step?
2. **Materiality Dual-Control Threshold**: For Group 5 (`POST /fdi-core/cases/{case_id}/overrides`), what default threshold should trigger Credit Risk Officer dual-control before snapshot freeze (e.g., override delta `> 10%` on `revenue`, `ebitda`, `totalEquity`, or `totalDebt`)?
3. **Sync vs. Async Policy Toggle**: Confirm `PATCH /fdi-core/cases/{case_id}/overlay` should run synchronously (calling local Apache KIE DMN in ~5–15ms and returning updated ratios immediately).

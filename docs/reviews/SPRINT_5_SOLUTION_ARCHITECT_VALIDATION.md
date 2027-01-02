# Sprint 0–5 Solution Architect Validation — Standalone FDI (`fdi_core`)

> **Scope**: Branch `fdi-core/sprint-05-governance` @ `44e3ef4` (Sprint 5 feature commit `91d54f2` + `1a090d5` INC-21 pgvector fix + `44e3ef4` INC-23 static guards, on top of `fdi-core/development` @ `f144909`), validated against the locked product principles in `docs/FDI_STANDALONE_PRODUCT_PLAN.md`, `docs/FDI_ARCHITECTURE_BLUEPRINT.md` (§3D, §9) and `docs/SPRINT_PLAYBOOK.md` (Sprints 0–5 + carried-forward items).
> **Mode**: Review only. No code changes.
> **Date**: 2026-12-31 (first pass on `91d54f2`); re-validated 2027-01-02 on `44e3ef4`. The two follow-up commits change only one SQL operator, static guards, CI mypy scope and docs. **None of the gaps below is closed by them.**

---

## 1. Verdict

**Do not tag `sprint-05-done`. The platform shell is strong; the product core does not yet work.**

- **Strong (keep)**: Postgres schema hardening (composite tenant FKs, `FORCE RLS`, WORM + hash chain + anchors), hexagonal ports, Temporal workflows with replay tests, presigned S3 intake, cold-start controls, `If-Match`/idempotency, analyst-trust loop (remap/split/combine/exclude, conflict cards, cell locks, peer approval, carry-over, freeze), the 21-ratio neutral IFRS DMN, OPA SoD policy, and disciplined incident logging.
- **Not working**: The core value proposition is *"convert messy multi-year European PDFs into verified, source-cited figures."* **No real document-to-numbers path has ever been demonstrated.** Every "E2E" proof (Sprint 3, 3.5) replaced the parser, LLM, VLM and embedder with test doubles defined inside the verifier script. The production parser adapter calls a bespoke `/parse` service that does not exist in the repo, and the working v1 extraction code in `src/fin` is not used.
- **Principle deviations**: Several locked principles are breached in code, not merely incomplete: the neutral-reference vocabulary (overlay emits `PASS/BREACH` verdicts), the *single shared execution engine* (a parallel Python ratio engine silently ignores DMN XML edits in the default runtime), *policy-agnostic rules* (overlay is `Policy_v1.63` hard-coded) and *immutable Policy Packs* (an ACTIVE pack's DMN can be swapped without four-eyes).
- **CI**: Since the first pass the branch has been pushed, and GitHub Actions now passes against real Postgres 16 + Keycloak 26. That is real progress on infrastructure confidence, but it does not touch the product-core gaps below.
- **Repeat pattern**: The Sprint 0–3 review flagged that sprints were closed on in-memory or simulated adapters. Sprint 5 repeats that pattern. Policy RAG "BGE-M3" uses hash embeddings, "LLM-synthesized" profiles use no LLM, Dependency-Track always returns an empty list, crypto-shred is a hard-coded `True`, and country packs are "Golden-Vector tested" against Python rather than the DMN. None of these shortcuts is marked TODO.

## 2. What I Ran

| Check | Result |
|---|---|
| Clone + all branches | OK (8 remote branches, tags `sprint-00-done` … `sprint-04.5-done`) |
| `ruff check src/fdi_core tests/fdi_core` | **0 errors** |
| CI pytest set (14 files, Python 3.13 venv) | **63 passed / 4 failed, 91% coverage**. All 4 failures are Temporal time-skipping tests that could not download the Temporal test server through the corporate proxy (environmental, not code). The tracker claims 67/67, which is plausible. |
| Real Postgres / Keycloak (GitHub Actions) | `91d54f2` Minor Gate **failed** (run `52930606048`); fixed by `1a090d5`. Run `52931815972` **green**: 67/67 unit tests and 4/4 real Postgres 16 + Keycloak 26 integration tests, incl. `test_sprint5_real_postgres16_alembic_0003_policy_v163_rag_overlay_prompts_and_rls`. Run `53330569902` on `44e3ef4` was in progress at review time. Caveat: the real-DB test covers one scenario path. The "100% coverage" on `postgres_governance_repo.py` still comes from a monkeypatched fake connection. |
| Java KIE DMN | Not available locally (no Docker/Java). CI **builds** the ARM64 DMN image but never starts it or evaluates any `.dmn` against golden vectors. |

Green tests here prove that the **in-memory model is internally consistent**. They do not prove the product works.

---

## 3. Scorecard vs Locked Principles

| # | Locked principle (source) | Status | Key evidence |
|---|---|---|---|
| P1 | **Unstructured financial truth**: messy EU PDFs → figures (Plan §1, §3C) | **NOT MET** | `adapters/ai_http_adapters.py:164-227` expects a non-existent `/parse` service returning pre-mapped tables; `HttpsVlmGateway` never called (no scanned-PDF path); `tests/fdi_core/verify_sprint35_live.py:124-225` regex parser with fabricated bboxes (`x0=40, y0=80+row*10`), hard-coded periods `{"2025","2024"}`, exact-dict "LLM" with fixed 0.99 confidence; `src/fin` unused |
| P2 | **Accounting-verified lineage**: cell-to-page provenance, confidence (Plan §1, §3G) | **PARTIAL** | Provenance + locks persisted (good). Confidence bands `<0.70 / 0.70–0.89 / ≥0.90` **not implemented**: LLM confidence is ignored and every row becomes `POPULATED` (`workflows/activities.py:281-287, 497-503`). Freeze is not blocked on low confidence. |
| P3 | Correct numbers | **NOT MET** | `scale` (thousands/millions) is stored but never applied (`activities.py:294, 538`), so ratios can be off by 1000×. No NL number normalisation (`1.234,5`, brackets). `periodDays=365` is hard-coded. The prior period is simply the previous sorted label. |
| P4 | **Hard boundary — no verdicts**; overlay shows `Within/Outside Reference` + `NOT_APPLICABLE (Exempt)` with citation (Plan §1.4, §3F.3) | **NOT MET** | `policy-overlay-template.dmn:121-278` emits `threshold_verdict: PASS/ADVISORY/BREACH`; DB CHECK at `0001_create_fdi_core_schema.py:940`; Champion/Challenger "band flips" `PASS↔BREACH` (`benchmark_and_prompts.py:479-483`). Blueprint §3D.1/§9D contradict the product plan. The neutral view itself is clean. |
| P5 | 21 universal + 5 policy-only ratio split (Plan §3F.1) | **PARTIAL** | 21 ratios are in neutral DMN with no leakage (good). **`BCR_PROJECTED` is missing** from all DMNs and Python; an extra `DEBT_TO_EBITDA_POLICY` exists instead. |
| P6 | **Single shared execution engine** (Plan §3H.3 Layer 4) | **NOT MET** | Python duplicate of all ratios/overlays (`validation/neutral_reference.py`, `baseline_packs.py:293-640`). `LocalReferenceDmnAdapter.evaluate_dmn` (`kie_dmn_adapter.py:317-351`) ignores the XML and dispatches by model name, so edited DMN gives unchanged results and an empty impact diff. This is the default runtime (`config.py:13 runtime_mode="memory"`). |
| P7 | 4-layer formula consistency gate + Admin Formula Studio, defaults visible, revert (Plan §3H.3, §3F.2) | **NOT MET** | No AST/DAG cycle detection and no unit/dimension checks. "Validation" is XML parse + decision count (`kie_dmn_adapter.py:293-315`). There is no Formula Studio, custom-field API or revert; only raw DMN XML drafts. |
| P8 | **Policy-agnostic generic rule framework**, declarative `EXEMPT_IF` (Plan §3H.1-2) | **NOT MET** | The overlay "template" is Policy_v1.63 literals (BCR 1.10/1.20, leverage 3/4/5, UWC-06 25%, 18/24 m, 3 y). The only exemption is hard-coded `isFactoringOnly`. Positive-path default (no exemptions without a pack) is correct. |
| P9 | C-01..C-14 locked & tiered (Plan §3G) | **PARTIAL** | Tier-1 set is correct. **C-13/C-14 are `TIER3_INFO`** (`checks.py:36-37`) but the plan says Tier 2. `CHECK_SEVERITY` is a mutable dict. |
| P10 | **Immutable versioned Policy Packs**, hierarchy, `POLICY_CONFLICT`/`UNDEFINED`, clause diff, pinning (Plan §3D) | **NOT MET** | `POST /policy-packs/{id}/confirm` has no status guard and swaps `dmn_model_id` even on ACTIVE packs (`routes_sprint5.py:958-980`, unconditional UPDATE `postgres_governance_repo.py:509-516`). There is no layer hierarchy, `effective_to`, `SUPERSEDED/TEST_PROXY`, cross-doc precedence, `POLICY_CONFLICT` or clause diff. Policy → DMN compilation is manual XML upload. |
| P11 | Specialist single toggle, **no version picker**, pin at case creation (Plan §3F.3) | **NOT MET** | `CaseOverlayPatchRequest.policy_pack_id` is a picker (`schemas/governance.py:268-271`). `get_active_policy_overlay_dmn` accepts any pack id, **including DRAFT** (`postgres_governance_repo.py:307-319`), so a Specialist can run unapproved policy. Pinning happens on toggle, not case creation. Overlay/`case_inputs` changes are unaudited. |
| P12 | Assurance-tier precedence, clean upgrade, Higher-Trust prompt (Plan §3E) | **PARTIAL** | Conflict cards + cell locks are real. Tiers are hard-coded 2/3 and the recommendation is always the older value (`activities.py:359-377`). No assurance tier or document-class metadata on upload. |
| P13 | Doc class ⟂ period metadata decoupling (Plan §3C, locked) | **NOT MET** | Upload carries only `scenario` (`schemas/ingestion.py:84`). |
| P14 | Verified Snapshot pins docs, formula, policy pack (Plan §3G.2) | **PARTIAL** | Freeze is blocked on Tier-1/conflicts/pending approvals (good). `policy_pack_id` column is never written (`postgres_analyst_repo.py:878-890`). Document ids/hashes and overlay DMN are not pinned, so a frozen case is **not reproducible**. |
| P15 | Remap/split/combine/exclude + **unmapped residual line** (Plan §3I) | **MOSTLY MET** | All actions are real; `UNMAPPED_RESIDUAL` has no logic or API. |
| P16 | Counterparty carry-over (Plan §3J) | **MET** (in-memory/unit level) | `routes_sprint4.py:2534-2700` |
| P17 | 4-role RBAC + Maker-Checker + Auditor 1-click export JSON/Excel/PDF (Plan §2.4) | **PARTIAL** | Roles drifted to ADMIN/CRO/FS/AUDITOR + peer-FS (playbook) vs plan's "Risk/Policy Approver". ADMIN/CRO exclusivity only in OPA, not DB. No Maker-Checker toggle for small tenants. Audit export is JSON only, without old/new values or citations; no PDF; Auditor lacks `snapshot:read`/`policy_pack:read`. |
| P18 | `CONFIG_CHANGE` 4-eyes post go-live (Sprint 5 carried) | **PARTIAL** | Webhook create/update and machine-client create are **not gated**. The `AI_ENDPOINT` apply path is dead (`diff["role"]` never set). Generic config-change payloads skip egress/SSRF validation. |
| P19 | Zero-retention / data-sovereignty controls on AI egress (Plan §2.2) | **NOT MET** | `egress_check_status` / `license_check_status` hard-coded `"PASSED"` (`main.py:622,670`; `postgres_repos.py:454`). No zero-retention contract assertion. Full PDF is base64'd to the endpoint. |
| P20 | NL/UK/DE curated baseline packs, Golden-Vector tested (Blueprint §9) | **PARTIAL** | Size thresholds are correct (BW2 2:396, HGB §267, CA2006). Ratio blocks are **byte-identical to IFRS**; there are no jurisdiction golden vectors and none of the 5 DMNs has run on KIE in CI. `garantievermogen` sets a flag only. Upgrade drops tenant edits and skips the dry-run gate. Migration 0003 `ON CONFLICT DO UPDATE` mutates "immutable" template versions. |
| P21 | Multilingual Policy RAG (BGE-M3) + Regulatory Reference RAG | **STUB** | `deterministic_hash_embedding` labelled `"BAAI/bge-m3"` (`benchmark_and_prompts.py:605,671`). Regulatory RAG is a keyword match with a fixed 0.45 score. A failed parse indexes a placeholder page and reports COMPLETED (`governance_workflows.py:144-156`). Confirm trusts client `inline_text_pages` and never verifies the S3 object or its SHA. |
| P22 | SBOM / Dependency-Track, DORA exit, offboard saga | **STUB / PARTIAL** | Vulnerabilities always `[]`; SBOM is a hard-coded list. DORA bundle has ids/counts only and ignores `include_documents`. Offboard is synchronous, `dek_crypto_shredded=True` is hard-coded, and the second operator is self-declared. |
| P23 | Encryption of WORM `*_enc` columns (deferred to Sprint 7) | **RISK** | Plaintext UTF-8 is written today. These rows are immutable, so anything written before encryption ships can never be encrypted retroactively. The `SYNTHETIC_MVP` guard mitigates this only while it holds. |
| P24 | Live runtime must not silently degrade | **RISK** | Live mode with missing DB URLs falls back to the in-memory container (`main.py:1760-1763`). `AppContainer.__post_init__` defaults governance to an in-memory repo. |

---

## 4. Gap Register (Prioritised)

### P0 — Product does not work / principle breach (block Sprint 6 UI)
| ID | Gap | Principle |
|---|---|---|
| G-01 | No real parser/table extraction; no scanned-PDF/VLM path; `src/fin` not reused | P1 |
| G-02 | Scale not applied; no NL/EN number normalisation; naive period logic | P3 |
| G-03 | Mapping is one unvalidated LLM call: no synonym pre-match (NL/EN packs seeded but unused), field ids not validated against canonical list, confidence discarded | P1/P2 |
| G-04 | Confidence bands (Tier 1/2/3 queue on confidence) absent; freeze not blocked on `<0.70` required fields | P2/P14 |
| G-05 | Python shadow engine; local adapter ignores DMN XML; no CI parity against real KIE for any `.dmn` | P6 |
| G-06 | Overlay emits `PASS/ADVISORY/BREACH`; needs `WITHIN_REFERENCE / OUTSIDE_REFERENCE / NOT_APPLICABLE_EXEMPT` + clause/page citation, in DMN, DB CHECK, repo and benchmark diff | P4 |
| G-07 | Policy-pack immutability bypass (`/confirm` on ACTIVE) + DRAFT pack runnable via overlay toggle (policy shopping) | P10/P11 |
| G-08 | Snapshot does not pin policy pack, overlay DMN or source document hashes (not reproducible) | P14 |

### P1 — Locked MVP scope missing
| ID | Gap | Principle |
|---|---|---|
| G-09 | Document class ⟂ period metadata; assurance tier tagging; tier precedence, clean-upgrade, Higher-Trust prompt | P12/P13 |
| G-10 | 4-layer formula gate (AST + DAG cycles, units/dimensions) + Formula Studio API (defaults visible, custom fields, revert) | P7 |
| G-11 | Declarative rule model (`EXEMPT_IF`, threshold bands, floors, staleness) as data, not FEEL literals; add `BCR_PROJECTED` | P5/P8 |
| G-12 | Policy pack model: layer hierarchy, `effective_to`, `SUPERSEDED/TEST_PROXY`, `POLICY_CONFLICT`/`POLICY_UNDEFINED` detection, clause/page diff | P10 |
| G-13 | Pin pack at case creation; remove `policy_pack_id` from specialist toggle; audit overlay + `case_inputs` changes | P11 |
| G-14 | `CONFIG_CHANGE` 4-eyes for webhook/machine-client create/update/rotate; fix `AI_ENDPOINT` apply; SSRF-validate generic payloads | P18 |
| G-15 | Real BGE-M3 embeddings, multilingual FTS, no silent placeholder COMPLETED, verify S3 object + SHA on confirm, drop public `inline_text_pages` | P21 |
| G-16 | Auditor export: values + citations, XLSX + PDF, snapshot/pack read rights; DB-level ADMIN/CRO exclusivity; Maker-Checker toggle | P17 |
| G-17 | Re-tier C-13/C-14 to Tier 2; freeze `CHECK_SEVERITY`; unmapped residual line | P9/P15 |
| G-18 | AI egress controls: real egress/licence checks, zero-retention attestation per endpoint, EU-region assertion | P19 |

### P2 — Overstated Sprint 5 deliverables / hygiene
| ID | Gap |
|---|---|
| G-19 | Country packs: jurisdiction golden vectors, `garantievermogen` actually affecting the ratio, GBP handling; upgrade must re-apply tenant edits and pass the dry-run gate; 0003 must insert-only (never `DO UPDATE`) |
| G-20 | Dependency-Track/SBOM (Syft), LLM candidate profiles (or rename to "deterministic synthetic"), and don't auto-"repair" C-check failures |
| G-21 | Offboard as a Temporal saga with real KMS shred + authenticated second operator; DORA bundle with actual data |
| G-22 | Fail fast in live mode on missing adapters (no silent in-memory fallback); DB trigger for prompt immutability |
| G-23 | Encryption of `*_enc` before any non-synthetic data (pull forward from Sprint 7 or keep guard hard-locked) |
| G-24 | Doc conflicts: reconcile blueprint §3D/§9D (`PASS/BREACH`) and playbook roles (CRO, peer-FS) with product plan §1/§2/§3F |

---

## 4A. Cross-Check Against the Team's Own Sprint 5 Build Plan (`docs/plans/SPRINT_5_BUILD_PLAN.md`, added in `c376e63`)

The archived build plan commits to several items the code does not deliver. This confirms the gaps are **Sprint 5 misses, not new scope**:

| Build-plan commitment | Code reality | Gap |
|---|---|---|
| S5-5: overlay computes `BCR_HISTORICAL` **and `BCR_PROJECTED`** | `BCR_PROJECTED` absent from all DMNs | G-11 |
| S5-4: `BAAI/bge-m3` 1024-d embeddings | Hash embedding labelled `bge-m3` | G-15 |
| S5-3: **LLM-synthesized** profiles | Deterministic multipliers, no LLM | G-20 |
| S5-2: upgrade **preserving tenant edits** | Edits dropped; only flagged | G-19 |
| S5-8: vulnerabilities API + SLA countdowns | Always `[]` | G-20 |
| Carried item 5: `CONFIG_CHANGE` on Webhooks `POST/rotate-secret` and Machine Clients `POST` | Not gated | G-14 |
| P1-5: compensating saga on tenant create / offboard | Synchronous; crypto-shred hard-coded | G-21 |
| Phase 6: **live AWS EC2 verification** (live KIE DMN NL/UK/DE + overlay) before tag | Not yet run | G-05 |

The build plan also contains **no extraction/parser workstream**, which confirms PG-2.

---

## 4B. Coverage Check — Are These Gaps Already Planned in Sprints 6–7?

Each gap was checked against every deliverable and carried-forward item for **Sprint 6** and **Sprint 7** in `docs/SPRINT_PLAYBOOK.md` and `docs/SPRINT_TRACKER.md`, the playbook **Post-MVP backlog** (§3), and the product plan's explicit **Phase 2 / M4** deferrals (Plan §4 table, Stage 3 note; Blueprint §7A M4).

**Legend**: **COVERED**: a planned deliverable closes the gap. **PARTIAL**: a planned item touches it (usually UI only) but does not close it. **NOT COVERED**: nothing in Sprints 6–7 or the backlog addresses it. **DEFERRED (legit)**: the product plan itself places it after MVP.

| Gap | Sprint 6 (UI) | Sprint 7 (Deploy & Demo Gate) | Post-MVP / Phase 2 | **Verdict** |
|---|---|---|---|---|
| G-01 Real parser / VLM / `src/fin` reuse | PDF.js BBox Viewer *consumes* real bboxes but builds no parser | "Synthetic Demo Pack E2E" *tests* ingestion but builds nothing. Blueprint M3 "Public Golden Pack" and "EU VPC vLLM parity" are **not** in the playbook's Sprint 7 list | — | **NOT COVERED**. The BBox viewer will show fabricated coordinates. |
| G-02 Scale / number normalisation / periods | — | — | — | **NOT COVERED** |
| G-03 Synonym pre-match, field validation, confidence | — | — | — | **NOT COVERED** |
| G-04 Confidence tiers & freeze block | Not listed (plan §4 wants "confidence badges" in Phase 1; Sprint 6 omits them) | — | Portfolio auto-accept is Phase 2, but the tier queue is MVP (§3G) | **NOT COVERED** |
| G-05 Single engine / KIE CI parity | `@kie-tools/dmn-editor` lets Admins edit DMN, and edits are **ignored** by the default local adapter | Major regression lists Temporal/RLS/load, **no** DMN-on-KIE parity | — | **NOT COVERED**. Sprint 6 makes it worse. |
| G-06 Reference-band vocabulary | Overlay toggle UI would render `PASS/BREACH` | Plan readiness gate #2 requires "zero pass/fail badges", but that gate is **not** in the Sprint 7 exit proof | — | **NOT COVERED** |
| G-07 Pack immutability / DRAFT overlay | — | — | — | **NOT COVERED** |
| G-08 Snapshot pinning & reproducibility | "Freeze Snapshot" button only | — | — | **NOT COVERED** |
| G-09 Doc class, period metadata, assurance-tier precedence | — | — | Trust-tier *badges* and tampering flags are Phase 2; **precedence & Higher-Trust prompt are MVP** (Stage 2 Decision #1); doc-class alignment marked "Phase 1 / Pre-Demo Cleanup" (Plan §5) | **NOT COVERED** (MVP scope) |
| G-10 Formula gate + Formula Studio | "Simple Formula Form + DMN editor" = **UI only** | — | — | **PARTIAL**. UI is planned, but the backend gate, custom-field API and revert are not. |
| G-11 Declarative `EXEMPT_IF` rules, `BCR_PROJECTED` | — | — | — | **NOT COVERED** |
| G-12 Policy pack model | — | — | **Automated multi-PDF → DMN compiler is Phase 2/M4** (manual pre-compiled pack is acceptable for MVP) | **PARTIAL DEFERRAL**. Compilation is legitimately later. Status model (`SUPERSEDED/TEST_PROXY`, `effective_to`), version diff on update and `POLICY_UNDEFINED` flags are MVP and uncovered. |
| G-13 No pack picker, pin at case creation, audit toggle | "Async Policy Overlay toggle" UI | — | — | **NOT COVERED** (UI would expose the picker) |
| G-14 `CONFIG_CHANGE` 4-eyes completeness | — | — | — | **NOT COVERED** |
| G-15 Real BGE-M3 Policy RAG | — | — | — | **NOT COVERED** |
| G-16 Auditor export / roles | "Audit Workspace (Auditor)" UI | — | — | **PARTIAL**. Screen planned; XLSX/PDF export with values+citations, Auditor read rights, DB role exclusivity, Maker-Checker toggle are not. |
| G-17 C-13/C-14 tier, frozen severity, residual line | Row drawers (no residual line listed) | — | — | **NOT COVERED** |
| G-18 AI egress / zero-retention attestation | — | OWASP ZAP / Trivy do not cover this | — | **NOT COVERED** |
| G-19 Country-pack depth, upgrade, 0003 immutability | — | — | FR PCG / BE-GAAP are Phase 2 (NL/UK/DE are already delivered scope) | **NOT COVERED** |
| G-20 SBOM / Dependency-Track, synthetic profiles | "Security/SBOM Monitor" UI | **Syft SBOM/AI-BOM + Trivy** | — | **PARTIAL**. SBOM generation is planned; the live vulnerability API and honest labelling of synthetic profiles are not. |
| G-21 Offboard saga, DORA data bundle | — | — | — | **NOT COVERED** |
| G-22 Fail-fast live mode, prompt DB immutability | — | — | — | **NOT COVERED** |
| G-23 `*_enc` encryption | — | **Tenant-DEK AES-256-GCM + lift `SYNTHETIC_MVP` guard** | — | **COVERED**, with a timing constraint: no non-synthetic data before Sprint 7 |
| G-24 Doc reconciliation (verdicts, roles) | — | — | — | **NOT COVERED** |

**Result**: Of 24 gaps, **1 is covered** (G-23), **3 are partial** (G-10, G-16, G-20), **1 is a partial legitimate deferral** (G-12), and **19 are not covered anywhere in the plan through Sprint 7**.

### Plan-level gaps found during the coverage check
| ID | Gap in the sprint plan itself |
|---|---|
| PG-1 | **Sprint 7 exit proof omits the product plan's 4-Point Pre-Demo Readiness Gate** (Plan §6 Stage 5): 100% deterministic accuracy, zero pass/fail badges, live 5-W + 4-role proof with JSON/Excel/PDF export, public filings + fixed-seed synthetic. Sprint 7 currently exits on CVEs, WCAG, restore drill and cost only. |
| PG-2 | **No sprint owns extraction accuracy.** No sprint in 0–7 has building the parser/mapper, or measuring accuracy on real filings, as a deliverable. |
| PG-3 | **Blueprint M3 items missing from the playbook's Sprint 7**: "Public + Synthetic Golden Pack" and "EU VPC vLLM parity" (sovereignty / zero-training proof). |
| PG-4 | **Sprint 6 depends on backend behaviour that is wrong today** (bboxes, verdict vocabulary, pack picker, DMN edits ignored). Building the UI first bakes these into screens and contracts. |

---

## 5. Remediation Plan

**Principle**: Make the core loop real before building UI on top of it. Re-sequence so that Sprint 6 (UI) starts only after a real PDF produces correct, source-cited numbers through production adapters.

### Sprint 5.5 — Governance Integrity & Honest Gate *(≈1 week, close Sprint 5)*
Fix what Sprint 5 breaks before merging:
1. G-07: status guard on `/confirm` (DRAFT only; ACTIVE → new version), and the overlay resolves only ACTIVE packs. Add negative tests.
2. G-06: vocabulary change across overlay DMN, `0004` migration on the verdict CHECK, repo, schemas, benchmark diff, and blueprint §3D/§9D.
3. G-08 + G-13: pin pack + overlay DMN sha + document sha list at case creation/freeze; remove specialist pack picker; audit overlay toggles.
4. G-14, G-17 (C-13/14 re-tier), G-19 (0003 insert-only, upgrade dry-run gate), G-22 (fail-fast live mode).
5. **Honesty pass**: relabel stubs in code + tracker (`STUB_HASH_EMBEDDING`, `DETERMINISTIC_SYNTHETIC`, `SBOM_STATIC`) or remove the routes; correct the commit message/PR description.
6. Keep the real-Postgres 16 + Keycloak 26 CI job green (already passing on `1a090d5`). Add real-DB tests for the new negative cases, then open the Sprint 5 PR (none exists yet), merge into `fdi-core/development` and tag `sprint-05-done`.

**Exit**: CI green on real Postgres; negative tests for pack immutability, DRAFT-overlay denial and snapshot reproducibility (re-evaluate a frozen snapshot → identical bytes).

### Sprint 5.6 — "Real Numbers" Extraction Core *(≈2–3 weeks, Major Gate — highest priority)*
1. G-01: Build the parser service. **Recommended**: port `src/fin/extraction` (table extractor, scale/period, page finder, detect) behind `DocumentParserPort`, running Docling on Modal and producing the documented table AST with real page/bbox. Add the VLM branch for pages without a text layer.
2. G-02: apply scale; NL/EN number normalisation; fiscal-year-end and period-length detection; statement-type classification per table.
3. G-03 + G-04: synonym pre-match (seeded NL BW2 / EN IFRS packs) → LLM fallback → canonical-id validation. Persist per-cell confidence and route it to the 3-tier queue; block freeze on `<0.70` required fields.
4. G-09: add `doc_class`, period metadata, `assurance_tier` on documents (schema consult), and tier precedence + clean-upgrade + Higher-Trust prompt in conflict creation.
5. G-18: real egress/licence checks and zero-retention attestation per AI endpoint.
6. **Acceptance (Major Gate)**: ≥3 **real public-domain** NL/UK annual reports + HC-TD synthetic set through the **production** adapters (live Modal endpoints, no verifier-defined doubles), with a field-level accuracy report against hand-keyed answer keys (target: 100% on C-checks/derived, ≥95% field recall, 0 scale errors).

### Sprint 5.7 — Single Engine & Formula Governance *(≈2 weeks)*
1. G-05: a CI job starts the Java DMN container and evaluates **every** `.dmn` against golden vectors (IFRS + new NL/UK/DE vector files). Demote the Python engine to a test oracle only, and have the local adapter refuse edited XML.
2. G-10: Formula Studio API (custom fields/formulas, defaults visible, revert), AST + multi-hop DAG cycle detection, unit/dimension typing on canonical fields.
3. G-11: declarative rule model (`EXEMPT_IF`, bands, floors, staleness) stored as versioned data and compiled to DMN; parametrise the overlay; add `BCR_PROJECTED`; resolve the BCR threshold conflict via Policy Owner sign-off.
4. G-12 (MVP part only): policy pack layer tags, `effective_to`, `SUPERSEDED/TEST_PROXY`, `POLICY_UNDEFINED` flag for missing companion docs, version-to-version rule/clause diff on pack update. The automated multi-PDF → DMN compiler and cross-document `POLICY_CONFLICT` resolution stay in Phase 2/M4, as the product plan intends.

### Sprint 6 — UI (as planned), with these scope additions
- Build against the corrected contracts from 5.5–5.7: reference bands, no pack picker, confidence badges (G-04), residual line (G-17), real bboxes (G-01).
- G-10 (partial → full): the Formula Form / DMN editor calls the new Formula Studio API (defaults visible, revert) and the 4-layer gate.
- G-16 (partial → full): the Audit Workspace ships 1-click JSON/XLSX/PDF export with old/new values + citations; Auditor gets `snapshot:read` / `policy_pack:read`.
- G-20 (partial): the Security/SBOM Monitor reads a real Dependency-Track (or Syft + Grype) feed, not the hard-coded list.

### Sprint 7 — Demo Gate (as planned), with these scope additions
- G-23 (covered): tenant-DEK encryption stays here, but the `SYNTHETIC_MVP` guard must remain hard-locked until it ships.
- PG-1: add the product plan's **4-Point Pre-Demo Readiness Gate** to the Sprint 7 exit proof.
- PG-3: add the **Public + Synthetic Golden Pack** and **EU-VPC vLLM parity** from Blueprint M3.
- Major regression adds: DMN-on-KIE parity for all packs (G-05), real-filing accuracy report (G-01–G-04), verdict-vocabulary lint (G-06).
- G-15 real BGE-M3 RAG, G-21 offboard saga + DORA data bundle, G-24 doc reconciliation.

### Gap → Sprint allocation (summary)
| Sprint | Gaps |
|---|---|
| 5.5 Governance Integrity | G-06, G-07, G-08, G-13, G-14, G-17, G-19, G-22, G-24 (decision records) |
| 5.6 Real Numbers | G-01, G-02, G-03, G-04, G-09, G-18, PG-2 |
| 5.7 Single Engine & Formula Governance | G-05, G-10 (backend), G-11, G-12 (MVP part) |
| 6 UI | G-10 (UI), G-16, G-20 (monitor), PG-4 |
| 7 Demo Gate | G-15, G-20 (SBOM/Trivy), G-21, G-23, PG-1, PG-3 |
| Phase 2 / M4 (unchanged) | G-12 automated multi-PDF → DMN compiler; trust-tier badges & tampering flags; FR PCG / BE-GAAP |

### Process changes (prevent recurrence)
1. **Definition of "REAL"**: a deliverable is DONE only when it runs through `runtime.py` live wiring in CI or in a recorded live run. Verifier-defined doubles must be named `*Double`, and the proof must be labelled "infrastructure smoke test".
2. **Product-acceptance metric per Major Gate**: extraction accuracy on real filings, not just test counts and coverage.
3. **Principle linter in CI**: grep gates for verdict vocabulary (`PASS|BREACH|APPROVE|REJECT`) in DMN/report outputs; assert that every `.dmn` is executed on KIE; assert there are no hard-coded `"PASSED"` / `True` for security attestations.
4. **One source of truth**: product plan wins. Blueprint and playbook changes that diverge (roles, verdicts) need an explicit decision record.

---

## 6. Decisions Needed From Product Owner
1. Accept the re-sequencing (5.5 → 5.6 → 5.7 before UI), or run 5.6 in parallel with 6 at known risk.
2. Role model: product plan (Maker/Checker "Risk/Policy Approver") vs playbook (CRO + peer-FS approval). Recommend keeping CRO + peer-FS and updating the plan.
3. Parser strategy: port `src/fin` behind the port (recommended, fastest) vs new Docling-serve contract.
4. Encryption timing: pull `*_enc` encryption into 5.5/5.6, or formally keep the `SYNTHETIC_MVP` guard hard-locked until Sprint 7.

# Standalone FDI (`fdi_core`) — Development Incidents, Root Causes & Lessons-Learned Memory Log

> **Purpose**: Permanent engineering memory of every build, infrastructure, CI/CD, database, DMN, and workflow problem encountered across the Standalone FDI development lifecycle — capturing **Symptom → Root Cause → Exact Fix → Preventive Rule** so future sprints never repeat past traps.
> **Cross-References**: [`docs/SPRINT_TRACKER.md`](SPRINT_TRACKER.md) · [`docs/SPRINT_PLAYBOOK.md`](SPRINT_PLAYBOOK.md) · [`GEMINI.md`](../GEMINI.md)

---

## Summary Index (Sprints 0–3)

| ID | Sprint | Domain | Short Title | Status |
|---|---|---|---|---|
| **INC-01** | Sprint 0 | Terraform / AWS | AWS SG, DLM & S3 Lifecycle character/filter validation rejections | Resolved |
| **INC-02** | Sprint 0 | AWS FinOps | Cost Explorer `DIMENSIONAL` anomaly monitor 1-per-account quota | Resolved |
| **INC-03** | Sprint 0 | EC2 / Backup | Ubuntu 24.04 ARM64 AMI missing `aws` CLI v2 for nightly `21:40` backup | Resolved |
| **INC-04** | Sprint 0 | AWS SSM | `AWS-RunShellScript` uses `/bin/sh` (`dash`), rejecting `set -o pipefail` | Resolved |
| **INC-05** | Sprint 0 | Keycloak 26 | Conflicting JVM garbage collector flags (`G1GC` vs `SerialGC`) on boot | Resolved |
| **INC-06** | Sprint 0 | Temporal | SQLite named Docker volume owned by `root:root` (`error 14`) | Resolved |
| **INC-07** | Sprint 1 | Alembic | `KeyError: 'qualname'` in `db/alembic/alembic.ini` logger config | Resolved |
| **INC-08** | Sprint 1 | FastAPI / Pydantic | `openapi_version` kwarg & `ForwardRef` failure on local `Annotated` aliases | Resolved |
| **INC-09** | Sprint 2 | Apache KIE DMN 10 | Fat-JAR `kie.conf` collision & KIE 10 `DMNRuntimeBuilder` / `Severity` API | Resolved |
| **INC-10** | Sprint 2 | Apache KIE DMN 1.5 | Omitted `DMNContext` keys raise missing-dependency errors instead of FEEL `null` | Resolved |
| **INC-11** | Sprint 3 | EU AI Act Guardrail | Trailing `\b` word-boundary missed `"recommend approving"` & `"credit score:"` | Resolved |
| **INC-12** | Sprint 3 | Temporal Python SDK | String-named `execute_activity` requires `result_type` + glibc ARM64 wheels | Resolved |
| **INC-13** | Sprint 1–3 | GitHub Actions CI | `Milestone 0 Security & Secret Gate` self-matched our own blocklist regex | Resolved |
| **INC-14** | Sprint 2–3 | Hexagonal Hygiene | `src/` adapter imported `scripts/` and carried an XML test-override hook | Resolved |
| **INC-15** | All Sprints | Windows / Git / Tar | PowerShell 5.1, CRLF→LF Linux tarball hashes & non-interactive GitHub push | Guardrail Active |

---

## Detailed Incident Records & Preventive Rules

### INC-01 — AWS Security Group, DLM & S3 Lifecycle Strict Character Validation *(Sprint 0)*
- **Symptom**: `terraform apply` failed on Security Group description containing an apostrophe (`"Let's Encrypt"`), DLM lifecycle policy description containing parentheses (`"(retain 3)"`), and emitted S3 lifecycle deprecation warnings when `filter {}` was omitted.
- **Root Cause**: AWS EC2/DLM APIs enforce strict ASCII character allow-lists on resource descriptions, and AWS Terraform Provider v5 requires explicit `filter {}` blocks on `aws_s3_bucket_lifecycle_configuration` rules.
- **Fix**: Sanitized descriptions in `infra/terraform/mvp1/network.tf` and `auto_stop.tf`; added explicit `filter {}` blocks in `storage.tf`.
- **Preventive Rule**: Keep all AWS resource descriptions alphanumeric + spaces/hyphens only (`[A-Za-z0-9 -]`), and always include `filter {}` in S3 lifecycle rules.

### INC-02 — AWS Cost Explorer `DIMENSIONAL` Monitor Quota *(Sprint 0)*
- **Symptom**: `aws_ce_anomaly_monitor` creation failed with `ValidationException: Monitor limit exceeded`.
- **Root Cause**: AWS allows only **one** free `DIMENSIONAL` service-level monitor per account, and one already existed.
- **Fix**: Switched `aws_ce_anomaly_monitor.fdi` in `infra/terraform/mvp1/budgets.tf` to `monitor_type = "CUSTOM"` scoped to cost-allocation tag `Project = "FDI"`.
- **Preventive Rule**: Always scope Cost Anomaly Monitors as `CUSTOM` by project tag in shared AWS accounts.

### INC-03 — Ubuntu 24.04 ARM64 Base AMI Missing `aws` CLI v2 *(Sprint 0)*
- **Symptom**: Live Sprint 0 Test T6 caught that `aws` CLI was absent on `i-0d9e40c8b116334aa`, which would have caused the nightly `21:40` EventBridge SSM `pg_dump -> s3 cp` backup to fail.
- **Root Cause**: Minimal Ubuntu 24.04 LTS cloud images pre-install `amazon-ssm-agent` via snap, not `aws-cli` v2.
- **Fix**: Installed official `awscli-exe-linux-aarch64.zip` (`aws-cli/2.44+`) live on `i-0d9e40c8b116334aa` and codified it in `infra/terraform/mvp1/templates/user_data.sh.tftpl`.
- **Preventive Rule**: Every cloud backup or cron command must be exercised by a live on-host smoke test before closing an infra sprint.

### INC-04 — AWS SSM `AWS-RunShellScript` Uses `/bin/sh` (`dash`) *(Sprint 0)*
- **Symptom**: SSM shell script failed immediately with `Illegal option -o pipefail`.
- **Root Cause**: `AWS-RunShellScript` executes commands under `/bin/sh` (`dash` on Ubuntu), where `pipefail` is not POSIX-standard.
- **Fix**: Use `set -eu` in top-level SSM scripts (or invoke `bash -euo pipefail -c '...'` explicitly).
- **Preventive Rule**: Never put `set -o pipefail` at the top level of `AWS-RunShellScript` commands.

### INC-05 — Keycloak 26 Conflicting Garbage Collector Flags *(Sprint 0)*
- **Symptom**: `keycloak` container exited at startup with `Error occurred during initialization of VM: Multiple garbage collectors selected`.
- **Root Cause**: Keycloak 26's optimized launcher injects `-XX:+UseG1GC` by default, which collided with `-XX:+UseSerialGC` in `JAVA_OPTS_APPEND`.
- **Fix**: Removed `-XX:+UseSerialGC` from `JAVA_OPTS_APPEND` in `docker-compose.fdi-core.yml`, retaining `-Xms64m -Xmx384m` and `-XX:MaxMetaspaceSize=160m -Xss512k` (`~389 MiB` RSS).
- **Preventive Rule**: Do not override JVM GC selection in `JAVA_OPTS_APPEND` on images whose entrypoint already pins a GC (`Keycloak 26+`).

### INC-06 — Temporal SQLite Volume Ownership (`SQLITE_CANTOPEN (14)`) *(Sprint 0)*
- **Symptom**: `temporal` container crashed on first boot with `unable to open database file (14)` on `/data/temporal.db`.
- **Root Cause**: Named Docker volume `fdi_temporal_data` mounted at `/data` initialized as `root:root`, blocking writes from Temporal's non-root container UID.
- **Fix**: Chowned `/data` to Temporal's runtime UID/GID.
- **Preventive Rule**: For non-root stateful containers mounting fresh named volumes, verify directory ownership on first boot.

### INC-07 — Alembic Logger Configuration `KeyError: 'qualname'` *(Sprint 1)*
- **Symptom**: Running `alembic upgrade head` raised `KeyError: 'qualname'` inside Python's `logging.config.fileConfig`.
- **Root Cause**: `[logger_sqlalchemy]` and `[logger_alembic]` sections in `db/alembic/alembic.ini` omitted the mandatory `qualname` key required by `fileConfig`.
- **Fix**: Added `qualname = sqlalchemy.engine` and `qualname = alembic` in `db/alembic/alembic.ini`.
- **Preventive Rule**: Always include `qualname` in every non-root `[logger_*]` block of `alembic.ini`.

### INC-08 — FastAPI OpenAPI 3.1 Kwarg & Local `Annotated` `ForwardRef` *(Sprint 1)*
- **Symptom**: `FastAPI(openapi_version=...)` raised `TypeError`, and defining `ActorDep = Annotated[...]` inside `create_app()` with `from __future__ import annotations` caused Pydantic `ForwardRef('ActorDep')` resolution errors.
- **Root Cause**: Current FastAPI emits OpenAPI `3.1.0` automatically without a constructor kwarg; `from __future__ import annotations` stringifies function-local type aliases where Pydantic cannot resolve them from module globals.
- **Fix**: Removed `openapi_version` kwarg and moved `ActorDep` and `IdemKeyDep` to module scope in `src/fdi_core/main.py`.
- **Preventive Rule**: Keep all FastAPI `Depends`/`Header` `Annotated` aliases at module scope when `from __future__ import annotations` is active.

### INC-09 — Apache KIE DMN 10.0.0 Packaging & Compiler API Differences *(Sprint 2)*
- **Symptom**: Initial Maven compile on ARM64 failed on `org.kie.dmn.core.api.DMNRuntimeBuilder` and `DMNMessage.getLevel() == DMNMessage.Severity.ERROR`.
- **Root Cause**: In Apache KIE `10.0.0`, `DMNRuntimeBuilder` lives in `org.kie.dmn.core.internal.utils.DMNRuntimeBuilder`, `DMNMessage.getSeverity()` returns `DMNMessage.Severity` (while `getLevel()` returns `org.kie.api.builder.Message.Level`), and fat-JAR shading risks overwriting `META-INF/kie.conf` across KIE artifacts.
- **Fix**: Used `maven-dependency-plugin:copy-dependencies` (`-cp '/app/fdi-dmn-service.jar:/app/libs/*'`), updated the two KIE 10 symbols, and set `ResourceType.DMN` + `setTargetPath("model.dmn")`.
- **Preventive Rule**: Never shade Drools/KIE JARs without a custom `kie.conf` transformer; prefer `/app/libs/*` classpath packaging in Docker.

### INC-10 — Apache KIE DMN 1.5 Omitted Inputs vs. FEEL `null` *(Sprint 2)*
- **Symptom**: First live 22-vector run against `dmn-service` returned `Required dependency 'include_subordinated_in_debt' not found on node 'grossDebt'` whenever optional inputs were omitted from JSON.
- **Root Cause**: Apache KIE distinguishes an *absent* key in `DMNContext` (missing DRG input dependency error) from a key explicitly bound to `null` (FEEL `null` value).
- **Fix**: Pre-populated every declared `InputDataNode` in `target.model().getInputs()` with `ctx.set(inputNode.getName(), null)` before applying caller-supplied inputs in `DmnServiceApplication.java`.
- **Preventive Rule**: Always initialize declared DMN `<inputData>` nodes to `null` in `DMNContext` so missing inputs trigger explicit `MISSING_INPUTS` FEEL branches (never defaulting to `0`).

### INC-11 — EU AI Act Non-Advisory Regex Trailing Word-Boundary Slip *(Sprint 3)*
- **Symptom**: Unit test `test_docling_parser_chunking_injection_detection_vlm_and_bge_m3_embedding` caught that `"recommend approving facility with credit score: 820"` bypassed the first draft of `PROHIBITED_VERDICT_PATTERNS`.
- **Root Cause**: A trailing `\b` after `(recommend\s+approv|...|credit\s+score\s*[:=])\b` failed to match when `approv` continued into `approving` or when `:` (a non-word char) preceded a space.
- **Fix**: Updated `PROHIBITED_VERDICT_PATTERNS` in `src/fdi_core/adapters/ai_http_adapters.py` to `\b(?:credit\s+approved|credit\s+declined|recommend\s+approv\w*|recommend\s+reject\w*|credit\s+score\s*[:=])`.
- **Preventive Rule**: Never place `\b` after stem prefixes (`approv`) or punctuation (`[:=]`) in guardrail regexes; always test inflected forms (`approving`, `rejected`) and punctuation variants.

### INC-12 — Temporal Python SDK `result_type` on String Activities & ARM64 Wheels *(Sprint 3)*
- **Symptom**: Live AWS Temporal workflow task retried with `AttributeError: 'dict' object has no attribute 'ready'` on `pre = await workflow.execute_activity("preflight_warmup_activity", inp, ...)`; separately, local Windows `WorkflowEnvironment.start_time_skipping()` hung downloading the external test-server binary.
- **Root Cause**: Calling `workflow.execute_activity` by **string name** gives Temporal's JSON converter no return type hint, so dataclasses deserialize as plain `dict` unless `result_type=MyDataclass` is passed. Also, `temporalio` ships prebuilt ARM64 wheels for glibc (`python:3.12-slim`), not Alpine musl.
- **Fix**: Added explicit `result_type=...` to every string-named `workflow.execute_activity(...)` call in `src/fdi_core/workflows/ingestion_workflow.py`, ran live verification on `python:3.12-slim`, and froze the real **52-event** AWS Temporal execution history into `tests/fdi_core/golden_vectors/temporal_ingestion_history.json` so `Replayer` runs offline in `< 0.2s` in pytest & CI.
- **Preventive Rule**: Always pass `result_type=...` when invoking Temporal activities by string name, use `-slim` (glibc) images for Python workers with Rust extensions on ARM64, and freeze real Temporal histories for deterministic CI `Replayer` gates.

### INC-13 — CI Security Gate False Positive on Our Own Runtime Blocklist Regex *(Sprints 1–3)*
- **Symptom**: GitHub Actions `Milestone 0 Security & Secret Gate` failed (`exit code 1`) on Sprint 1 and Sprint 2 pushes, flagging `src/fdi_core/security/validators.py:14`.
- **Root Cause**: `.github/workflows/m0-security-gate.yml` ran `grep -rnE 'trust_remote_code\s*=\s*True|jina-embeddings-v3|Qwen2\.5-VL-(3B|72B)' src/fdi_core`, which matched `_PROHIBITED_MODEL_PATTERNS` inside `validators.py` — the exact validator written to *reject* those non-commercial models at runtime.
- **Fix**: Updated `.github/workflows/m0-security-gate.yml` to pass `--exclude="validators.py"` to `grep` while keeping full-tree enforcement across every adapter, config, schema, and workflow in `src/fdi_core/`.
- **Preventive Rule**: Static denylist `grep` gates in CI must explicitly exclude the single runtime blocklist validator file (and pair with unit tests proving the validator rejects prohibited inputs).

### INC-14 — Production Adapter Importing `scripts/` & Carrying Test Comment Hook *(Sprint 2 Audit)*
- **Symptom**: Architecture audit flagged `LocalReferenceDmnAdapter` in `src/fdi_core/adapters/kie_dmn_adapter.py` importing `compute_reference` from `scripts.fdi_core.generate_golden_vectors` and checking for `<!-- TEST_OVERRIDE_EBITDA_MARGIN_PLUS_0_01 -->`.
- **Root Cause**: Offline reference math was first authored in the vector generator script and reused directly inside `src/`.
- **Fix**: Extracted pure-Decimal `compute_neutral_health_reference` into `src/fdi_core/validation/neutral_reference.py` (`scripts/` now imports from `src/`, never reverse) and moved `_ImpactDiffTestDmnAdapter` into `tests/fdi_core/test_sprint2_dmn_api.py`.
- **Preventive Rule**: `src/fdi_core/` must never import from `scripts/` or `tests/`, and test-only mutation hooks belong exclusively in `tests/`.

### INC-15 — Cross-Platform Windows PowerShell 5.1, CRLF→LF & Non-Interactive Git Push *(Standing Guardrails)*
- **Symptoms Encountered**:
  1. `>/dev/null` in Windows PowerShell 5.1 fails trying to write `C:\dev\null`.
  2. Windows `CRLF` line endings alter SHA-256 hashes of `.dmn` XML and break Linux shell scripts when tarred directly for EC2.
  3. Plain `git push` / `git ls-remote` in headless shells can hang waiting for interactive Git Credential Manager prompts.
- **Preventive Rules**:
  1. In PowerShell 5.1, use `| Out-Null` or `2>$null` (never `>/dev/null`), and quote CLI flags containing `=` (e.g., `'-out=plan'`).
  2. Always normalize `b"\r\n" -> b"\n"` when building `.tar.gz` bundles for Linux EC2 and keep `.gitattributes` `eol=lf` on scripts/XML.
  3. Always set `$env:GIT_TERMINAL_PROMPT="0"; $env:GCM_INTERACTIVE="never"` and pass `-c credential.helper= -c 'credential.helper=!gh auth git-credential'` for non-interactive GitHub commands.

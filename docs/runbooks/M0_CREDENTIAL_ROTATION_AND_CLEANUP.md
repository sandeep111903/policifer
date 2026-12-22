# Milestone 0 Runbook — Credential Rotation, Local Hygiene & Repo Hardening

> **Scope**: First mandatory security gate before building `fdi_core` / `/fdi-core` services.
> **Verified Baseline**: GitHub `origin/main` and `origin/fdi-core/development` (`aef58d8`) are **verified clean** (zero `.env`, zero `secrets/`, zero hardcoded DB passwords). Exposure is strictly local (`master` branch in OneDrive workspace + `github-backup/policifer`).

---

## 1. Live Credentials to Rotate Immediately (User Dashboard Actions)

Rotate every credential below **in its provider console**, then store the new values only in **AWS Secrets Manager** (and your untracked local `.env` for dev):

| # | Credential / File Identified Locally | Where Found Locally | Rotation Action Required |
|---|---|---|---|
| **1** | **`DATABASE_URL`** *(PostgreSQL password)* | Local `.env`, `secrets/ec2_db_url.txt`, old local `master` (`367624f`), `github-backup/policifer` | Change DB user password in PostgreSQL (and create a separate non-owner runtime app role for `fdi_core` with `FORCE RLS`). |
| **2** | **`AWS_ACCESS_KEY_ID` & `AWS_SECRET_ACCESS_KEY`** | Local `.env` | In AWS IAM Console: create a new least-privilege IAM key (or switch EC2 to an IAM Instance Profile), update local `.env` / Modal secrets, and **deactivate + delete** the old key. |
| **3** | **`HF_TOKEN`** *(Hugging Face Access Token)* | Local `.env` | In Hugging Face Settings → Access Tokens: revoke the old token and issue a read-only token if needed. |
| **4** | **GCP Service Account JSON (`secrets/policifer-7efb48c1f055.json`)** | Local `secrets/` directory | In Google Cloud Console → IAM → Service Accounts: disable & delete key `7efb48c1f055` and generate a replacement only if Google Drive integration is still needed. |
| **5** | **EC2 SSH Key (`secrets/policifer-ec2-key.pem`)** | Local `secrets/` directory | Replace with a fresh key pair (or prefer **AWS Systems Manager Session Manager** with zero SSH keys on the new Terraform MVP-1 EC2 host). |
| **6** | **Modal & LLM/API Tokens** *(if configured in Modal Secrets / local env)* | Modal Dashboard / local env | Rotate Modal API token and any OpenAI/external provider keys; generate high-entropy Bearer + HMAC secrets for the 4 MVP-1 Modal HTTPS endpoints (`PARSER`, `LLM`, `VLM`, `EMBEDDING`). |

---

## 2. Local Workspace & Backup Cleanup (After Rotating Keys Above)

Once you have rotated the live credentials above, run these cleanup steps so no stale secret copies remain on disk or OneDrive:

1. **Switch your main working repo from old local `master` to clean `v2/development`**:
   - Archive/move any untracked personal notes or outputs you want to keep outside the repo first.
   - Check out `v2/development` (which already includes `.gitignore` blocking `.env`, `secrets/`, `*.pem`, `*.key`) and delete the stale local `master` branch (`367624f`) that tracked `.env`.
2. **Purge stale pre-scrub backup**:
   - Delete or re-clone `C:\Users\sande\OneDrive\Desktop\Learning AI\projects\github-backup\policifer` from `origin/main` so the 10 pre-scrubbed files with the old hardcoded DB password are permanently removed from OneDrive.
3. **Optional local pre-commit hook**:
   - Install `gitleaks` locally (`winget install Gitleaks.Gitleaks`) so commits are scanned before they ever reach GitHub.

---

## 3. Automated Repo Guardrails (Active on `v2/development`)

- **`.gitignore`**: Blocks `.env`, `.env.*` (except `.env.example`), `secrets/`, `*.pem`, `*.key`, `*.crt`, `*service-account*.json`.
- **`.gitleaks.toml`**: Custom rules catching PostgreSQL connection URIs with passwords and GCP service-account private keys.
- **`.github/workflows/m0-security-gate.yml`**: Runs `gitleaks`, blocks forbidden secret/key files in the Git tree, and enforces the `trust_remote_code=True` / `jina-embeddings-v3` / non-Apache `Qwen2.5-VL` code guardrails on every push & PR.
- **GitHub Branch Protection Note**: `sandeep111903/policifer` is currently a **private repo on GitHub Free**, where GitHub's branch-protection API returns HTTP `403` (*requires GitHub Pro/Team/Enterprise or a public repo*). Keep `main` frozen via strict PR discipline during MVP-1, and enable enforced GitHub Branch Protection / Rulesets on `main` upon upgrading for Bank Pilot / Product Launch.

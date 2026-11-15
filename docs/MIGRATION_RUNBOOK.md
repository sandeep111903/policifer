# Policifer & HyperCred Migration Runbook

Use this runbook to stand up the complete Policifer + HyperCred Financial Document Intelligence backend in a new environment (local workstation, new AWS account, or new Modal workspace).

---

## 1. Prerequisites

| Tool | Minimum Version | Purpose |
| :--- | :--- | :--- |
| Python + `uv` | Python 3.12+ / `uv` | Dependency management, tests, Modal CLI |
| PostgreSQL + `pgvector` | PostgreSQL 16 + `pgvector` | Local DB (`docker-compose.yml`) or EC2/RDS instance |
| PostgreSQL client tools | `pg_dump`, `pg_restore`, `psql` | Database snapshots & restoration |
| AWS CLI v2 | v2 | S3 document & DB backup sync |
| Modal CLI | `modal` (via `uv`) | Deploying the 11 serverless apps |
| Docker Desktop | Optional | Running local `pgvector/pgvector:pg16` |

---

## 2. Clone & Configure Environment

1. Clone this repository and enter it:
   ```powershell
   git clone https://github.com/sandeep111903/policifer.git
   cd policifer
   ```
2. Install Python dependencies with `uv`:
   ```powershell
   uv sync
   ```
3. Create `.env` from `.env.example` and fill in your own secrets:
   ```powershell
   Copy-Item .env.example .env
   ```
   > Never commit `.env` or files under `secrets/`.

---

## 3. PostgreSQL + pgvector Setup & Schema Migration

### Option A: Fresh Local Postgres (Docker)
```powershell
docker compose up -d
# db/init.sql initializes pgvector & base policy RAG tables on first container boot
```
Set `DATABASE_URL=postgresql://rag_app:local_dev_only@localhost:5432/ragdb` in `.env`, then apply the financial schema (`fin.*`):
```powershell
uv run python -m src.fin.migrate
```

### Option B: Fresh Cloud Postgres (EC2 / RDS)
1. Provision PostgreSQL 16 with `pgvector` installed (`CREATE EXTENSION IF NOT EXISTS vector;`).
2. Run base schema SQL:
   ```powershell
   psql "$env:DATABASE_URL" -v ON_ERROR_STOP=1 -f db/init.sql
   ```
3. Run financial ingestion schema migration:
   ```powershell
   uv run python -m src.fin.migrate
   ```
4. Verify connectivity:
   ```powershell
   uv run python scripts/test_db_conn.py
   ```

### Option C: Backup & Restore Existing Database State
To snapshot live `ragdb` data (policy chunks, embeddings, processed cases, canonical overrides):
```powershell
.\scripts\backup_db.ps1 -UploadToS3
```
To restore into a clean target `ragdb`:
```powershell
.\scripts\restore_db.ps1 -BackupFile .\backups\ragdb_<timestamp>.dump -Clean
```

---

## 4. AWS S3 Storage & Versioning

1. Create private S3 bucket (`S3_PROCESSING_BUCKET`, default `policifer-rag-processing-dev`) with **Block Public Access** enabled.
2. Enable **S3 Bucket Versioning** so uploaded Pega documents (`tenants/<tenant_id>/documents/fin_docs/`) and Postgres backups (`backups/postgres/`) are recoverable.
3. If migrating between AWS accounts/buckets, sync existing objects:
   ```powershell
   aws s3 sync s3://<old-bucket>/tenants/ s3://<new-bucket>/tenants/
   ```

---

## 5. Modal Secrets & 11 Serverless Apps

Authenticate Modal CLI (`uv run modal token new`) and create the **5 Modal Secrets** referenced across `src/fin/` and `src/policifer/`:

| Modal Secret Name | Required Environment Keys | Used By |
| :--- | :--- | :--- |
| `postgres-secret` | `DATABASE_URL` | `fin-api`, `fin-orchestrator`, `policifer-*` |
| `openai-secret` | `OPENAI_API_KEY` *(and optional LLM keys)* | `fin-api`, `fin-orchestrator`, `policifer-*` |
| `aws-s3-credentials` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION`, `S3_PROCESSING_BUCKET` | `fin-api`, `fin-orchestrator`, `policifer-s3-cleanup`, `policifer-document-summarizer`, `policifer-figure-enrichment`, `policifer-parse-s3` |
| `huggingface-secret` | `HF_TOKEN` | `fin-embedder`, `fin-llm`, `policifer-figure-enrichment` |
| `google-drive-sa` | `GOOGLE_SA_JSON` *(raw Google Service Account JSON string)* | `fin-orchestrator`, `policifer-document-summarizer` |

Deploy all **11 Modal apps** in order (embedder & orchestrator before API):
```powershell
.\scripts\deploy_modal_all.ps1
```
Or deploy only financial services (`-FinOnly`) or policy services (`-PolicyOnly`).

### Modal App Inventory (11 Apps)
- **Financial Pipeline (`src/fin/`)**: `fin-embedder`, `fin-llm`, `fin-orchestrator`, `fin-api`
- **Policy RAG Pipeline (`src/policifer/`)**: `policifer-chunking-embedding`, `policifer-s3-cleanup`, `policifer-document-summarizer`, `policifer-figure-enrichment`, `policifer-parse-s3`, `policifer-pipeline`, `policifer-retrieval`

After deployment, note the live URLs printed by Modal for `fin-api` and `fin-embedder`, then verify health:
```powershell
Invoke-RestMethod "https://<your-workspace>--fin-api-fastapi-app.modal.run/health"
```

---

## 6. Verification & Pega Integration Handshake

1. Run local Python unit tests:
   ```powershell
   uv run pytest tests/ -v
   ```
2. Update your Pega Application Integration endpoint (`policifer_fin_api_url` / REST Connector) and `hypercred-pega-fdi` (`infinity-rules/infinity-mcp-config.json`) if the Modal workspace URL or S3 bucket changed.
3. Follow the sibling repository **`hypercred-pega-fdi`** `README.md` to import the Pega RAP archive and run `npm run publish` for custom Constellation DX components.

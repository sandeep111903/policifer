# RAG Pipeline MVP — AWS S3 + EC2 PostgreSQL/pgvector + Modal Build Brief

## Purpose

Build a cost-conscious RAG (Retrieval-Augmented Generation) MVP that ingests documents from Google Drive, processes them with Modal, stores temporary processing artifacts in Amazon S3, and persists document metadata, text chunks, and embeddings in PostgreSQL with pgvector running on a small AWS **EC2 Free Tier-eligible instance**.

This plan deliberately does **not** use Amazon RDS for the MVP because RDS introduces an ongoing managed-database cost after promotional/free-tier eligibility ends. EC2 self-hosting has operational responsibility, but it provides a lower-cost learning and prototype path.

## Target architecture

```text
Google Drive source folder
  └─ PDFs / DOCX / XLSX / images
        |
        | Scheduled Drive sync (FastAPI or scheduler)
        v
FastAPI API / orchestration service
  |- authenticates and determines tenant
  |- detects new/changed Drive files
  |- creates document and ingestion-job records
  |- triggers Modal processing
        |
        +----------------------------------------+
        |                                        |
        v                                        v
Amazon S3 private bucket                  EC2 instance
(intermediate blob/artifact storage)      PostgreSQL + pgvector
  |- source copies                         |- tenants and documents
  |- Docling JSON                          |- ingestion jobs
  |- chapter Markdown                      |- chunks and embeddings
  |- normalized text                       |- retrieval/citation data
  |- optional OCR images                   |- database backups
        ^                                        ^
        |                                        |
        +---------------- Modal worker ----------+
                         |- downloads Drive source
                         |- stages artifacts in S3
                         |- runs Docling / OCR
                         |- reconstructs Markdown
                         |- chunks and embeds
                         |- writes output and status
```

## Component responsibilities

| Component | Role | Persistent data |
|---|---|---|
| Google Drive | User/business-managed document source | Original files and folder organization |
| Amazon S3 | Private temporary/intermediate artifact storage | Downloaded source copy, Docling JSON, image assets, normalized text, chapter Markdown, job manifest |
| Modal | Elastic heavy-processing plane | No long-lived database or document state; process files and write artifacts/results |
| EC2 PostgreSQL + pgvector | Durable relational and vector database | Document metadata, Drive sync identity/version, job state, chunks, embeddings, citations, audit-friendly status |
| FastAPI | API, authorization, orchestration, retrieval | Stateless service; business logic and secure access control |

## Design rules

1. **Google Drive is the source of truth** for business-managed documents.
2. **S3 is a private processing workspace**, not the vector database.
3. **PostgreSQL + pgvector on EC2 is the durable searchable RAG index**.
4. **Modal handles all expensive work**: document loading, Docling parsing, OCR, Markdown reconstruction, chunking, and batch embedding.
5. Do not place source PDFs, large JSON, or page images in Postgres by default.
6. Do not parse Google Drive content at query time; index it during ingestion.
7. Use `tenant_id` in every metadata, chunk, and vector query.
8. Never expose S3, Postgres, or credentials publicly without strict authorization controls.
9. Treat EC2 as self-managed infrastructure: apply security updates, backups, monitoring, and restore testing.

## Cost-aware environment plan

### MVP development phases

| Phase | Database location | Goal |
|---|---|---|
| Local development | Docker PostgreSQL + pgvector | Fast local iteration, schema changes, parser/chunk tests |
| Cloud MVP | EC2 Free Tier-eligible instance, PostgreSQL + pgvector | Learn AWS, let deployed services access a durable database, avoid RDS baseline cost |
| Production-scale future | Managed Postgres or hardened EC2 topology | Adopt only after usage, availability, security, and budget requirements are clear |

### Free-tier caveat

AWS Free Tier eligibility is account-dependent and time-limited. Verify the current AWS Free Tier dashboard for the account before deploying. The EC2 instance, EBS volume, public IPv4 address, snapshots, bandwidth, S3 storage/requests, NAT gateways, and other supporting services can create charges outside or after any free allowance.

Set an AWS Budget and billing alarms **before** provisioning. Do not assume that “small” or “Free Tier eligible” means permanently free.

## Google Drive source ingestion

### Source-folder pattern

Create a dedicated folder such as:

```text
RAG MVP — Source Documents
```

Share it explicitly with the OAuth identity or service identity used by the ingestion system. Restrict access to this approved folder rather than granting broad access to a personal or organization-wide Drive.

For each source document, store:

```text
tenant_id
drive_file_id
drive_revision_id or version
drive_modified_time
drive_mime_type
drive_filename
drive_web_view_link
```

### Sync strategy

Start with scheduled polling every 5–15 minutes. This is easier to make reliable than Drive webhooks during the first MVP.

```text
For each eligible file in the configured Drive folder:
  1. Read Drive file ID, version/revision, MIME type, name, and modification time.
  2. Look up the document by tenant_id + drive_file_id.
  3. Create a new document and ingestion job if no record exists.
  4. Queue re-ingestion only if the Drive content revision/version changed.
  5. Ignore unchanged files.
```

Never use filename alone as the sync identifier. A file can be renamed or moved without its content changing.

## Amazon S3 intermediate storage

### Bucket design

Start with one private bucket per environment:

```text
rag-processing-dev
rag-processing-staging
rag-processing-prod
```

If artifacts need different retention, split later:

```text
rag-processing-temp-prod
rag-artifacts-retained-prod
```

### Object key convention

Use server-generated, tenant-scoped keys:

```text
tenants/{tenant_id}/documents/{document_id}/jobs/{job_id}/source/{drive_file_id}-{revision_id}.{ext}
tenants/{tenant_id}/documents/{document_id}/jobs/{job_id}/docling/document.json
tenants/{tenant_id}/documents/{document_id}/jobs/{job_id}/docling/images/{image_id}.png
tenants/{tenant_id}/documents/{document_id}/jobs/{job_id}/markdown/chapter-001.md
tenants/{tenant_id}/documents/{document_id}/jobs/{job_id}/normalized/document.txt
tenants/{tenant_id}/documents/{document_id}/jobs/{job_id}/chunks/chunks.jsonl
tenants/{tenant_id}/documents/{document_id}/jobs/{job_id}/manifests/result.json
```

Example:

```text
tenants/acme/documents/5bbf5a4f-2f6e-4ed9-9a74-6c158e1c58bb/jobs/8b5ccf3c-0e75-4f37-a73e-81994474c021/docling/document.json
```

### Temporary artifact retention

| Artifact | Default retention | Reason |
|---|---:|---|
| Source copy downloaded from Drive | 7 days | Retry parsing without another Drive download |
| Docling structured JSON | 14 days | Debug reconstruction and re-chunking |
| Extracted image/diagram artifacts | 7 days | Often large; retain briefly for diagnostic use |
| OCR page images | 3–7 days | High volume, generally not needed after success |
| Chapter Markdown/normalized text | 14–30 days | Enables re-chunking without extraction |
| Chunk JSONL artifact | 7–14 days | Enables recovery from failed database persistence |
| Chunks and embeddings | Long-lived in PostgreSQL | Used by retrieval |

### S3 lifecycle rule

Configure lifecycle cleanup for the temporary processing bucket. Example deletion after 14 days:

```json
{
  "Rules": [
    {
      "ID": "DeleteProcessingArtifactsAfter14Days",
      "Status": "Enabled",
      "Filter": { "Prefix": "tenants/" },
      "Expiration": { "Days": 14 }
    }
  ]
}
```

Use separate prefixes or buckets when different retention periods are necessary. Do not apply a broad expiration rule to a bucket that might later contain permanent/audit artifacts.

### S3 required security

- Enable S3 Block Public Access.
- Enable default encryption at rest (SSE-S3 initially is acceptable for an MVP; use SSE-KMS if required).
- Enforce TLS requests through bucket policy.
- Use least-privilege IAM roles and restrict actions to the intended bucket/prefix.
- Do not store AWS credentials in Drive files, source control, client-side code, or Modal container images.
- Use short-lived presigned URLs only when a browser/client needs direct upload or download.

## EC2 PostgreSQL + pgvector

### Important operating model

This is **self-managed Postgres**, not RDS. You are responsible for:

- Operating-system patching and package upgrades.
- PostgreSQL upgrades and pgvector compatibility.
- Database access control and TLS.
- Firewall/security-group configuration.
- Backups, restore testing, and recovery procedures.
- Disk capacity, EBS snapshots, monitoring, and alerting.
- Protecting the instance from public database exposure.

For an individual MVP this is reasonable. It should not be treated as production-grade high availability.

### EC2 instance recommendation

Select a Linux AMI you can maintain comfortably, typically Ubuntu LTS or Amazon Linux. Choose an EC2 type marked **Free Tier eligible in your own AWS account**. Availability and eligibility vary by account creation date and AWS Free Tier terms.

For this small RAG MVP, keep the instance focused on PostgreSQL. Do not also run heavy Docling/OCR workloads there; those belong on Modal. The database instance needs RAM for Postgres, pgvector indexes, connections, and the operating system, so constrain document count and vector dimensions while using a small instance.

### Network topology

Preferred conceptual topology:

```text
Internet
  |
  +-- HTTPS only --> FastAPI deployment
                        |
                        | private/controlled DB connection
                        v
                     EC2 PostgreSQL + pgvector

Modal worker
  |
  | controlled outbound DB connection
  v
EC2 PostgreSQL + pgvector
```

For a cost-sensitive MVP, you may begin with the EC2 instance in a public subnet, but **PostgreSQL itself must not be open to the world**.

Required rules:

- Security group: allow SSH port 22 only from your own fixed IP address, or preferably use AWS Systems Manager Session Manager instead of opening SSH.
- Security group: allow Postgres port 5432 only from known API/worker network sources.
- Never allow port 5432 from `0.0.0.0/0`.
- Use TLS for database clients that connect over the network.
- Do not install a database admin UI with unrestricted public access.

### Modal connectivity warning

A Modal worker runs outside your EC2 VPC unless you configure supported private networking. This means that direct Modal-to-EC2 Postgres access can require a publicly reachable endpoint restricted by IP/network rules, a secure tunnel/proxy, or Modal private networking.

For the simplest low-cost MVP, choose one of these two patterns:

| Pattern | Description | Recommended use |
|---|---|---|
| Modal writes artifacts to S3; FastAPI/local ingestion service writes to Postgres | Modal creates Docling JSON, Markdown, chunks, and optional embeddings in S3. A service that can securely reach Postgres performs the database write. | Best first option; avoids exposing Postgres to Modal |
| Modal writes directly to Postgres | Modal connects securely to EC2 Postgres and persists batches directly. | Use only after secure network access is solved without opening port 5432 broadly |

**Recommended initial pattern:** Modal writes all intermediate output to S3, while a FastAPI background process or an EC2-local ingestion consumer reads artifacts and writes them to Postgres. This preserves your Modal-heavy compute plan but avoids turning the database into a publicly exposed service.

### Provisioning steps

1. Create a dedicated EC2 security group.
2. Configure inbound rules: no public Postgres access; limit management access to your IP or use Session Manager.
3. Launch a Free Tier-eligible Linux EC2 instance.
4. Attach a small encrypted EBS volume sized for the database plus expected growth.
5. Assign an IAM instance profile with only the S3 read/write permissions needed by the ingestion consumer/backups.
6. Update the operating system and install PostgreSQL plus the pgvector extension package appropriate to the OS/Postgres version.
7. Configure PostgreSQL to listen only on localhost initially. Expand only to controlled private/authorized networks if required.
8. Configure `pg_hba.conf` with narrowly scoped users, hosts, and TLS settings.
9. Create a non-superuser application role and application database.
10. Enable pgvector and run schema migrations.
11. Configure automated backups to private S3 plus periodic encrypted EBS snapshots.
12. Test a full restore before storing important data.
13. Add CloudWatch agent/alarms for CPU, memory/disk indicators, instance status, and EBS free space.

### Example Ubuntu installation commands

The exact package names depend on Ubuntu/PostgreSQL versions. Treat the following as a starting outline and verify compatibility in your chosen AMI:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y postgresql postgresql-contrib
# Install a pgvector package available for the installed PostgreSQL version,
# or build/install it using the pgvector project's supported instructions.
```

After pgvector is installed, create the database and application role:

```bash
sudo -u postgres psql
```

```sql
CREATE ROLE rag_app LOGIN PASSWORD 'replace-with-secret-manager-managed-password';
CREATE DATABASE ragdb OWNER rag_app;
\c ragdb
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
```

Do not leave plaintext passwords in shell history, scripts, images, or Git. Prefer securely generated credentials and secrets injected at runtime.

### PostgreSQL configuration guidance

For an MVP, start conservatively:

- `listen_addresses = 'localhost'` if the DB writer runs on the same EC2 instance.
- Use a private address or carefully restricted interface only if a remote application must connect.
- Use TLS for all remote connections.
- Set a connection limit suitable for small instance memory.
- Use application-level connection pooling.
- Keep long-running OCR/extraction work out of Postgres transactions.

Example `pg_hba.conf` principle:

```text
# Local application/consumer access
local   ragdb   rag_app                            scram-sha-256

# Add remote rules only for explicitly allowed private hosts/networks.
# Never use 0.0.0.0/0 for the database application role.
hostssl ragdb   rag_app   10.0.0.0/16              scram-sha-256
```

### Backups and restore

Because EC2 Postgres is self-managed, backup is mandatory.

Minimum MVP approach:

1. Run nightly logical backups using `pg_dump`.
2. Encrypt backup objects in S3.
3. Retain a short rolling history, for example 7–14 daily backups.
4. Take EBS snapshots before significant upgrades/migrations.
5. Test restoring to a separate test database/instance regularly.
6. Record the restore runbook in the repository.

Example backup pattern:

```bash
pg_dump --format=custom --no-owner --no-privileges \
  --dbname="$DATABASE_URL" \
  > "/tmp/ragdb-$(date +%F).dump"
aws s3 cp "/tmp/ragdb-$(date +%F).dump" \
  "s3://rag-postgres-backups-prod/daily/ragdb-$(date +%F).dump"
rm -f "/tmp/ragdb-$(date +%F).dump"
```

Run this via a systemd timer, cron, or a scheduled process that has access to the database and narrowly scoped S3 write permission. Do not forget that S3 backup storage and EBS snapshots may generate charges outside a Free Tier allowance.

## Database schema

Choose the `vector(n)` dimension that exactly matches the embedding model. The below example uses 1536 dimensions; replace it if the selected embedding model differs.

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE tenants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,

  source_type text NOT NULL DEFAULT 'google_drive',
  drive_file_id text NOT NULL,
  drive_revision_id text,
  drive_modified_time timestamptz,
  drive_web_view_link text,

  original_filename text NOT NULL,
  mime_type text,
  byte_size bigint,
  sha256 text,

  latest_s3_prefix text,
  extraction_json_s3_uri text,
  normalized_text_s3_uri text,
  chapter_markdown_s3_prefix text,

  status text NOT NULL DEFAULT 'discovered',
  status_message text,
  page_count integer,
  indexed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),

  CHECK (status IN (
    'discovered', 'queued', 'downloading', 'extracting',
    'reconstructing', 'chunking', 'embedding', 'indexed', 'failed', 'deleted'
  )),
  UNIQUE (tenant_id, drive_file_id)
);

CREATE INDEX documents_tenant_status_idx
  ON documents (tenant_id, status);

CREATE TABLE ingestion_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,

  source_revision_id text,
  artifact_s3_prefix text NOT NULL,
  status text NOT NULL DEFAULT 'queued',
  attempt_count integer NOT NULL DEFAULT 0,
  parser_name text,
  parser_version text,
  embedding_model text,
  chunking_strategy_version text,
  error_code text,
  error_message text,
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz,

  CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled'))
);

CREATE INDEX ingestion_jobs_next_idx
  ON ingestion_jobs (status, created_at);

CREATE TABLE document_chunks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,

  chunk_index integer NOT NULL,
  content text NOT NULL,
  token_count integer,
  page_from integer,
  page_to integer,
  char_start integer,
  char_end integer,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  embedding vector(1536),
  created_at timestamptz NOT NULL DEFAULT now(),

  UNIQUE (document_id, chunk_index)
);

CREATE INDEX document_chunks_document_idx
  ON document_chunks (document_id, chunk_index);

CREATE INDEX document_chunks_tenant_idx
  ON document_chunks (tenant_id);

-- Add after validating pgvector version and available memory/dataset behavior.
CREATE INDEX document_chunks_embedding_hnsw_idx
  ON document_chunks USING hnsw (embedding vector_cosine_ops);
```

### Retrieval query

Every retrieval request must be scoped by a server-derived tenant ID:

```sql
SELECT
  id,
  document_id,
  content,
  page_from,
  page_to,
  metadata,
  1 - (embedding <=> :query_embedding) AS similarity
FROM document_chunks
WHERE tenant_id = :tenant_id
  AND embedding IS NOT NULL
ORDER BY embedding <=> :query_embedding
LIMIT 12;
```

Do not allow a browser client to bypass tenancy by supplying an arbitrary `tenant_id`.

## Modal processing workflow

### Processing responsibilities

Modal performs:

1. Downloading the selected Drive file.
2. Validating extension, MIME type, size, and optional magic bytes.
3. Uploading the immutable source copy to S3.
4. Running Docling parsing and layout extraction.
5. Running OCR only for scanned/image-only input where needed.
6. Writing Docling structured JSON and extracted diagrams/image artifacts to S3.
7. Reconstructing chapter-wise Markdown from the structured JSON.
8. Writing Markdown and normalized text to S3.
9. Chunking content with page/heading/chapter metadata.
10. Generating embeddings in batches.
11. Writing a chunk/embedding JSONL artifact and result manifest to S3.
12. Reporting status or structured failures to the database/API.

### Recommended first persistence pattern

```text
Modal:
  Drive file -> S3 source copy -> Docling JSON -> chapter Markdown
  -> chunks + embeddings JSONL -> S3 result artifacts

FastAPI background consumer or EC2-local worker:
  S3 chunks/embeddings JSONL -> PostgreSQL + pgvector
```

This keeps Postgres private on EC2 and avoids requiring Modal to connect directly to the database during the free-tier MVP.

### Later direct-write pattern

After secure private networking, a controlled proxy, or a safe allow-list is established, Modal may write chunk batches directly to Postgres. Preserve the same job IDs, S3 artifacts, idempotency checks, and status model so the transport can change without rewriting the pipeline.

### Idempotency rules

Each job must be safe to retry:

1. Atomically claim a queued job and mark it `running`.
2. Validate that the Drive revision still matches the intended source revision.
3. Write artifacts under an immutable, job-specific S3 prefix.
4. Keep chunk output versioned or delete/recreate previous chunks in a controlled transaction.
5. Enforce `UNIQUE (document_id, chunk_index)`.
6. Verify expected chunk count before setting document status to `indexed`.
7. Record error code, error message, attempt count, and timestamps on failure.

### Chunk defaults

Start with:

- Heading-aware chunking.
- 400–800 tokens per chunk.
- 10–20% overlap.
- Per-chunk document title, chapter, heading, page range, and source-location metadata.
- Careful handling of tables, diagrams, and flowcharts; preserve references to their extracted artifacts rather than stuffing base64 image payloads into embedding text.

## End-to-end flow

### 1. Detect Drive changes

1. FastAPI scheduler lists files in the approved Drive folder.
2. It compares Drive file ID/version to Postgres metadata.
3. It creates or updates `documents`.
4. It creates a `queued` ingestion job with a unique S3 artifact prefix.
5. It invokes the Modal function with `job_id`.

### 2. Process in Modal

1. Modal claims/starts the job.
2. Downloads the Drive file and computes SHA-256.
3. Copies source material to S3.
4. Runs Docling/OCR and writes structured JSON to S3.
5. Reconstructs chapter Markdown and writes it to S3.
6. Chunks and generates embeddings.
7. Writes chunk/embedding JSONL and a manifest to S3.
8. Signals that artifacts are ready for database persistence.

### 3. Persist on EC2/private service

1. A private consumer running alongside the database, or another securely connected API process, reads the result manifest from S3.
2. It validates document/job/source revision identity.
3. It inserts/replaces chunks and embeddings in batches.
4. It updates document artifact URIs and indexing metadata.
5. It marks the document `indexed` and job `completed`.
6. On error, it marks job/document `failed` without silently hiding it from the operator.

### 4. Retrieve

1. User calls `POST /search` or `POST /chat`.
2. FastAPI authenticates user and derives tenant membership.
3. FastAPI embeds the query with the same embedding model family.
4. It runs a tenant-filtered pgvector similarity search.
5. It optionally reranks results.
6. It constructs LLM context using chunk content plus citation fields.
7. It returns grounded output with title, chapter/heading, and page references.

## API shape

Suggested first endpoints:

```text
POST   /drive/sync
GET    /documents
GET    /documents/{document_id}
POST   /documents/{document_id}/reindex
DELETE /documents/{document_id}
GET    /jobs/{job_id}
POST   /search
POST   /chat
```

The first MVP does not need a user-facing file-upload endpoint if Google Drive is the only source. Add presigned S3 upload/download APIs later only when the product needs direct application uploads or artifact access.

## Security checklist

### AWS account controls

- Turn on MFA for the AWS root account; do not use root credentials for normal work.
- Create a least-privilege IAM user/role for development.
- Enable AWS Budgets and alert at low thresholds.
- Review Cost Explorer and Free Tier usage routinely.
- Do not create a NAT Gateway for this MVP unless explicitly required and budgeted.

### EC2 controls

- Prefer AWS Systems Manager Session Manager over public SSH.
- If SSH is needed, key-based authentication only; allow it only from your current fixed IP.
- Disable password SSH login and root SSH login.
- Apply OS security updates.
- Restrict port 5432 to private/approved callers; never public Internet.
- Use a dedicated non-superuser database role for the application.
- Use database TLS for every remote connection.
- Backup database and test restores.

### S3 controls

- Block Public Access enabled.
- Encryption enabled.
- Bucket policy denies insecure transport.
- Lifecycle expiration configured for temporary artifacts.
- IAM permissions scoped to required bucket/prefix/actions.

### Application controls

- Drive access is limited to an approved source folder.
- Tenant identity is derived server-side.
- Every vector query contains a tenant condition.
- Secrets are injected through environment/secret stores, not committed.
- Logs do not contain source documents, presigned URLs, OAuth tokens, database passwords, or AWS credentials.

## Local development

Continue to use Docker locally for rapid development. Use local Postgres + pgvector and MinIO to emulate database/S3 behavior without AWS usage.

```yaml
services:
  postgres:
    image: pgvector/pgvector:pg16
    environment:
      POSTGRES_DB: ragdb
      POSTGRES_USER: rag_app
      POSTGRES_PASSWORD: local_development_only
    ports:
      - "5432:5432"
    volumes:
      - postgres_data:/var/lib/postgresql/data

  minio:
    image: minio/minio:latest
    command: server /data --console-address ":9001"
    environment:
      MINIO_ROOT_USER: minioadmin
      MINIO_ROOT_PASSWORD: minioadmin_local_only
    ports:
      - "9000:9000"
      - "9001:9001"
    volumes:
      - minio_data:/data

volumes:
  postgres_data:
  minio_data:
```

Example local configuration:

```bash
DATABASE_URL=postgresql+psycopg://rag_app:local_development_only@localhost:5432/ragdb
AWS_REGION=eu-central-1
S3_ENDPOINT_URL=http://localhost:9000
S3_PROCESSING_BUCKET=rag-processing-local
AWS_ACCESS_KEY_ID=minioadmin
AWS_SECRET_ACCESS_KEY=minioadmin_local_only
EMBEDDING_DIMENSIONS=1536
```

In AWS production/MVP deployment, omit `S3_ENDPOINT_URL` and use an IAM role rather than static access keys when running code on EC2.

## Build sequence

1. Set AWS Budget alerts and verify actual EC2 Free Tier eligibility for the account.
2. Build the entire pipeline locally first using Docker Postgres + pgvector and MinIO.
3. Create private S3 processing buckets with Block Public Access, encryption, and lifecycle rules.
4. Create restricted IAM policies for S3 access.
5. Launch an EC2 Free Tier-eligible Linux instance with encrypted EBS storage.
6. Harden instance access: Session Manager or IP-restricted SSH; no public Postgres port.
7. Install PostgreSQL and pgvector; create application database/user; enable `vector` extension.
8. Configure database backup to a separate private S3 backup path and test restoration.
9. Implement Drive polling and source revision detection.
10. Implement Modal Docling/OCR/Markdown/chunking pipeline that writes artifacts to S3.
11. Implement an EC2-local/private ingestion consumer that persists chunks and embeddings from S3 to pgvector.
12. Implement FastAPI tenant-safe retrieval and chat endpoints.
13. Test re-ingestion after a Drive file update, job retries, deletion, and lifecycle cleanup.
14. Review actual AWS costs before adding extra networking or managed services.

## Definition of done

The MVP is successful when an authorized user can:

1. Add a supported document to an approved Google Drive source folder.
2. Have the system detect a new/changed Drive file using Drive file ID and revision/version.
3. Have Modal download and process the document with Docling/OCR as needed.
4. Have source copies, JSON, Markdown, and temporary artifacts written privately to S3.
5. Have a private consumer persist chunks and embeddings into PostgreSQL + pgvector on EC2.
6. Query only the permitted tenant corpus through FastAPI.
7. Receive grounded responses with source title, page, chapter, or heading citations.
8. See usable job status and failure messages.
9. Reprocess a changed Drive document without duplicate chunks.
10. Delete a document's vectors/chunks and its associated S3 prefix.
11. Automatically clean temporary S3 artifacts through lifecycle policies.
12. Restore the PostgreSQL database successfully from a tested backup.

## Non-goals for the first MVP

- Amazon RDS or Aurora PostgreSQL.
- A separate dedicated vector database such as Pinecone, Qdrant, Weaviate, or Milvus.
- High availability, multi-AZ failover, or multi-region disaster recovery.
- Fully automatic Drive webhooks before polling is reliable.
- Broad support for every document format or perfect layout/table extraction.
- Advanced hybrid retrieval, reranking, knowledge graphs, or agent workflows before retrieval quality is measured.
- Exposing Postgres publicly to simplify Modal connectivity.

The priority is a secure, inspectable, low-cost system: Drive for source documents, S3 for temporary Docling-based artifacts, Modal for expensive processing, and self-managed PostgreSQL + pgvector on an EC2 Free Tier-eligible instance for the durable RAG index.

---

## Implementation Status (2026-09-09)

### Completed: Document Summarizer Service (Stage 1 — Layout-aware parsing)

The document summarizer service (`src/policifer/document_summarizer_service.py`) has been built and deployed as a **FastAPI web service on Modal** with GPU-accelerated Docling processing and S3 artifact storage.

#### Architecture as built

```text
Client (curl / browser / Colab)
  │
  │  POST /summarize
  v
Modal FastAPI endpoint
  │
  │  Spins up T4 GPU container
  v
DocumentSummarizerService (Modal @app.cls)
  ├── Authenticates to Google Drive (service account)
  ├── Downloads PDF from shared Drive folder
  ├── Parses in page-batches with Docling (OCR + VLM + table extraction)
  ├── Uploads each batch JSON to AWS S3
  └── Returns batch metadata (S3 keys, page ranges)

GET /results/{version}/{document_name}
  └── Lists batch JSON files stored in S3

GET /results/{version}/{document_name}/{filename}
  └── Returns specific Docling JSON from S3
```

#### Infrastructure

| Component | Detail |
|---|---|
| **Compute** | Modal T4 GPU, 1-hour timeout |
| **Container image** | Debian slim + docling[vlm] + torch + torchvision + rapidocr + boto3 |
| **Google Drive auth** | Service account (`rag-ingestion-service@policifer.iam.gserviceaccount.com`), credentials in Modal Secret `google-drive-sa` |
| **S3 bucket** | `policifer-rag-processing-dev` in `eu-north-1`, Block Public Access enabled, SSE-S3 encryption |
| **S3 key convention** | `tenants/{tenant_id}/documents/{document_name}/v{version}/docling/{filename}.json` |
| **AWS auth** | IAM access key in Modal Secret `aws-s3-credentials` |

#### Verified endpoints

| Endpoint | Method | Status |
|---|---|---|
| `/health` | GET | ✅ Verified |
| `/summarize` | POST | ✅ Verified with `Sample_Policy` (10 pages, 2 batches) |
| `/results/{version}/{document_name}` | GET | ✅ Verified — lists S3 objects |
| `/results/{version}/{document_name}/{filename}` | GET | ✅ Verified — returns full Docling JSON |

#### Live URL

```
https://sandeep-111903--policifer-document-summarizer-fastapi-app.modal.run
```

### What remains from the build sequence

| Step | Status |
|---|---|
| 1. AWS Budget alerts | Not yet configured |
| 2. Local Docker Postgres + MinIO | Replaced by AWS EC2 PostgreSQL |
| 3. S3 bucket with security | ✅ Done |
| 4. IAM policies | Partially done |
| 5-8. EC2 PostgreSQL + pgvector | ✅ Done |
| 9. Drive polling / sync | Not yet started |
| 10. Modal Docling pipeline → S3 | ✅ Done |
| 11. Modal S3 parser (S3 → pgvector) | ✅ Done |
| 12. Modal Figure Enrichment | ✅ Done |
| 13. FastAPI retrieval + chat endpoints | Not yet started |

### Completed: S3 to PostgreSQL Parser (Stage 2)

The parser reads batch JSON files from S3, builds structured hierarchical records (documents, sections, blocks, figures), uploads extracted figures to S3, and writes the structured metadata to PostgreSQL.
- **Service:** `ParseS3Service` in `src/policifer/parse_s3_to_postgres_service.py`
- **Infrastructure:** Deployed as a Modal FastAPI endpoint. 
- **Database:** Now connects to a cloud-hosted AWS EC2 `t3.micro` instance running PostgreSQL 16 + `pgvector`, removing the need for local Docker Postgres.
- **Figures:** Figure images are successfully extracted from Docling Base64 and stored in the S3 bucket (`/figures` prefix). Database records default to `description_status = 'PENDING'`.

### Completed: Figure Enrichment Service (Stage 5)

The enrichment service processes pending figures via a vision-language pipeline to generate structural JSON representations of diagrams, flowcharts, and tables.
- **Service:** `FigureEnrichmentService` in `src/policifer/figure_enrichment_service.py`
- **Classification:** Uses LiteLLM with `openai/gpt-4o-mini` to categorize images and skip non-informative graphics (e.g. `DECORATIVE`, `LOGO`).
- **Enrichment VLM:** Uses Docling's native integration with `HuggingFaceTB/SmolVLM-Instruct`, executed locally on a Modal T4 GPU container.
- **Output:** The returned prose is structured into a strict JSON format (via LLM structuring) including a new `summary` column, and stored in the `figure_annotations` PostgreSQL table.
- **Deployment:** Deployed as a serverless Modal FastAPI endpoint. Verified end-to-end processing of `Sample_Policy` figures (`DECISION_TREE`, `DATA_CHART` enriched, `DECORATIVE` skipped).

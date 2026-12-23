# Standalone FDI (`fdi_core`) — Terraform AWS MVP-1 Infrastructure Specification

> **Status**: **LOCKED (Post-Panel Review — All IT Admin Findings Rectified, Ready for Sprint 0 `terraform validate`)**
> **Target Layout**: `infra/terraform/bootstrap/` (S3 remote state) + `infra/terraform/mvp1/` (MVP-1 AWS stack)
> **Region**: **`eu-central-1` (Frankfurt)** or **`eu-north-1` (Stockholm)** *(configurable via `var.aws_region`; both EU sovereign)*
> **Monthly Cost Cap**: **Strictly `<= €25/month`** *(alert lowered to **`$20`**, hard cap at **`$27`**, zero NAT GW / VPC endpoint / Elastic IP traps)*
> **Legacy Cleanup**: Sunsets existing manual `policifer-postgres` (`t3.micro` in `eu-north-1`, ~€11–12/mo, open ports `5432`/`22`, unencrypted EBS) once v1 data disposition is confirmed, so only **one** consolidated host runs.

---

## 1. Hardened Terraform Module Layout (`infra/terraform/mvp1/`)

| Module | AWS Resources Provisioned | Panel Rectifications Applied |
|---|---|---|
| **`bootstrap/main.tf`** | Dedicated versioned, SSE-S3 encrypted Terraform state S3 bucket (local state initially → `init -migrate-state`). | Solves state bootstrap chicken-and-egg; uses SSE-S3 (not stack KMS key) + Terraform `>= 1.10` native S3 `use_lockfile`. |
| **`providers.tf` & `variables.tf`** | AWS provider `~> 5.x`, mandatory cost tags (`Project=FDI`, `Env=mvp1`, `ManagedBy=Terraform`, `Owner`), `aws_region`, `alert_email`, `domain_name`. | Personal email & Cloudflare token supplied strictly via untracked `terraform.tfvars` / SSM (never in Git). |
| **`network.tf`** | Dedicated VPC (`10.42.0.0/16`), **public subnet only** (no NAT Gateway, no paid SSM interface endpoints), **free S3 Gateway VPC endpoint**, Security Group allowing **ONLY inbound TCP `443` (+ optional `80` for ACME HTTP-01)** and **zero inbound SSH (`22`)**; egress `443`/`80` only. | Eliminates ~€35/mo NAT Gateway and ~€24/mo SSM interface endpoint traps; Keycloak `/admin` & Temporal UI stay off Caddy (reached strictly via SSM port-forwarding). |
| **`compute.tf`** | Single **`t4g.medium`** (ARM64 Graviton, 2 vCPU, **4 GB RAM**, Ubuntu 24.04 ARM64) with **`credit_specification { cpu_credits = "standard" }`** (prevents surprise unlimited vCPU charges), **IMDSv2 `http_tokens = "required"` with `http_put_response_hop_limit = 2`** (so Docker containers can use the IAM instance role for S3 presigning while SSRF blocks `169.254.169.254`), **30 GB encrypted `gp3` EBS**, **2 GB swap (`vm.swappiness=10`) + `earlyoom`**, Docker `local` log driver (`10m × 3`), `journald <= 200M`, and staggered `unattended-upgrades`. | Prevents swap-thrash and disk-full failures; tunes total steady RSS to **~2.6 GB**: Keycloak `--optimized` (`-Xmx384m`, `KC_CACHE=local`), custom ARM64 Kogito/Quarkus DMN (`-Xmx256m`), **Temporal dev server on SQLite** (`~200 MB`), merged FastAPI+Worker (`~350 MB`), Postgres 16 (`shared_buffers=256MB`), OPA (`50 MB`), Caddy (`40 MB`). |
| **`auto_stop.tf`** | Coordinated **3-stage nightly EventBridge Scheduler + DLM lifecycle**:<br>1. **21:40 CET**: EventBridge invokes `ssm:SendCommand` running `pg_dumpall --globals` + `pg_dump -Fc` uploaded encrypted to S3 (with optional free dead-man alert ping).<br>2. **22:00 CET**: EventBridge stops the `t4g.medium` instance (`~330 hrs/mo` active).<br>3. **23:00 CET**: **Amazon DLM** takes a daily encrypted EBS snapshot (retains last 3, works on stopped volumes → realistic RTO `< 1h`, RPO `<= 24h`).<br>4. **Boot DNS Updater**: On instance start, a small boot script updates the **Cloudflare DNS** A-record for `*.api.<domain>` with the new auto-assigned public IP (saving €3.4/mo vs. Elastic IP while keeping Caddy Let's Encrypt TLS 1.3 renewals working). | Fixes the broken 02:00 backup-on-stopped-host bug and changing-IP TLS failure. |
| **`storage.tf`** | Two private S3 buckets (Block Public Access ON, TLS-only policy, SSE-KMS with **S3 Bucket Keys enabled**):<br>1. `fdi-mvp1-documents-<acct>` — Versioning + **Object Lock Governance mode** *(no default bucket retention; per-object 7-day retention on Verified Snapshot anchors only; lifecycle expires noncurrent versions)*.<br>2. `fdi-mvp1-backups-<acct>` — Encrypted `pg_dump` backups, 30-day lifecycle expiry, **no Object Lock**. | Prevents the undeletable Compliance-mode trap while preserving WORM anchor governance; `s3:BypassGovernanceRetention` is explicitly denied to the EC2 role. |
| **`secrets_iam.tf`** | Least-privilege EC2 **IAM Instance Profile** (S3 documents/backups + SSM Session Manager + **AWS SSM Parameter Store `SecureString`** read-only under `/fdi/mvp1/*` + ECR pull + CloudWatch 3-metric push). | Replaces paid Secrets Manager (`$1.50/mo`) with **free SSM Parameter Store `SecureString`** for MVP-1 (swappable to Secrets Manager / OpenBao in Launch) and retires static AWS keys & SSH `.pem` files. |
| **`budgets.tf`** | 1. **AWS Budgets**: Monthly cap `$27 USD` (~€25) with SNS alerts at **50% ($13.50)**, **$20 early warning (VAT safety buffer)**, **80% actual/forecasted**, and **100% actual/forecasted** (+ optional 100% EC2 auto-stop Budget Action).<br>2. **AWS Cost Anomaly Detection** (free) + CloudWatch Alarms (`StatusCheckFailed`, `CPUCreditBalance`, 7-day log retention) + ECR repo (lifecycle keep last 5 images). | Protects strictly against VAT push-over and silent CloudWatch log growth. |

---

## 2. Corrected Monthly AWS Cost Table (`eu-central-1`, ~330 hrs/month)

| Item | Configuration | Est. €/month |
|---|---|---|
| EC2 `t4g.medium` (`cpu_credits = "standard"`) | ~330 hrs/mo with 22:00 auto-stop | **11.70** |
| Public IPv4 (auto-assigned, running hours only) | No Elastic IP (+€3.40 saved) | **1.50** |
| EBS `gp3` (30 GB encrypted) + 3 DLM snapshots | Root + Docker + 2 GB swap | **3.15** |
| S3 (~20 GB + Bucket Keys) + 1 KMS CMK | Documents + nightly `pg_dump` | **1.70** |
| **SSM Parameter Store `SecureString`** | Replaces Secrets Manager (€1.50 saved) | **0.00** |
| CloudWatch (3 custom metrics + 7-day logs) + ECR | Mem/Swap/Disk + last 5 ARM64 images | **1.15** |
| Cloudflare DNS + EventBridge + SNS + SSM + Budgets | Free-tier services | **0.00** |
| **Total AWS Control Plane (ex-VAT)** | *(Modal 4 endpoints billed separately via Modal cap)* | **≈ €19.20 / month** |
| **Incl. 21% VAT (if personal account, no VAT ID)** | *(Comfortably under €25/month!)* | **≈ €23.25 / month** |

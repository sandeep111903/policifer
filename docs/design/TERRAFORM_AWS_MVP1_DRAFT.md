# Standalone FDI (`fdi_core`) — Terraform AWS MVP-1 Infrastructure Draft

> **Status**: **DRAFT FOR REVIEW & SIGN-OFF** *(Zero Terraform `.tf` files applied and zero AWS resources provisioned yet. Target execution: Sprint 0.)*
> **Region**: **`eu-central-1` (Frankfurt)** — EU data sovereignty baseline
> **Monthly Cost Cap**: **Strictly `<= €25/month`** *(hard AWS Budgets cap at `$27 USD` + optional 100% auto-stop action)*
> **Target Layout**: `infra/terraform/mvp1/` (standard Terraform / OpenTofu-compatible HCL, remote state in versioned encrypted S3 bucket)

---

## 1. Proposed Terraform Module Structure (`infra/terraform/mvp1/`)

| File / Module | AWS Resources Provisioned | MVP-1 vs. Full Product Launch Upgrade Path |
|---|---|---|
| **`providers.tf` & `backend.tf`** | AWS provider pinned (`~> 5.x`), `eu-central-1`, mandatory default cost tags (`Project=FDI`, `Env=mvp1`, `ManagedBy=Terraform`, `Owner`), encrypted S3 remote state with native S3 lockfile. | Same modules promoted across `envs/dev`, `envs/staging`, `envs/prod` via GitHub Actions. |
| **`network.tf`** | Dedicated VPC (`10.42.0.0/16`), public subnet for Caddy TLS ingress + private subnets ready for Pilot RDS, Security Group allowing **ONLY inbound TCP `443` (HTTPS)** and **zero inbound SSH (`22`)** *(access strictly via AWS SSM Session Manager — retires `policifer-ec2-key.pem`!)*. | Launch adds private NAT/VPC Endpoints (PrivateLink) for EU vLLM GPUs, RDS Multi-AZ, and WAF on ALB/Envoy. |
| **`compute.tf`** | Single **`t4g.medium`** (2 vCPU ARM64 Graviton, **4 GB RAM**, Ubuntu 24.04 ARM64) + **30 GB `gp3` encrypted EBS** + cloud-init user-data configuring **4 GB swap safety net**, Docker Engine, non-root user, and private Docker bridge network for the deterministic control plane (`FastAPI`, `Temporal`, `Apache KIE DMN`, `Postgres 16/pgvector`, `Keycloak`, `OPA`, `Caddy`). | Launch swaps single EC2 for EKS/ECS + managed RDS Multi-AZ + separate GPU node group (zero app code change). |
| **`auto_stop.tf`** | **Amazon EventBridge Scheduler** + minimal IAM role invoking `ec2:StopInstances` automatically every night (e.g., **22:00 CET**) so the host only runs when you start it on-demand for dev/demos (~10–12 hrs/day active = **~€11–14/mo** instead of ~€25/mo 24/7). | Disabled in Pilot/Prod (`99.5%–99.9%` always-on SLA). |
| **`storage.tf`** | Two private S3 buckets (Block Public Access ON, TLS-only bucket policy, SSE-KMS):<br>1. `fdi-mvp1-documents-<account>` — **Versioning + S3 Object Lock (Governance mode in MVP-1 → Compliance mode in Launch)** for tenant `<tenant_slug>/...` uploads & Verified Snapshot hash anchors.<br>2. `fdi-mvp1-backups-<account>` — Nightly encrypted `pg_dump` backups with 30-day lifecycle expiry. | Launch adds per-tenant AWS KMS CMK / BYOK and cross-region replication. |
| **`secrets_iam.tf`** | Least-privilege EC2 **IAM Instance Profile** (scoped strictly to the 2 S3 buckets, SSM Session Manager, and Secrets Manager read-only — eliminating static `AWS_ACCESS_KEY_ID` on the server!) + empty **AWS Secrets Manager** placeholders (`fdi/mvp1/db`, `fdi/mvp1/ai_endpoints`, `fdi/mvp1/keycloak`, `fdi/mvp1/webhooks`) populated manually after key rotation. | Launch switches to per-tenant secrets / OpenBao (BYOC) + automated rotation Lambdas. |
| **`budgets.tf`** *(Cost Guardrail)* | 1. **AWS Budgets**: Monthly cost cap **`$27 USD` (~€25/mo)** with **Amazon SNS** email/SMS notifications at **50% Actual**, **80% Actual & Forecasted**, and **100% Actual & Forecasted**.<br>2. **Optional 100% Kill-Switch**: AWS Budget Action automatically stopping the `t4g.medium` EC2 instance if monthly spend crosses `$27`.<br>3. **AWS Cost Anomaly Detection**: Free daily monitor alerting SNS on unexpected spend spikes + Free Tier 85% alert. | Enterprise Pilot/Prod replaces hard EC2 kill-switch with FinOps alerting only (so production never auto-stops). |

---

## 2. Estimated Monthly AWS Cost Breakdown (MVP-1 in `eu-central-1`)

| Resource | Configuration | Est. Monthly Cost |
|---|---|---|
| EC2 `t4g.medium` (On-Demand) | ~10–12 hrs/day with overnight auto-stop (~330 hrs/mo) | **~€11 – €13** |
| EBS `gp3` (30 GB encrypted) | Root volume + Docker volumes + 4 GB swap | **~€2.60** |
| S3 Storage + Requests + KMS | Synthetic docs + nightly `pg_dump` (shared KMS key) | **~€1.50 – €2.00** |
| AWS Secrets Manager | 4 grouped JSON secrets (`$0.40/secret/mo`) | **~€1.50** |
| AWS Budgets + SNS + Cost Anomaly + SSM | Standard free-tier coverage | **€0.00** |
| **Total AWS Control Plane** | *(Modal 4 endpoints billed separately via Modal Spend Limit, ~€3–5/mo)* | **~€17 – €19 / month** *(comfortably under €25)* |

---

## 3. Quick Confirmation Items Before Writing Sprint 0 Terraform HCL

1. **Email for AWS Budget & Anomaly SNS Alerts**: Confirm which alert channel you want wired (we'll pass your email via a non-committed `terraform.tfvars` variable so zero personal emails sit in Git).
2. **Overnight Auto-Stop Schedule**: Confirm default **22:00 CET** auto-stop (with manual 1-click start via AWS Console/CLI before dev or demo sessions), and whether you want the **100% `$27` EC2 auto-stop Budget Action** enabled for MVP-1.
3. **Domain / HTTPS**: Do you have a domain/subdomain for Caddy automatic Let's Encrypt TLS 1.3 (e.g., `fdi-mvp.yourdomain.com`), or should Sprint 0 start with a DuckDNS/nip.io hostname until you assign a custom domain?
4. **SSH-Less Access via AWS SSM**: Confirm retiring `policifer-ec2-key.pem` completely in favor of **AWS Systems Manager Session Manager** (zero port 22 exposed, zero SSH keys to manage/rotate).

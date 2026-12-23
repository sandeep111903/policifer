variable "aws_region" {
  type        = string
  default     = "eu-central-1"
  description = "EU sovereign region (eu-central-1 Frankfurt or eu-north-1 Stockholm)."
}

variable "env_name" {
  type    = string
  default = "mvp1"
}

variable "owner" {
  type    = string
  default = "fdi-team"
}

variable "instance_type" {
  type        = string
  default     = "t4g.medium"
  description = "ARM64 Graviton 2 vCPU / 4 GB RAM control-plane host."
}

variable "ebs_volume_gb" {
  type    = number
  default = 30
}

variable "alert_email" {
  type        = string
  description = "Email for AWS Budgets (50%, $20, 80%, 100%) and Cost Anomaly SNS alerts. Supply via untracked terraform.tfvars."
}

variable "monthly_budget_usd" {
  type        = number
  default     = 27
  description = "Hard AWS Budget cap in USD (~EUR 25/month)."
}

variable "enable_budget_autostop_action" {
  type        = bool
  default     = true
  description = "Automatically stop the MVP-1 EC2 instance if monthly AWS spend reaches 100% of cap."
}

variable "schedule_timezone" {
  type    = string
  default = "Europe/Amsterdam"
}

variable "backup_cron" {
  type        = string
  default     = "cron(40 21 * * ? *)"
  description = "Runs pg_dump via SSM at 21:40 local time, 20 minutes before overnight auto-stop."
}

variable "autostop_cron" {
  type        = string
  default     = "cron(0 22 * * ? *)"
  description = "Stops MVP-1 EC2 instance at 22:00 local time to stay under EUR 25/month."
}

variable "domain_name" {
  type        = string
  default     = ""
  description = "Optional custom domain managed on Cloudflare DNS for wildcard *.api.<domain> TLS."
}

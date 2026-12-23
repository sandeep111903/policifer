# Step 0 Bootstrap Stack — Creates the encrypted, versioned S3 bucket for Terraform remote state.
# Run once with local state (`terraform init && terraform apply`), then configure backend in ../mvp1/providers.tf.

terraform {
  required_version = ">= 1.10.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.80"
    }
  }
}

variable "aws_region" {
  type        = string
  default     = "eu-central-1"
  description = "EU AWS region for Terraform state (eu-central-1 or eu-north-1)."
}

variable "owner" {
  type    = string
  default = "fdi-team"
}

provider "aws" {
  region = var.aws_region
  default_tags {
    tags = {
      Project   = "FDI"
      Env       = "mvp1-bootstrap"
      ManagedBy = "Terraform"
      Owner     = var.owner
    }
  }
}

data "aws_caller_identity" "current" {}

resource "aws_s3_bucket" "tf_state" {
  bucket = "fdi-mvp1-tfstate-${data.aws_caller_identity.current.account_id}-${var.aws_region}"
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "tf_state" {
  bucket = aws_s3_bucket.tf_state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "tf_state" {
  bucket = aws_s3_bucket.tf_state.id
  rule {
    apply_server_side_encryption_by_default {
      # Deliberately SSE-S3 (not stack KMS key) to avoid bootstrap circular dependency
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "tf_state" {
  bucket                  = aws_s3_bucket.tf_state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

output "state_bucket_name" {
  value = aws_s3_bucket.tf_state.bucket
}

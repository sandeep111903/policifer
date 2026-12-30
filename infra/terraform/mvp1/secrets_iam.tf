# Least-privilege EC2 Instance Profile + FREE SSM Parameter Store SecureString (replaces paid Secrets Manager).
# Retires static AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY and SSH .pem files on the server.

resource "aws_iam_role" "fdi_host" {
  name = "fdi-${var.env_name}-host-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# SSM Session Manager (replaces SSH port 22 + .pem key)
resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.fdi_host.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "fdi_host_inline" {
  name = "fdi-${var.env_name}-least-privilege"
  role = aws_iam_role.fdi_host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "S3DocumentsAndBackups"
        Effect = "Allow"
        Action = [
          "s3:PutObject", "s3:GetObject", "s3:HeadObject",
          "s3:ListBucket", "s3:PutObjectRetention", "s3:DeleteObject"
        ]
        Resource = [
          aws_s3_bucket.documents.arn, "${aws_s3_bucket.documents.arn}/*",
          aws_s3_bucket.backups.arn, "${aws_s3_bucket.backups.arn}/*"
        ]
      },
      {
        Sid      = "ExplicitDenyGovernanceBypass"
        Effect   = "Deny"
        Action   = ["s3:BypassGovernanceRetention", "s3:DeleteBucket"]
        Resource = [aws_s3_bucket.documents.arn, "${aws_s3_bucket.documents.arn}/*"]
      },
      {
        Sid      = "KmsForS3AndSsm"
        Effect   = "Allow"
        Action   = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey*"]
        Resource = [aws_kms_key.fdi.arn]
      },
      {
        Sid    = "FreeSsmParameterStoreRead"
        Effect = "Allow"
        Action = ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath"]
        Resource = [
          "arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter/fdi/${var.env_name}/*"
        ]
      },
      {
        Sid    = "TenantOnboardingSsmVaultWrite"
        Effect = "Allow"
        Action = ["ssm:PutParameter"]
        Resource = [
          "arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter/fdi/${var.env_name}/tenants/*"
        ]
      },
      {
        Sid    = "EcrPullOnly"
        Effect = "Allow"
        Action = [
          "ecr:GetAuthorizationToken", "ecr:BatchGetImage",
          "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"
        ]
        Resource = ["*"]
      },
      {
        Sid      = "CloudWatchMetricsAndLogs"
        Effect   = "Allow"
        Action   = ["cloudwatch:PutMetricData", "logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = ["*"]
      }
    ]
  })
}

resource "aws_iam_instance_profile" "fdi_host" {
  name = "fdi-${var.env_name}-host-profile"
  role = aws_iam_role.fdi_host.name
}

# Placeholder SecureString parameters (overwrite manually via AWS CLI/Console after key rotation — never put real secrets in tfstate)
locals {
  ssm_secret_placeholders = [
    "/fdi/${var.env_name}/db/app_rw_password",
    "/fdi/${var.env_name}/keycloak/admin_password",
    "/fdi/${var.env_name}/ai/modal_bearer_token",
    "/fdi/${var.env_name}/ai/modal_hmac_secret",
    "/fdi/${var.env_name}/dns/cloudflare_api_token"
  ]
}

resource "aws_ssm_parameter" "placeholders" {
  for_each = toset(local.ssm_secret_placeholders)
  name     = each.value
  type     = "SecureString"
  key_id   = aws_kms_key.fdi.arn
  value    = "CHANGE_ME_VIA_AWS_CONSOLE_OR_CLI"

  lifecycle {
    ignore_changes = [value]
  }
}

# Coordinated 3-stage nightly resilience & cost schedule:
# 21:40 -> SSM pg_dump to S3 | 22:00 -> EC2 auto-stop | 23:00 -> DLM encrypted EBS snapshot (keep 3).

resource "aws_iam_role" "scheduler" {
  name = "fdi-${var.env_name}-scheduler-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  name = "fdi-${var.env_name}-scheduler-policy"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["ec2:StopInstances"]
        Resource = [aws_instance.fdi_host.arn]
      },
      {
        Effect = "Allow"
        Action = ["ssm:SendCommand"]
        Resource = [
          aws_instance.fdi_host.arn,
          "arn:aws:ssm:${var.aws_region}::document/AWS-RunShellScript"
        ]
      }
    ]
  })
}

# Stage 1 (21:40): Run pg_dump to S3 while instance is still running
resource "aws_scheduler_schedule" "nightly_pg_backup" {
  name                         = "fdi-${var.env_name}-nightly-pg-backup"
  schedule_expression          = var.backup_cron
  schedule_expression_timezone = var.schedule_timezone
  flexible_time_window { mode = "OFF" }

  target {
    arn      = "arn:aws:scheduler:::aws-sdk:ssm:sendCommand"
    role_arn = aws_iam_role.scheduler.arn
    input = jsonencode({
      DocumentName = "AWS-RunShellScript"
      InstanceIds  = [aws_instance.fdi_host.id]
      Parameters   = { commands = ["/opt/fdi/scripts/backup_pg.sh"] }
    })
  }
}

# Stage 2 (22:00): Stop t4g.medium overnight to keep EC2 spend ~EUR 11.70/month
resource "aws_scheduler_schedule" "nightly_ec2_stop" {
  name                         = "fdi-${var.env_name}-nightly-ec2-stop"
  schedule_expression          = var.autostop_cron
  schedule_expression_timezone = var.schedule_timezone
  flexible_time_window { mode = "OFF" }

  target {
    arn      = "arn:aws:scheduler:::aws-sdk:ec2:stopInstances"
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ InstanceIds = [aws_instance.fdi_host.id] })
  }
}

# Stage 3 (23:00): Daily DLM EBS snapshot (works on stopped volumes; keep last 3 -> ~EUR 0.50/mo)
resource "aws_iam_role" "dlm" {
  name = "fdi-${var.env_name}-dlm-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "dlm.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "dlm" {
  role       = aws_iam_role.dlm.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSDataLifecycleManagerServiceRole"
}

resource "aws_dlm_lifecycle_policy" "daily_ebs" {
  description        = "FDI ${var.env_name} daily EBS snapshots retain 3"
  execution_role_arn = aws_iam_role.dlm.arn
  state              = "ENABLED"

  policy_details {
    resource_types = ["INSTANCE"]
    target_tags    = { Backup = "daily-dlm" }
    schedule {
      name = "Daily3Snapshots"
      create_rule {
        interval      = 24
        interval_unit = "HOURS"
        times         = ["22:00"] # UTC (~23:00 CET)
      }
      retain_rule { count = 3 }
      copy_tags = true
    }
  }
}

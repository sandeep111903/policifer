# Ubuntu 24.04 LTS ARM64 AMI lookup (Canonical official owner 099720109477)
data "aws_ami" "ubuntu_arm64" {
  most_recent = true
  owners      = ["099720109477"]
  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-arm64-server-*"]
  }
}

resource "aws_instance" "fdi_host" {
  ami                         = data.aws_ami.ubuntu_arm64.id
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.public_a.id
  vpc_security_group_ids      = [aws_security_group.fdi_host.id]
  iam_instance_profile        = aws_iam_instance_profile.fdi_host.name
  associate_public_ip_address = true # Auto-assigned IPv4 only while running (no Elastic IP)

  # CRITICAL Cost Guardrail: t4g defaults to "unlimited" which bills surprise vCPU overages.
  credit_specification {
    cpu_credits = "standard"
  }

  # IMDSv2 required with hop limit 2 so Docker containers can use the instance profile for S3 presigning
  # (outbound SSRF blocks 169.254.169.254 at application & egress proxy layers).
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.ebs_volume_gb
    encrypted             = true
    kms_key_id            = aws_kms_key.fdi.arn
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/templates/user_data.sh.tftpl", {
    env_name       = var.env_name
    aws_region     = var.aws_region
    backups_bucket = aws_s3_bucket.backups.bucket
    domain_name    = var.domain_name
  })

  tags = {
    Name   = "fdi-${var.env_name}-control-plane"
    Backup = "daily-dlm"
  }
}

# 7-day CloudWatch log group (default is never-expire — prevents silent log storage growth)
resource "aws_cloudwatch_log_group" "fdi_host" {
  name              = "/fdi/${var.env_name}/host"
  retention_in_days = 7
}

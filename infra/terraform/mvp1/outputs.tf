output "instance_id" {
  value = aws_instance.fdi_host.id
}

output "documents_bucket" {
  value = aws_s3_bucket.documents.bucket
}

output "backups_bucket" {
  value = aws_s3_bucket.backups.bucket
}

output "ecr_repository_url" {
  value = aws_ecr_repository.fdi_core.repository_url
}

output "kms_key_arn" {
  value = aws_kms_key.fdi.arn
}

output "ssm_connect_command" {
  value = "aws ssm start-session --region ${var.aws_region} --target ${aws_instance.fdi_host.id}"
}

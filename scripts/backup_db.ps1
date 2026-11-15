<#
.SYNOPSIS
    Back up the PostgreSQL + pgvector database (ragdb) and optionally upload to S3.
.DESCRIPTION
    Reads DATABASE_URL (and optionally S3_PROCESSING_BUCKET) from .env if not already set.
    Produces both a pg_dump custom archive (.dump) and plain SQL (.sql) in ./backups/.
#>
param(
    [string]$OutputDir = ".\backups",
    [switch]$UploadToS3
)

$ErrorActionPreference = "Stop"

# Load .env variables into process environment if present
if (Test-Path ".env") {
    Get-Content ".env" | ForEach-Object {
        if ($_ -match '^\s*([A-Za-z0-9_]+)\s*=\s*(.+?)\s*$') {
            $k = $matches[1]
            $v = $matches[2].Trim('"', "'")
            if (-not [Environment]::GetEnvironmentVariable($k, "Process")) {
                [Environment]::SetEnvironmentVariable($k, $v, "Process")
            }
        }
    }
}

$dbUrl = $env:DATABASE_URL
if (-not $dbUrl) {
    throw "DATABASE_URL is not set. Configure .env or export DATABASE_URL before running."
}

if (-not (Get-Command pg_dump -ErrorAction SilentlyContinue)) {
    throw "pg_dump was not found on PATH. Install PostgreSQL client tools (v16+)."
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$dumpFile = Join-Path $OutputDir "ragdb_$timestamp.dump"
$sqlFile  = Join-Path $OutputDir "ragdb_$timestamp.sql"

Write-Host "Creating custom pg_dump archive -> $dumpFile ..."
pg_dump --format=custom --no-owner --no-acl --file="$dumpFile" "$dbUrl"
if ($LASTEXITCODE -ne 0) { throw "pg_dump (custom) failed." }

Write-Host "Creating plain SQL backup -> $sqlFile ..."
pg_dump --format=plain --no-owner --no-acl --file="$sqlFile" "$dbUrl"
if ($LASTEXITCODE -ne 0) { throw "pg_dump (plain) failed." }

Write-Host "Database backup completed locally."

if ($UploadToS3) {
    $bucket = $env:S3_PROCESSING_BUCKET
    if (-not $bucket) { throw "S3_PROCESSING_BUCKET is not set for -UploadToS3." }
    if (-not (Get-Command aws -ErrorAction SilentlyContinue)) { throw "aws CLI not found on PATH." }

    $s3Prefix = "s3://$bucket/backups/postgres/$timestamp"
    Write-Host "Uploading backups to $s3Prefix/ ..."
    aws s3 cp "$dumpFile" "$s3Prefix/ragdb_$timestamp.dump"
    aws s3 cp "$sqlFile"  "$s3Prefix/ragdb_$timestamp.sql"
    Write-Host "S3 upload completed."
}

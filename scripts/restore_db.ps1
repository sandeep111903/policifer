<#
.SYNOPSIS
    Restore a PostgreSQL + pgvector database backup (.dump or .sql) into target DATABASE_URL.
.EXAMPLE
    .\scripts\restore_db.ps1 -BackupFile .\backups\ragdb_20261115_120000.dump
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$BackupFile,
    [string]$TargetDatabaseUrl = $env:DATABASE_URL,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $BackupFile)) {
    throw "Backup file not found: $BackupFile"
}

if (-not $TargetDatabaseUrl -and (Test-Path ".env")) {
    Get-Content ".env" | ForEach-Object {
        if ($_ -match '^\s*DATABASE_URL\s*=\s*(.+?)\s*$') {
            $TargetDatabaseUrl = $matches[1].Trim('"', "'")
        }
    }
}

if (-not $TargetDatabaseUrl) {
    throw "TargetDatabaseUrl / DATABASE_URL must be provided."
}

if ($BackupFile.EndsWith(".dump")) {
    if (-not (Get-Command pg_restore -ErrorAction SilentlyContinue)) {
        throw "pg_restore not found on PATH. Install PostgreSQL client tools (v16+)."
    }
    $args = @("--no-owner", "--no-acl", "--dbname=$TargetDatabaseUrl")
    if ($Clean) { $args += @("--clean", "--if-exists") }
    $args += $BackupFile
    Write-Host "Restoring custom dump $BackupFile ..."
    & pg_restore @args
    if ($LASTEXITCODE -ne 0) { throw "pg_restore failed with exit code $LASTEXITCODE." }
} elseif ($BackupFile.EndsWith(".sql")) {
    if (-not (Get-Command psql -ErrorAction SilentlyContinue)) {
        throw "psql not found on PATH. Install PostgreSQL client tools (v16+)."
    }
    Write-Host "Restoring SQL file $BackupFile ..."
    psql "$TargetDatabaseUrl" -v ON_ERROR_STOP=1 -f "$BackupFile"
    if ($LASTEXITCODE -ne 0) { throw "psql failed with exit code $LASTEXITCODE." }
} else {
    throw "Unsupported backup extension. Expected .dump or .sql"
}

Write-Host "Restore completed successfully."

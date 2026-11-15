<#
.SYNOPSIS
    Deploy all 11 Policifer & HyperCred Modal serverless applications.
.DESCRIPTION
    Ensure Modal CLI is authenticated (`modal token new`) and all required secrets
    (`postgres-secret`, `openai-secret`, `aws-s3-credentials`, `huggingface-secret`,
    `google-drive-sa`) exist before running.
#>
param(
    [switch]$FinOnly,
    [switch]$PolicyOnly
)

$ErrorActionPreference = "Stop"
$env:PYTHONIOENCODING = "utf-8"

$finApps = @(
    "src/fin/embedding/serve_jina.py",
    "src/fin/llm/serve_vllm.py",
    "src/fin/orchestrator/job_runner.py",
    "src/fin/api/app.py"
)

$policyApps = @(
    "src/policifer/chunking_and_embedding_service.py",
    "src/policifer/cleanup_s3_modal.py",
    "src/policifer/document_summarizer_service.py",
    "src/policifer/figure_enrichment_service.py",
    "src/policifer/parse_s3_to_postgres_service.py",
    "src/policifer/pipeline_service.py",
    "src/policifer/retrieval_service.py"
)

$targets = @()
if (-not $PolicyOnly) { $targets += $finApps }
if (-not $FinOnly)    { $targets += $policyApps }

foreach ($file in $targets) {
    Write-Host "==> Deploying $file ..."
    uv run modal deploy $file
    if ($LASTEXITCODE -ne 0) {
        throw "Modal deploy failed for $file"
    }
}

Write-Host "All requested Modal apps deployed successfully."

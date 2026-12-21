$ErrorActionPreference = "Stop"
Write-Host "[00-preflight] Checking repository and reference evidence paths..."
if (-not (Test-Path "C:\Evals\gpt2-controlled-derivative-review\reference-evidence\review-request.json")) {
    throw "Missing review-request.json"
}
$health = Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/health"
Write-Host "Control plane health:" ($health | ConvertTo-Json -Compress)

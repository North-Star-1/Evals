$ErrorActionPreference = "Stop"
if (-not $env:EVALS_MODEL_REGISTRY_PATH) {
    throw "Set EVALS_MODEL_REGISTRY_PATH to checkpoint-registry.review.json before starting backend."
}
$headers = @{ "Authorization" = "Bearer $env:OPERATOR_TOKEN" }
Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/forensics/targets" -Headers $headers

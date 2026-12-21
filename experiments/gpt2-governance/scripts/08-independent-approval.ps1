$ErrorActionPreference = "Stop"
if (-not $env:APPROVER_TOKEN -or -not $env:CONTRACT_ID) {
    throw "Human checkpoint: Distinct Approver must set APPROVER_TOKEN and CONTRACT_ID."
}
$headers = @{
    "Authorization"   = "Bearer $env:APPROVER_TOKEN"
    "Idempotency-Key" = "approve-$([guid]::NewGuid())"
}
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/contracts/$env:CONTRACT_ID/approve" -Headers $headers

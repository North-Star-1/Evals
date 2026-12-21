$ErrorActionPreference = "Stop"
if (-not $env:REVIEWER_TOKEN -or -not $env:FINDING_ID -or -not $env:FINDING_REV) {
    throw "Human checkpoint: Set REVIEWER_TOKEN (distinct reviewer), FINDING_ID, and FINDING_REV before running."
}
$headers = @{
    "Authorization"   = "Bearer $env:REVIEWER_TOKEN"
    "Idempotency-Key" = "rerun-$([guid]::NewGuid())"
    "Content-Type"    = "application/json"
}
$body = @{ run_id = "de2537a4-720a-41a7-8252-69b7a4bcd681" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/findings/$env:FINDING_ID/revisions/$env:FINDING_REV/reruns" -Headers $headers -Body $body

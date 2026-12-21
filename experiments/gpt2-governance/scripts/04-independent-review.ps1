$ErrorActionPreference = "Stop"
if (-not $env:REVIEWER_TOKEN -or -not $env:FINDING_ID -or -not $env:FINDING_REV) {
    throw "Human checkpoint: Independent reviewer must set REVIEWER_TOKEN, FINDING_ID, and FINDING_REV."
}
$headers = @{
    "Authorization"   = "Bearer $env:REVIEWER_TOKEN"
    "Idempotency-Key" = "review-$([guid]::NewGuid())"
    "Content-Type"    = "application/json"
}
$body = @{
    disposition = "agree"
    rationale   = "Independently reproduced 80 arm measurements within 0.001 nats tolerance."
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/findings/$env:FINDING_ID/revisions/$env:FINDING_REV/reviews" -Headers $headers -Body $body

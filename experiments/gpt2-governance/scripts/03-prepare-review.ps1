$ErrorActionPreference = "Stop"
if (-not $env:OPERATOR_TOKEN -or -not $env:FINDING_ID -or -not $env:FINDING_REV) {
    throw "Set OPERATOR_TOKEN, FINDING_ID, and FINDING_REV."
}
$headers = @{ "Authorization" = "Bearer $env:OPERATOR_TOKEN" }
Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/findings/$env:FINDING_ID/revisions/$env:FINDING_REV/evidence" -Headers $headers

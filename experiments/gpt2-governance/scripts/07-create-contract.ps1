$ErrorActionPreference = "Stop"
if (-not $env:OPERATOR_TOKEN -or -not $env:FINDING_ID -or -not $env:PROJECT_ID -or -not $env:FINDING_REV) {
    throw "Set OPERATOR_TOKEN, PROJECT_ID, FINDING_ID, and FINDING_REV."
}
Write-Host "Use POST /findings/$env:FINDING_ID/contracts followed by POST /contracts/{id}/review (see END_TO_END_EXPERIMENT_RUNBOOK.md)."

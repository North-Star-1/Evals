# EVALS — End-to-End Experiment Runbook (Windows PowerShell)

**Important:** Stages marked `[BLOCKED]` reflect missing backend interfaces in `c:\Evals\Evals\backend\` and will fail closed rather than faking success.

---

## Stage 0–1: Preflight & Read-Only Reference Verification

```powershell
Set-Location C:\Evals\gpt2-controlled-derivative-review\reference-evidence
python verify_reference.py
```

## Stage 2: Start Control Plane (External Worker Mode)

```powershell
Set-Location c:\Evals\Evals
$env:EVALS_DB_PATH = "data\evals.db"
$env:EVALS_INVESTIGATION_WORKER = "external"
uvicorn backend.api.app:get_app --factory --host 127.0.0.1 --port 8000
```

Verify health:
```powershell
Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/health"
```

## Stage 3: Authenticated Reference Rerun (Independent Reviewer Checkpoint)

Set `$REVIEWER_TOKEN` (issued by `TokenService` for a `Role.REVIEWER` actor distinct from the finding author):

```powershell
$headers = @{
  "Authorization"   = "Bearer $env:REVIEWER_TOKEN"
  "Idempotency-Key" = "rerun-$([guid]::NewGuid())"
  "Content-Type"    = "application/json"
}
$body = @{ run_id = "de2537a4-720a-41a7-8252-69b7a4bcd681" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/findings/$env:FINDING_ID/revisions/$env:FINDING_REV/reruns" -Headers $headers -Body $body
```

## Stage 4: Independent Finding Review

```powershell
$reviewHeaders = @{
  "Authorization"   = "Bearer $env:REVIEWER_TOKEN"
  "Idempotency-Key" = "review-$([guid]::NewGuid())"
  "Content-Type"    = "application/json"
}
$reviewBody = @{
  disposition = "agree"
  rationale   = "Independently reproduced 80 arm measurements within 0.001 nats tolerance."
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/findings/$env:FINDING_ID/revisions/$env:FINDING_REV/reviews" -Headers $reviewHeaders -Body $reviewBody
```

## Stage 5–8: Contract Creation & Independent Approval

```powershell
# Create contract from reviewed finding revision (Operator / Developer token)
# POST /findings/{finding_id}/contracts
# Submit for review: POST /contracts/{contract_id}/review
# Approve (distinct Approver token with CONTRACT_APPROVE): POST /contracts/{contract_id}/approve
```

## Stage 9–14: `[BLOCKED]` Source Signing, Subscriptions, Reservations & Derivative Execution

These stages are **blocked** in `c:\Evals\Evals\backend\` because `source_eligibility`, `paired_inference`, `paired_verification_worker`, subscriptions, and the reservation ledger are not implemented. See `GOVERNANCE_GAP_ANALYSIS.md`.

# EVALS — Project Context & 20-Part Implementation Plan

## 1. Project Overview
EVALS is an evidence-based release assurance platform for AI systems, backed by model forensics.
- **Product B — Deployment Assurance (Primary / P0):** Executes release candidates under controlled adversarial and operational stress, validates side effects against business invariants via an out-of-agent ledger, diagnoses reproducible failures, and issues policy-bound CI decisions (`PASS`, `BLOCK`, `INSUFFICIENT EVIDENCE`).
- **Product A — Model Forensics (Supporting / P1):** Model-level behavioral observability and permissioned internal activations, probes, and controlled interventions (black/gray/white-box capability resolution).
- **Bridge — Risk Contracts (P0):** Versioned, human-reviewed executable specifications translating findings, incidents, and developer policies into fixtures, fault schedules, verifiers, and statistical release thresholds.

---

## 2. Tech Stack
- **Backend / Control Plane:** Python 3.14 (`.venv` for local testing via `requirements.txt`), FastAPI, Pydantic (`extra="forbid"`).
- **Frontend:** TypeScript / JS (Bun-only runtime; no npm/yarn/pnpm/node/vite), Zod (`.strict()`).
- **Databases & Storage:** PostgreSQL (target prod control metadata, contract registry, MVP job queue; local dev currently uses SQLite at `data/evals.db` via `backend/core/storage.py`), S3-compatible object store (artifacts, snapshots, redacted traces), ClickHouse (deferred until trace volume requires it).
- **Telemetry & Forensics:** OpenTelemetry (pinned semantic conventions), TransformerLens / PyTorch (P1 GPU forensics workers).
- **Sandboxing & Protocol:** Ephemeral VM/microVM or hardened isolated runners, MCP-first tool mediation.

---

## 3. Architecture
### Directory Structure
- `/frontend` — Web UI (Projects, Contract Editor, Campaign View, Failure Explorer, Release Reports, Forensics Workspace)
- `/backend` — FastAPI control plane, contract compiler, worker scheduler, sandbox orchestrator, tool proxy/simulator, evidence evaluator, diagnosis service, policy/CI adapter, forensics workers
- `/shared` — Shared schemas, contract specifications, protocol constants
- `/data` — Seed fixtures, anonymized test vectors (`/data/tests/`), local SQLite/simulator state (gitignored)

### Execution Sequence
`resolve manifest + contract` -> `allocate sandbox` -> `restore fixture state` -> `run baseline/candidate` -> `inject seeded fault` -> `collect independent evidence` -> `verify invariants & ledger` -> `aggregate statistics` -> `issue gate decision` -> `diagnose/rerun on failure`

---

## 4. 20-Part Implementation Plan & Feature Status Checklist

- [x] **Part 1: Repo, DB Schema & Shared Contracts**
  Monorepo layout (`/frontend`, `/backend`, `/shared`, `/data`), PostgreSQL migrations, Pydantic + Zod `.strict()` schemas (`Project`, `CandidateManifest`, `Finding`, `RiskContract`, `Campaign`, `Trial`, `Evidence`, `ReleaseDecision`), idempotency keys, and tenant-scoping primitives.
  - *Test-first (Red):* Anonymized vectors in `/data/tests/part1-{valid,invalid}-vectors.json`, `pytest` suite in `/backend/tests/` (`test_monorepo_layout.py`, `test_schemas_pydantic.py`, `test_tenant_and_idempotency.py`, `test_db_migrations.py`), and `bun test` suite in `/shared/tests/` (`schemas.test.ts`, `tenant-idempotency.test.ts`). Local `.venv` configured with `requirements.txt` (`pydantic`, `pytest`).
- [x] **Part 2: Auth, Security & Control Plane API**
  FastAPI control plane (`backend/api/app.py`), RBAC & HMAC-SHA256 bearer/leased worker identity tokens (`backend/core/auth.py`), tenant isolation, dual-layer IP + actor rate limiting (`backend/core/rate_limit.py`), OWASP security headers, `POST /projects`, and `POST /candidates` (commit SHA, image digest, model/prompt/tool/config/dependency hashes; missing or invalid identity blocks gating with `400`).
  - *Verified (Green):* Anonymized vectors in `/data/tests/part2-{valid,invalid}-vectors.json`, full `pytest` suite in `/backend/tests/` (`135 passed` total including `test_auth_rbac.py`, `test_rate_limiting.py`, `test_control_plane_api.py`, `test_sqlite_storage.py`, and Parts 1-5). `fastapi`, `httpx`, and `uvicorn` installed in `.venv` via `requirements.txt`; SQLite persistence (`backend/core/storage.py` -> `data/evals.db` via `EVALS_DB_PATH` + `get_app` ASGI factory), `GET /health`, and Swagger-compatible `DOCS_CSP` on `/docs`/`/redoc` verified.
- [x] **Part 3: Contract Registry & Compiler (R01, D12)**
  YAML/JSON Risk Contract parser, AST-based declarative invariant expression validator (`backend/core/contracts.py`, no arbitrary code eval), lifecycle (`draft`, `review`, `active`, `retired`), immutable approved versions, `POST /contracts`, `POST /contracts/{id}/review`, and `POST /contracts/{id}/approve` (`backend/api/app.py`).
  - *Verified (Green):* Anonymized vectors in `/data/tests/part3-{valid,invalid}-vectors.json`, full `pytest` suite in `/backend/tests/` (`83 passed` across `test_contract_compiler.py`, `test_contract_api.py`, and Part 1-2 tests). `pyyaml` added to `requirements.txt` and installed in `.venv`.
- [x] **Part 4: CLI (`evals`)**
  `evals init`, `evals validate`, `evals run --candidate <manifest> --contract <ref>`, `evals replay <trial-id>`, `evals gate <campaign-id>` (exit `0` PASS, `1` BLOCK, `2` INSUFFICIENT EVIDENCE or infrastructure error), implemented in `backend/cli/` (`main.py`, `validators.py`, `client.py`) with path-traversal/UUID guards, local AST/schema pre-validation, bearer auth, and idempotency keys.
  - *Verified (Green):* Anonymized vectors in `/data/tests/part4-{valid,invalid}-vectors.json`, full `pytest` suite in `/backend/tests/` (`109 passed` across `test_cli_evals.py` [26 tests] and Parts 1-3 tests).
- [x] **Part 5: Isolated Sandbox Runner (D03)**
  Ephemeral per-trial VM/microVM or hardened container, test-only credential injection, deny-by-default egress, CPU/memory/token/time/cost caps, pre-campaign containment canary, and quarantine on breach, implemented in `backend/core/sandbox.py`.
  - *Verified (Green):* Anonymized vectors in `/data/tests/part5-{valid,invalid}-vectors.json`, full `pytest` suite in `/backend/tests/` (`134 passed` across `test_sandbox_runner.py` [25 tests] and Parts 1-4 tests).
- [x] **Part 6: MCP Interceptor & Tool Proxy (D02)**
  First MCP transport mediation (`stdio`), protocol version pinning, lifecycle state machine, request canonicalization, call correlation, explicit rejection of unsupported calls (never silent pass-through), authorization independent of `readOnlyHint`, and frozen `ToolCallLogEntry` audit trace (`backend/core/tool_proxy.py`).
  - *Verified (Green):* Anonymized vectors in `/data/tests/part6-{valid,invalid}-vectors.json`, full `pytest` suite in `/backend/tests/` (`158 passed` across `test_mcp_tool_proxy.py` [23 tests] and Parts 1-5 tests).
- [x] **Part 7: Stateful Simulator & Trusted Ledger (D04)**
  Reference refund/CRM virtual DB + service (minor units, e.g., INR), per-trial fixture reset, independent out-of-agent commit ledger (`TrustedLedger`), reported-outcome verification, tenant isolation, and `McpToolProxy` upstream handler integration (`backend/core/simulator.py`, `export_trace` on `McpToolProxy`).
  - *Verified (Green):* Anonymized vectors in `/data/tests/part7-{valid,invalid}-vectors.json`, full `pytest` suite in `/backend/tests/` (`179 passed` across `test_stateful_simulator.py` [21 tests] and Parts 1-6 tests).
- [x] **Part 8: Seeded Fault Scheduler (D05)**
  Inject timeouts, transient errors, stale/schema-valid wrong data, malformed responses, and `after_commit_before_response` lost acknowledgments; log target, timing, seed, and actual application via `SeededFaultScheduler` and frozen `FaultEventRecord` (`backend/core/fault_scheduler.py`).
  - *Verified (Green):* Anonymized vectors in `/data/tests/part8-{valid,invalid}-vectors.json`, full `pytest` suite in `/backend/tests/` (`203 passed` across `test_fault_scheduler.py` [24 tests] and Parts 1-7 tests).
- [x] **Part 9: Worker Scheduler & Campaign Orchestrator (D07)**
  Postgres-backed job queue, durable trial leases, fan-out, cancellation, timeouts, idempotent result ingestion (`POST /campaigns`, `GET /campaigns/{id}` returning `202`), concurrency and spend caps (a lost worker never yields PASS).
  - *Verified (Green):* Anonymized vectors in `/data/tests/part9-{valid,invalid}-vectors.json`, `pytest` suite in `/backend/tests/` (`21 passed` across `test_worker_scheduler.py` [14 tests] and `test_campaign_orchestrator_api.py` [7 tests]); implemented `CampaignScheduler` (`backend/core/scheduler.py`) and campaign/lease/result endpoints (`POST /campaigns` `202`, `GET /campaigns/{id}`, `POST /campaigns/{id}/cancel`, `POST /campaigns/{id}/lease`, `POST /trials/{id}/result`) in `backend/api/app.py`.
- [x] **Part 10: Deterministic Evidence & Verifier Engine (D08)**
  Out-of-agent state, ledger, permission, and schema verification; OpenTelemetry traces; S3-compatible artifact store with payload redaction and digests; `GET /trials/{id}/evidence`; reject tampered or missing evidence.
  - *Verified (Green):* Anonymized vectors in `/data/tests/part10-{valid,invalid}-vectors.json`, `pytest` suite in `/backend/tests/` (`42 passed` across Part 10 [`test_evidence_verifier.py` (18 tests), `test_evidence_api.py` (3 tests)] and Part 9 [`test_worker_scheduler.py`, `test_campaign_orchestrator_api.py`]); implemented `ArtifactStore`, `OtelTraceCollector`, `DeterministicVerifier`, and `VerificationReport` (`backend/core/evidence.py`), evidence ingestion support on `TrialResultSubmission` (`backend/core/scheduler.py`), and `GET /trials/{id}/evidence` (`backend/api/app.py`).
- [x] **Part 11: Statistical Policy & Release Gate (D09, D10)**
  Repeated trials, predeclared strata, exact one-sided 95% upper bound (`1 - 0.05^(1/n)`) and Wilson intervals, baseline non-inferiority margin, 3-way decision (`PASS`, `BLOCK`, `INSUFFICIENT EVIDENCE`), and signed `ReleaseDecision` (`GET /decisions/{id}`).
  - *Verified (Green):* Anonymized vectors in `/data/tests/part11-{valid,invalid}-vectors.json`, `pytest` suite in `/backend/tests/` (`55 passed` across Part 11 [`test_release_gate.py` (11 tests), `test_decisions_api.py` (2 tests)] and Parts 9–10 [`test_worker_scheduler.py`, `test_campaign_orchestrator_api.py`, `test_evidence_verifier.py`, `test_evidence_api.py`]); implemented `ReleaseGateEvaluator`, `StratumSummary`, `exact_zero_failure_upper_bound`, and `wilson_upper_bound` (`backend/core/release_gate.py`), plus `POST /campaigns/{id}/decision` and `GET /decisions/{id}` (`backend/api/app.py`).
- [x] **Part 12: GitHub CI Adapter (D10)**
  Required GitHub Check bound to tested SHA + manifest digest, fail-closed on stale/unknown/invalid evidence, no auto-merge, and auditable waiver/exception separation.
  - *Verified (Green):* Anonymized vectors in `/data/tests/part12-{valid,invalid}-vectors.json`, `pytest` suite in `/backend/tests/` (`63 passed` across Part 12 [`test_github_ci_adapter.py` (6 tests), `test_github_ci_api.py` (2 tests)] and Parts 9–11 [`test_worker_scheduler.py`, `test_campaign_orchestrator_api.py`, `test_evidence_verifier.py`, `test_evidence_api.py`, `test_release_gate.py`, `test_decisions_api.py`]); implemented `GitHubCiAdapter`, `GitHubCheckPayload`, `WaiverRecord`, and `CiPolicyViolationError` (`backend/core/ci_adapter.py`), plus `POST /decisions/{id}/github-check` (`backend/api/app.py`).
- [ ] **Part 13: Adversarial & Policy-Conflict Suite (D06)**
  Authorized bounded policy-conflict and untrusted-tool-content scenarios, synthetic data and canaries only, with strict approved-scope enforcement.
- [ ] **Part 14: Replay & Diagnosis Service (D11)**
  `POST /trials/{id}/replay`; recorded tool replay (explicit miss on divergence, never live fallback), stateful rerun, controlled single-factor intervention with matched controls, and trajectory diffing.
- [ ] **Part 15: Semantic Judge & Human Review Routing**
  Optional calibrated judge for non-machine-verifiable checks, calibration on human labels, disagreement and false-negative tracking, and uncertainty routing (deterministic evidence always overrides judge).
- [ ] **Part 16: Behavioral Diagnostics & Findings Registry (F02, F06, R02)**
  Controlled prompt perturbations, differential observations, append-only `Finding` revisions (`POST /findings`), finding-to-contract draft generator, and regression lineage linking (incident, finding, contract, campaign, decision).
- [ ] **Part 17: Frontend Core: Projects, Contracts & Campaign Views**
  Adapter/credential/fixture setup, YAML/JSON contract editor with validation and approval diff, and live campaign monitor (planned/completed/invalid trials, budget, stop reason).
- [ ] **Part 18: Frontend Explorer & Release Reports**
  Failure explorer (timeline, injected fault, expected vs actual state, reproduce command) and Release report (strata bounds, failure summary, exact digests, approval/waiver history).
- [ ] **Part 19: Model Forensics Engine & Capability Resolver (F01, F03, F04, P1)**
  Black/gray/white-box capability resolver, separate GPU worker pool, TransformerLens/PyTorch hooks on one pinned open-weight model, activation summaries/scoped tensors, activation patching/ablation vs controls, and Forensics Workspace UI.
- [ ] **Part 20: Pilot Acceptance Suite & Packaging**
  Automated E2E tests for all 7 pilot acceptance cases (happy path, critical duplicate effect, lost worker, replay divergence, stale CI, unauthorized egress, finding-to-contract), OSS SDK/CLI + local simulator packaging, and 30-day retention enforcement.

---

## 5. Parallel Execution Plan (2 Developers)

**Wave 1 — Shared Foundation (Do Together First)**
- **Shared:** Part 1 (Schema, migrations, Pydantic/Zod contracts). Locks API and DB interfaces so both developers work unblocked afterward.

**Wave 2 — Control Plane vs Execution Sandbox**
- **Dev A:** Part 2 (Auth, Security & Control Plane API)
- **Dev B:** Part 5 (Isolated Sandbox Runner)

**Wave 3 — Contracts vs MCP Mediation**
- **Dev A:** Part 3 (Contract Registry & Compiler)
- **Dev B:** Part 6 (MCP Interceptor & Tool Proxy)

**Wave 4 — CLI vs Stateful Simulator**
- **Dev A:** Part 4 (CLI `evals`)
- **Dev B:** Part 7 (Stateful Simulator & Trusted Ledger)

**Wave 5 — Orchestration vs Fault Injection**
- **Dev A:** Part 9 (Worker Scheduler & Campaign Orchestrator)
- **Dev B:** Part 8 (Seeded Fault Scheduler)

**Wave 6 — Policy Gate vs Evidence Verifier**
- **Dev A:** Part 11 (Statistical Policy & Release Gate)
- **Dev B:** Part 10 (Deterministic Evidence & Verifier Engine)

**Wave 7 — CI Gate vs Adversarial Suite**
- **Dev A:** Part 12 (GitHub CI Adapter)
- **Dev B:** Part 13 (Adversarial & Policy-Conflict Suite)

**Wave 8 — Semantic Judge vs Replay & Diagnosis**
- **Dev A:** Part 15 (Semantic Judge & Human Review Routing)
- **Dev B:** Part 14 (Replay & Diagnosis Service)

**Wave 9 — Frontend Core vs Behavioral Forensics**
- **Dev A:** Part 17 (Frontend Core: Projects, Contracts & Campaigns)
- **Dev B:** Part 16 (Behavioral Diagnostics & Findings Registry)

**Wave 10 — Frontend Reports vs White-Box Forensics (P1)**
- **Dev A:** Part 18 (Frontend Explorer & Release Reports)
- **Dev B:** Part 19 (Model Forensics Engine & Capability Resolver)

**Wave 11 — Integration & Pilot Readiness (Split Together)**
- **Dev A:** Part 20 (CI, gate, and retention acceptance tests + OSS CLI packaging)
- **Dev B:** Part 20 (Sandbox, ledger, replay, and forensics acceptance tests + local simulator packaging)

### Critical Handoffs to Sync Early
1. Freeze `CandidateManifest`, `RiskContract`, and `Evidence` JSON/DB schemas in **Wave 1** before splitting.
2. Freeze `ToolProxy` call/fault log format between **Part 6**, **Part 8**, and **Part 10** before **Wave 5**.
3. Freeze `ReleaseDecision` artifact schema between **Part 11** and **Part 12** before **Wave 7**.

---

## 6. Data Models (Summary)
- `Project / Environment`: tenant, owner, adapter, isolation policy, credential references, fixture versions
- `CandidateManifest`: commit SHA, image digest, model revision, prompt hash, tool/schema digest, config and dependency hash
- `Finding`: access mode, target version, hypothesis, severity, evidence references, validation status (append-only revisions)
- `RiskContract`: version, finding/incident refs, scenario, fixture, fault schedule, verifiers, sampling, release policy, approval
- `Campaign / Trial`: manifest and contract digests, baseline, seed, stratum, job lifecycle, fault event, result
- `Evidence / Intervention`: trace, initial/final state hashes, ledger, verification, artifact digest, intervention diff, matched controls
- `ReleaseDecision`: manifest + policy hashes, coverage, counts/bounds, status (`PASS` | `BLOCK` | `INSUFFICIENT EVIDENCE`), signer, expiry, exception references

---

## 7. API Contracts (v1)
All resources are tenant-scoped; mutations require idempotency keys (`Idempotency-Key`); workers authenticate with leased identities; standard error envelope `{ "error": "code", "message": "...", "details": {...} }`; dual-layer rate limiting (`X-RateLimit-*`, `Retry-After` on `429`).
- `GET /health`
- `POST /projects`
- `POST /candidates` (`gating_eligible` requires full identity digests; missing/invalid fields return `400`)
- `POST /findings`
- `POST /contracts`
- `POST /contracts/{id}/review`
- `POST /contracts/{id}/approve`
- `POST /campaigns` (returns `202` + campaign ID)
- `GET /campaigns/{id}`
- `GET /trials/{id}/evidence`
- `POST /trials/{id}/replay`
- `GET /decisions/{id}`

---

## 8. Technical Debt & Open Decisions
- Confirm first vertical (reference refund/CRM workflow), MCP transport version, sandbox vendor/runtime, and retention policy (30-day raw trace default proposed).
- Local dev uses SQLite (`data/evals.db`) and in-process `DefaultSandboxBackend` policy engine until PostgreSQL and Docker/microVM runtimes are provisioned.
- Defer Temporal, Kubernetes, and ClickHouse until Postgres queue and trace volume show measured need.

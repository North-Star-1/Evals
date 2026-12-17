# EVALS — Project Context & 20-Part Implementation Plan

For the approved v0.4.1 Scientific Credibility roadmap, use the [v0.4.1 PRD](EVALS_PRD_v0.4.1.md),
[scientific validation](docs/v0.4.1/scientific-validation.md),
[v0.4.1 acceptance tests](docs/v0.4.1/acceptance-tests.md), [v0.4.1 release evidence](docs/v0.4.1/release-evidence.md), [v0.4.1 checklist](tasks/v0.4.1-todo.md), and Section 11 below.
For the approved v0.4 roadmap, use the [v0.4 PRD](EVALS_PRD_v0.4.md),
[20-part execution guide](docs/v0.4/context.md) and [acceptance cases](docs/v0.4/acceptance-tests.md).
The historical implementation notes below describe earlier milestones.
The [audit](docs/v0.4/implementation-audit.md) distinguishes tested behavior from pending validation.

## 1. Project Overview
EVALS is an evidence-based release assurance platform for AI systems, backed by model forensics.
- **Product B — Deployment Assurance (Primary / P0):** Executes release candidates under controlled adversarial and operational stress, validates side effects against business invariants via an out-of-agent ledger, diagnoses reproducible failures, and issues policy-bound CI decisions (`PASS`, `BLOCK`, `INSUFFICIENT EVIDENCE`).
- **Product A — Model Forensics (Supporting / P1):** Model-level behavioral observability and permissioned internal activations, probes, and controlled interventions (black/gray/white-box capability resolution).
- **Bridge — Risk Contracts (P0):** Versioned, human-reviewed executable specifications translating findings, incidents, and developer policies into fixtures, fault schedules, verifiers, and statistical release thresholds.

---

## 2. Tech Stack
- **Backend / Control Plane:** Python `3.11.9` (`.venv311` via `uv`, with `torch==2.14.1+cu130`, `torchvision==0.29.1+cu130`, `transformers==5.27.1`, and `.[test]`; legacy `.venv` Python 3.14 also present), FastAPI, Pydantic (`extra="forbid"`).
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
  - The scripted simulator runner checks fixture, canary, tenant, tool, turn, and simulated refund budget scope. It expects a trusted caller to supply reviewed scope and synthetic fixtures. Candidate-runtime integration and approval provenance are pending.
- [ ] **Part 14: Replay & Diagnosis Service (D11)**
  `POST /trials/{id}/replay`; recorded tool replay (explicit miss on divergence, never live fallback), stateful rerun, controlled single-factor intervention with matched controls, and trajectory diffing.
  - Recorded replay is available through `POST /trials/{id}/replay` for tenant- and trial-bound, digest-verified evidence containing ordered `recorded_tool_exchanges`. Missing, redacted, or divergent recordings return an explicit replay miss. The evidence verifier accepts exchanges supplied by a trusted collector.
  - Core diagnosis restores simulator and fault state before a trusted candidate callback and identifies the first trajectory divergence for a single declared change against matched controls. Automatic tool-response capture and isolated candidate-runtime wiring remain pending. The API returns `rerun_unavailable` for stateful reruns.
  - Verified: 12 Part 14 cases and 81 focused backend tests passed.
- [x] **Part 15: Semantic Judge & Human Review Routing (core)**
  Optional calibrated judge for non-machine-verifiable checks, calibration on human labels, disagreement and false-negative tracking, and uncertainty routing (deterministic evidence always overrides judge).
  - Implemented `calibrate_judge` and `route_semantic_check` in `backend/core/semantic_judge.py`. Calibration tracks paired-label disagreement and false negatives by domain and judge revision. Routing uses explicit policy thresholds, returns a reason for human review, and preserves deterministic precedence for machine-verifiable checks. Missing failure examples leave the false-negative rate unknown and require review.
  - Verified: 32 Part 15 tests and 113 focused backend tests passed. Callers supply trusted labels and consume unresolved `needs_review` results. Provider execution, persistent review queues, and campaign integration remain future integration work.
- [ ] **Part 16: Behavioral Diagnostics & Findings Registry (F02, F06, R02)**
  Controlled prompt perturbations, differential observations, append-only `Finding` revisions (`POST /findings`), finding-to-contract draft generator, and regression lineage linking (incident, finding, contract, campaign, decision).
  - Implemented `backend/core/findings.py`: repeated matched-seed observations with versioned prompts and outputs, a SQLite append-only findings registry with tenant isolation and sequential revision checks, and version-pinned `RegressionLineage` records.
  - Added `POST /findings`, `GET /findings/{id}`, and `POST /findings/{id}/contracts`. Reviewed statuses require the authenticated reviewer. Contract generation requires a validated finding and produces a linked draft through the existing compiler.
  - Verified: 18 Part 16 cases and 131 focused backend tests passed, including restart persistence, API retries, cross-tenant denial, and reviewed finding-to-contract generation. Candidate execution still uses a trusted callback; approval provenance, durable lineage integration, and confidence/limitations metadata remain pending.
- [x] **Part 17: Frontend Core: Projects, Contracts & Campaign Views**
  Adapter/credential/fixture setup, YAML/JSON contract editor with validation and approval diff, and live campaign monitor (planned/completed/invalid trials, budget, stop reason).
  - Implemented the browser UI at `/app/` on the FastAPI server with project setup, persisted tool inventory, JSON/YAML editing and file import, local validation plus complete server validation on save, contract history and approval diffs, reviewer controls, candidate registration, campaign creation, and polling every 30 seconds with stale/error feedback.
  - Added tenant-scoped project/contract listing, session identity, and campaign-monitor APIs including spend cap and stop reason. Older project records default to an empty tool inventory. Static assets retain security headers and are excluded from the API rate limiter.
  - Run `npm install` at the repository root to install the YAML parser, then start the existing configured FastAPI server and open `/app/`. Tokens remain in browser memory. Run frontend tests with `npm test --workspace frontend`.
  - Verified: 20 frontend tests and 145 focused backend tests passed. Browser checks covered project creation, draft/review/approval, candidate registration, campaign monitoring, clean console, and desktop/narrow layouts. Broader schema tests remain blocked by missing Part 1 test-vector files. Credential references and fixture versions are configured metadata; live credential/fixture provisioning still depends on runtime integration.
- [x] **Part 18: Frontend Explorer & Release Reports**
  Failure explorer (timeline, injected fault, expected vs actual state, reproduce command) and Release report (strata bounds, failure summary, exact digests, approval/waiver history).
  - Implemented failure explorer and release report screens at `/app/`, with projections in `frontend/src/reports.js`. Explorer provides campaign trial navigation, ordered tool/fault details, verifier findings, exact artifact/state identities, expected invariant conditions versus actual snapshots when recorded, redacted trace download, and UUID-validated recorded replay commands.
  - Added tenant-scoped `GET /campaigns/{id}/trials`, `GET /trials/{id}/explorer`, and `GET /decisions/{id}/report`. Explorer verifies source artifact digests and trial/tenant identity before redaction. Release reports verify decision signatures and retain decision-time strata/approval snapshots with descriptive one-sided 95% noncritical bounds, signed aggregate counts, exact digests, limitations, and expiry feedback.
  - Verified: 23 Part 18 frontend tests, 43 total frontend tests, and 151 focused backend tests passed, including tamper rejection and snapshot stability. Browser checks covered release report rendering, trial navigation, missing-evidence feedback, and a clean console.
  - Reports share the existing in-memory decision lifecycle and are lost on process restart. Waiver history remains unknown until backed by stored records. Older evidence without state snapshots or expected conditions shows unavailable data. Redacted downloads are projections of the digest-verified source artifact.
- [ ] **Part 19: Model Forensics Engine & Capability Resolver (F01, F03, F04, P1)**
  Black/gray/white-box capability resolver, separate GPU worker pool, TransformerLens/PyTorch hooks on one pinned open-weight model, activation summaries/scoped tensors, activation patching/ablation vs controls, and Forensics Workspace UI.
  - Implemented capability resolution, bounded activation summaries/scoped tensors, hook cleanup, and matched patch/ablation reports in `backend/core/forensics.py`. Added an optional PyTorch GPT-2 adapter in `backend/core/forensics_adapter.py` for `openai-community/gpt2`, loading a pinned locally cached checkpoint and scoring target-token probability. Dependencies are separate in `requirements-forensics.txt`.
  - Added an operator-configured forensics target registry and bounded, single-worker execution pool with tenant-scoped asynchronous jobs and automatic expiry of retained results. The workspace at `/app/#forensics` resolves explicit access modes, submits captures/interventions, and displays summaries, counterexamples, limitations, and result expiry. API clients cannot grant themselves model rights or target approval.
  - Configure `EVALS_FORENSICS_TENANT_ID` and `EVALS_FORENSICS_MODEL_REVISION` (exact cached model commit). `EVALS_FORENSICS_DEVICE` defaults to `cpu`; operator rights default to `observe,instrument` via `EVALS_FORENSICS_RIGHTS`. Intervention and raw export additionally require `intervene` and `export_tensors`. No target is exposed by default.
  - Verified: 28 core tests, 2 service/API tests, 5 forensics frontend tests, 48 total frontend tests, and 181 focused backend tests passed. Browser verification covered workspace rendering, disabled controls for unconfigured targets, and a clean console.
  - Part 19 remains open for real checkpoint/hardware integration verification. PyTorch/Transformers and cached weights are absent here, so actual GPT-2 execution is unverified. The dedicated pool is an in-process thread pool; deployment-level process/GPU isolation remains pending. Job state/results are in memory and expire on a one-second sweep.
  - Adapter references: [PyTorch forward hooks](https://docs.pytorch.org/docs/stable/generated/torch.nn.Module) and [Transformers pinned local model loading](https://huggingface.co/docs/transformers/main_classes/model).
- [x] **Part 20: Pilot Acceptance Suite & Packaging (local)**
  Automated E2E tests for all 7 pilot acceptance cases (happy path, critical duplicate effect, lost worker, replay divergence, stale CI, unauthorized egress, finding-to-contract), OSS SDK/CLI + local simulator packaging, and 30-day retention enforcement.
  - Added `backend/tests/test_pilot_acceptance.py` with eight in-process integration cases spanning all seven pilot scenarios. Safe retry runs 60 real simulator/fault/verifier trials before checking PASS and CI success. Duplicate effects and finding-derived regressions are independently verified and blocked.
  - Added `backend/tests/test_retention_and_packaging.py` with eight cases for the exact 30-day expiry boundary, expiry sweeping, tenant isolation, checkout CLI help, installed console entry point/package contents, and isolated imports outside the checkout.
  - Implemented exact artifact expiry on reads and `ArtifactStore.purge_expired` for payload/metadata removal. The API sweeps artifacts at startup and every 60 seconds. Returned metadata cannot extend internal retention. Default retention is 30 days.
  - Release evaluation now verifies retained trial evidence and denies PASS when artifacts are missing, expired, tampered, or inconsistent with a reported passing trial. Existing PASS/CI fixtures now provide independently verified simulator artifacts.
  - Added `pyproject.toml` and `README.md` for the `evals-assurance` distribution, the `evals` command, simulator/core imports, and optional server/test/forensics dependencies. Built `dist/evals_assurance-0.1.0-py3-none-any.whl`; verified its CLI and simulator in a fresh temporary environment outside the checkout.
  - Verified: all 18 Part 20 cases, 200 focused backend tests, and 48 frontend tests passed. Older full-suite tests still depend on missing Part 1–8 vector files.
  - Pilot scenarios exercise in-process components and sandbox policy checks. OS/container containment and real-model/GPU deployment validation remain integration work. Artifacts remain in memory, and cloud object-store lifecycle enforcement requires the corresponding storage integration.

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
- `POST /datasets`, `GET /datasets`, `GET /datasets/{dataset_id}/versions/{version}`, `POST /datasets/{dataset_id}/versions/{version}/sample`
- `POST /forensics/templates`, `GET /forensics/templates`, `GET /forensics/templates/{template_id}/versions/{version}`, `POST /forensics/templates/{template_id}/versions/{version}/instantiate`
- `POST /forensics/causal-sweep`, `POST /forensics/drift`, `POST /forensics/logit-lens`, `GET /investigations/{id}/bundle`
- `POST /forensics/sae/analyze`, `POST /forensics/sae/steer`, `POST /forensics/sae/features/search`

---

## 8. Technical Debt & Open Decisions
- Latest complete verification: 663 backend tests passed (10 skipped), 59 frontend tests passed, and 24 shared TypeScript tests passed (83 total `bun test`). One existing Starlette/httpx deprecation warning remains.
- Full-suite repair (2026-12-06): `/data/` was entirely ignored and Parts 1–8 vectors were absent from both the checkout and available Git history. Reconstructed synthetic positive/negative JSON vectors from existing test contracts without skipping or weakening assertions. Exempted only `data/tests/*.json` from data ignores, exposing existing Parts 9–13 vectors for version control. Added a regression check for fixture availability and ignore rules. Shared Zod upgraded to `^4.6.7` after npm audit reported GHSA-mrhx-c7xc-m3w5; locked dependency audit is clean. Full backend, frontend, and shared suites verified; see README for commands. These tests do not validate real container containment, candidate worker deployment, cloud persistence, or actual model/GPU execution.
- Confirm first vertical (reference refund/CRM workflow), MCP transport version, sandbox vendor/runtime, and retention policy (30-day raw trace default proposed).
- Local dev uses SQLite (`data/evals.db`) and in-process `DefaultSandboxBackend` policy engine until PostgreSQL and Docker/microVM runtimes are provisioned.
- Defer Temporal, Kubernetes, and ClickHouse until Postgres queue and trace volume show measured need.
- **Forensics & v0.3 Pilot Debt (2026-12-13):**
  - Resolved in Phase 0–2: standalone forensics jobs now persist in SQLite (`forensics_jobs` in `backend/core/storage.py`); `TransformerForensicsAdapter` (`backend/core/forensics_adapter.py`) + `ModelRegistry` (`backend/core/model_registry.py`) decouple GPT-2 internals and support multi-token targets + causal sweeps; `GrayBoxAdapter` (`backend/core/gray_box.py`) collects OTel GenAI signals (`usage`, `logprobs`, `tool_calls`, `latency_ms`/`ttft_ms`, `routing`); `benchmarks.py` + `app.py` support pluggable scorers across all 16 protocols.
  - Remaining: external human pilot execution (`docs/v0.3/part16-reproduction.md`, `docs/v0.3/part20-pilot.md`), live dataset/template management UI, and Phase 3 (`v0.6` SAE/circuit discovery).

---

## 9. v0.3 Investigation Architecture & Pilot Log (Merged from `docs/v0.3/context.md`)

> Consolidated into root `context.md` on 2026-12-13 as the single source of truth. Reference [EVALS_PRD_v0.3.md](EVALS_PRD_v0.3.md), [docs/v0.3/part16-reproduction.md](docs/v0.3/part16-reproduction.md), and [docs/v0.3/part20-pilot.md](docs/v0.3/part20-pilot.md).

### Implementation Log
- **Milestone 1 · Investigation entry point:** Investigations opens first ([frontend/index.html](frontend/index.html), [frontend/src/investigations.js](frontend/src/investigations.js)). Tenant-scoped investigations, immutable comparison plans, and runs persist in SQLite (`backend/api/app.py`, `backend/core/investigations.py`). Interrupted runs show planned arms and missing-revision explanations.
- **Milestone 2 · Durable observability:** Queued runs, idempotency records, leases, and submission spans commit together (`backend/core/storage.py`, `backend/core/investigation_worker.py`). Run traces connect submission, worker execution, inference arms, and artifact publication (`backend/core/investigation_telemetry.py`, `deploy/otel-collector.yaml`). Supports SQLite or PostgreSQL (`EVALS_DB_PATH`) and local or S3-compatible artifact storage (`EVALS_INVESTIGATION_ARTIFACT_STORE=s3`) with SHA-256 verification and 30-day default retention (`RAW_TRACE_RETENTION_DAYS`).
- **Milestone 3 · Controlled internal experiments:** White-box patching and ablation on frozen plans (`backend/core/intervention_experiments.py`, `backend/core/forensics_adapter.py`, `frontend/src/interventions.js`) with baseline, sham, and intervention arms, hook cleanup verification (`hook_cleanup.forward_hooks_restored`), and `tensor:export` permission gating. Local reference deployment verified `openai-community/gpt2` (`607a30d783dfa663caf39e06633721c8d4cfcd7e`) on CPU float32 with `EVALS_INVESTIGATION_WORKER=external`. Independent human reproduction (`docs/v0.3/part16-reproduction.md`) remains open for M3 exit.
- **Milestone 4 · Finding review and regression reuse:** Findings workspace (`frontend/src/findings.js`, `backend/core/finding_evidence.py`) supports immutable revisions, citation digest verification, and draft Risk Contract generation (`backend/core/contracts.py`, `backend/core/reporting.py`). Live external pilot validation (`docs/v0.3/part20-pilot.md`) remains open for M4 exit.
- **Parts 17–20 · Benchmarks & pilot baseline:** 16 synthetic reference protocols defined in [backend/core/reference-v1.yaml](backend/core/reference-v1.yaml) and scored via [backend/core/reference_metrics.py](backend/core/reference_metrics.py) / [backend/core/reference_suite.py](backend/core/reference_suite.py). Gray-box Chat Completions collector (`backend/core/gray_box.py`) checks `response_metadata.finish_reason` via `POST /forensics/targets/gray-box/signal-checks`.

### v0.3 Pilot Topology & Milestones
- **M1 · Entry point:** Workspace-to-history model-only comparison (implemented; needs trained-model & user validation).
- **M2 · Durable observability:** Persistent metadata, traces, and artifacts across restart (implemented; deployment verification pending).
- **M3 · Validated internal experiment:** Independent reproduction on pinned trained checkpoint (implementation exists; external engineer sign-off pending).
- **M4 · Finding and regression:** Evidence-linked finding review and approved regression test (automated path exists; live pilot evidence pending).
- **M5 · Broader diagnostics:** Gray-box adapters, 16 live benchmark collectors, and research increments (early implementation).

---

## 10. Model Forensics & Assurance Roadmap (v0.3 → v0.6)

### Strategic Positioning
- **Category:** AI Model Forensics and Reliability Engineering (*"Find why your AI failed. Verify the cause. Prevent it from happening again."*)
- **Initial Commercial Wedge:** Model regression root-cause investigation (diagnosing behavioral regressions across fine-tuned, quantized, or updated checkpoints and converting findings into regression gates).
- **Evidence-Backed Causal Diagnosis Ladder:**
  - `L0 — Observed` · `L1 — Reproduced` · `L2 — Localized` · `L3 — Intervention-tested` · `L4 — Independently verified` · `L5 — Regression protected`.

### Phase 0: Complete v0.3 Pilot Validation (Immediate Blockers)
- [x] Persist standalone forensics jobs (`backend/core/forensics_service.py`) in SQLite via `backend/core/storage.py` (`forensics_jobs` table) with TTL expiry (`test_forensics_persistence.py`).
- [ ] Validate trained-checkpoint execution and Playwright browser tests (resolve the 5 skipped backend tests).
- [ ] Execute [docs/v0.3/part16-reproduction.md](docs/v0.3/part16-reproduction.md) and [docs/v0.3/part20-pilot.md](docs/v0.3/part20-pilot.md) with an external ML engineer; record pilot baseline metrics.

### Phase 1: v0.4 — Multi-Model Forensic Engine (P0)
- [x] **Multi-model adapter & registry:** Shared `ModelAdapter` interface + dynamic `ModelRegistry` (`backend/core/model_registry.py`) supporting `GPT-2`, `Qwen`, `Llama`, `Gemma`, `Mistral`, and hosted APIs (lightweight native PyTorch module-path adapters, optional `TransformerLens`, CPU/GPU config, precision/VRAM & tokenizer checks).
- [x] **Interactive Model Explorer UI:** Projection layer in `frontend/src/explorer.js` + DOM wiring in `frontend/src/explorer_dom.js`, `frontend/index.html`, and `frontend/src/app.js` (architecture view, token inspector, layer/neuron inspector, attention explorer, causal heatmaps, prediction evolution, separating L2 observational views from L3 interventions; `frontend/tests/explorer.test.mjs`).
- [x] **Automated causal localization:** Layer-by-layer, token-by-token, `residual`/`attn`/`mlp` patching/ablation sweeps with matched sham controls and ranked effects (`TransformerForensicsAdapter.run_causal_sweep`).
- [x] **Multi-token & statistical scoring:** Removed single-token restriction in `backend/core/forensics_adapter.py`; added multi-token sequence probability, logit/log-prob diff, KL/JS divergence, normalized restoration score, rank/entropy changes, 95% CIs, and Cohen's d (`backend/core/forensics_scoring.py`).
- [x] **Dataset management & experiment templates:** Versioned datasets, splits, deterministic/stratified sampling, and reusable forensic templates (`backend/core/datasets.py`, `datasets` & `forensic_templates` SQLite tables in `backend/core/storage.py`, `/datasets` & `/forensics/templates` routes in `backend/api/app.py`, `backend/tests/test_datasets_and_templates.py`).

### Phase 2: v0.5 — Advanced Diagnostics & Live Benchmarks (P1)
- [x] **Logit lens & tuned lens (`MI3`):** Layer-wise top-k predictions, probability trajectories, entropy, stabilization layer (`backend/core/drift.py`).
- [x] **Model version comparison & drift (`AD3`):** Base vs fine-tuned / checkpoint A vs B comparison with output flip rate, probability drift, linear CKA similarity, and tokenizer alignment warnings (`backend/core/drift.py`).
- [x] **Advanced gray-box observability (`OB4`):** Expanded `backend/core/gray_box.py` to OTel GenAI-aligned signals (`logprobs`, `usage`/`cached_tokens`, `tool_calls`, `latency_ms`/`ttft_ms`/`inter_token_latency_ms`, `routing`).
- [x] **Live benchmark collectors (16 benchmarks):** Added pluggable `SCORER_REGISTRY` & `METHOD_ALLOWED_SCORERS` for `MI1–MI4`, `BE1–BE3`, `OB1–OB4`, `AD1–AD3`, `DX1–DX2` in `backend/core/benchmarks.py` and lifted the `BE2`-only promotion limit in `backend/api/app.py`.
- [x] **Reproducibility bundle export:** Export `investigation-XXXX/` packages (`manifest.json`, `model_identity.json`, `experiment_plan.yaml`, `traces/`, `interventions/`, `evidence_digests.json`, `reproduction.py`, `regression_tests/`) via `backend/core/bundles.py`.

### Phase 3: v0.6 — Mechanistic Interpretability & Competitive Moat (P2)
- [x] **SAE feature explorer (`MI2`):** Feature encoding/decoding, `L0` sparsity, reconstruction error (`MSE`/`RMSE`/cosine/`FVU`), co-activation Jaccard pairs, feature steering (`scale`/`clamp`/`add`), auto vs validated description search, and optional SAELens loader (`backend/core/sae.py`, `/forensics/sae/{analyze,steer,features/search}` in `backend/api/app.py`, `backend/tests/test_sae_explorer.py`).
- [ ] **Circuit discovery & attribution graphs (`MI1`, `MI4`):** Interactive dependency graphs, pruning, circuit isolation/ablation, faithfulness and completeness testing.
- [ ] **Moat capabilities:** Learned linear probes, automated hypothesis generation/testing, distributed worker execution, Python SDK, custom diagnostic extensions, and permissioned forensic knowledge base.

---

## 11. Session Handoff & Resume State (2026-12-16)

> **For next chat:** Read this section first and resume directly from the **Next Up** queue below.

### Local Environment & Test Commands
- **Branch:** `codex/v0.4.1-scientific-credibility` (branched from `main` `af7c8cc`).
- **Python env:** `.venv311` (Python `3.11.9`, CUDA PyTorch `2.14.1+cu130`, `transformers==5.27.1`).
- **Cached checkpoint:** `openai-community/gpt2` pinned at `607a30d783dfa663caf39e06633721c8d4cfcd7e` is cached locally in HuggingFace hub cache; `Qwen/Qwen2.5-0.5B` (`060db6499f32faf8b98477b0a26969ef7d8b9987`) is pending local cache staging.
- **Backend tests:** `.venv311\Scripts\python.exe -m pytest -q -rs backend/tests/` (latest full suite: **683 passed, 17 skipped**, including `test_v041_causal_credibility.py`).
- **Trained GPT-2 reference:** `EVALS_TEST_TRAINED_GPT2=1 EVALS_TEST_V04_REFERENCE=1 .venv311\Scripts\python.exe -m pytest -q backend/tests/test_v04_reference.py -k gpt2` (**1 passed, 1 deselected**).
- **Frontend & shared tests:** `bun test frontend/tests/ shared/tests/` (latest: **85 passed, 0 failed**).
- **Synthetic reference:** `.venv311\Scripts\python.exe -m backend.core.reference_suite` (**16/16 passed**).

### Completed in v0.4.1 (2026-12-16)
- **Persistent review environment:** `scripts/setup_review_env.py` configures `data/review-env/evals_review.db`, pinned GPT-2 registry, separate `author` and `reviewer` identities, `review-capitals` validation dataset, and seeded `gpt2-reference` investigation (`docs/v0.4.1/review-environment.md`).
- **Causal validity & controls (21–25):** Added `classify_intervention_site` (`backend/core/forensics_adapter.py`) to detect final-layer residual output-state restoration and block `L3` mechanism support (`backend/core/finding_evidence.py`); added `control_causally_reachable` / `non_causal_control`, `output_state_overwrite_suspect`, `bidirectional` reverse patching, and `sensitivity_scales` dose-response (`backend/core/diagnostic_experiments.py`).
- **Statistical rigor & frozen hypotheses (26–30):** Recorded `discovery_search_size` and `selection_history` on `DiscoverySource`, added `FrozenHypothesis` (`predicted_direction`, `primary_site`, `minimum_absolute_effect`, `stopping_rule`, `planned_groups`, `alpha`), added `adjust_multiple_comparisons` (Bonferroni + BH FDR), `group_std`/`group_sem`/`group_iqr`, and co-reported `mean_absolute_effect` alongside `mean_restoration` (`backend/core/forensics_scoring.py`).
- **Epistemology, Explorer & security (31–34):** Added separated `epistemic_status` axes in `assess_evidence`, `epistemicAxesView` + misleading-label guard in `frontend/src/explorer.js`, HMAC-SHA256 bundle manifest signing/verification in `backend/core/bundles.py`, and `Cache-Control: no-store` + `artifact_export_audit` in `backend/api/app.py`.
- **Empirical compute/memory (35):** Added `measure_process_rss_bytes` and `calibrate_empirical_budget` in `backend/core/forensics_budget.py`.

### v0.4.1 Execution Plan & Increments (Merged from `docs/v0.4.1/context.md`)

| Increment | Items Covered | Dependencies | Target Modules | Status |
|---|---|---|---|---|
| **I1 · Persistent Review & Pilot Prep** | Phase 2 (6–11), Phase 3–4 prep (12–20) | Phase 1 | `scripts/setup_review_env.py`, `docs/v0.4.1/review-environment.md` | Done |
| **I2 · Trivial Output Restoration & Causality** | 21, 22, 23, 24, 25 | I1 | `backend/core/diagnostic_experiments.py`, `backend/core/forensics_adapter.py`, `backend/core/finding_evidence.py` | Done |
| **I3 · Statistical Rigor & Frozen Hypotheses** | 26, 27, 28, 29, 30 | I2 | `backend/core/forensics_scoring.py`, `backend/core/diagnostic_experiments.py` | Done |
| **I4 · Epistemology, Explorer & Security** | 31, 32, 33, 34 | I2, I3 | `backend/core/finding_evidence.py`, `backend/core/bundles.py`, `backend/core/storage.py`, `frontend/src/explorer.js`, `backend/api/app.py` | Done |
| **I5 · Empirical Compute & Final Verification** | 35, trained verification, handoff | I4 | `backend/core/forensics_budget.py`, `backend/core/investigation_worker.py`, `docs/v0.4.1/release-evidence.md` | Done |

**Backward compatibility:** v0.4 `sweep-v1` and `diagnostic-v2` plan schemas and digests remain unchanged (`None`/default v0.4.1 fields omitted on serialization); unsigned `evals-bundle-v2` archives remain readable when `signing_secret` is omitted.

### Next Up (Ordered Resume Queue)
1. **Human & checkpoint verification:** Stage `Qwen/Qwen2.5-0.5B` (`060db6499f32faf8b98477b0a26969ef7d8b9987`), execute genuine human Gate 4 review against `data/review-env/evals_review.db`, and run the external ML engineer pilot (`docs/v0.3/pilot-kit.md`).
2. **v0.5 scope (separate owner):** Checkpoint comparison, continuous regression contracts, and CI/CD integration.

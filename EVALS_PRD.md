# EVALS — Product Requirements Document
**Version 0.2 | Draft for founder and engineering review | December 2026**

## 01 / Product definition
**Positioning:** Evidence-based release assurance for AI systems, backed by model forensics. Understand how it fails. Prove the candidate meets its release policy under specified stress conditions.

**Problem:** Tool-using agents can produce fluent answers while performing incorrect, unauthorized or duplicate actions. Conventional happy-path tests and single-run output scores do not establish robustness under operational failures, adversarial inputs or changing dependencies. Engineers need repeatable evidence before deployment, not only after-the-fact traces.

**Product A — Model Forensics (supporting):** Model-level behavioral observability and, when access permits, internal activations, features, probes and controlled interventions. Produces scoped, evidence-backed findings; does not claim to read hidden reasoning or fully explain models.

**Product B — Deployment Assurance (primary):** Executes release candidates under controlled adversarial and operational stress, validates effects against business invariants, diagnoses reproducible failures and issues policy-bound CI decisions. Works independently of Part A and supports closed APIs.

**Bridge — Risk Contracts:** Versioned, reviewed executable specifications that translate model findings, incidents and developer policies into fixtures, faults, verifiers and release thresholds. The bridge is a product hypothesis, not a proven unique feature or a demonstrated moat.

### Goals and non-goals
- P0: Catch consequential agent failures missed by a team's ordinary test suite; make failures actionable and regressions durable.
- P0: Bind release decisions to exact candidate artifacts, approved contracts and evidence; fail closed when evidence is missing.
- P1: Demonstrate one supported open-weight forensics adapter that can generate a deployment-relevant contract.
- Non-goals: general-purpose observability replacement, training/fine-tuning service, universal digital twins, guaranteed safety certification, real-time production interception, automatic deployment or autonomous remediation in v1.

### Users and job to be done
| Persona | Job |
|---|---|
| AI/agent engineer | Connect a candidate, reproduce failure, verify a fix without rewriting their agent. |
| Platform / DevOps engineer | Make a reliable required release check and preserve a trustworthy audit trail. |
| QA / security engineer | Author, approve and execute stress contracts against authorized isolated targets. |
| ML researcher (later) | Inspect accessible internals and convert validated findings into executable regression contracts. |

## 02 / End-to-end product experience
**Primary workflow**
1. Developer creates a project, registers candidate agent adapter and target environment. Configure test-only credentials, explicit allowed tools and initial fixture.
2. Import an existing eval/incident or author a Risk Contract. EVALS proposes scenarios; an authorized human reviews fault conditions, state checks, risk classification and thresholds before making it gating.
3. GitHub PR or CLI supplies immutable candidate manifest. Planner resolves approved contract versions, baseline, sampling plan, worker isolation and cost limits.
4. Execute baseline and candidate trials in separate reset environments. Apply recorded fault schedules; collect trusted state and effect evidence independently of agent responses.
5. Verify hard invariants first. Route genuinely semantic questions to a calibrated judge or human. Aggregate valid trials using the predeclared statistical policy.
6. Report PASS, BLOCK or INSUFFICIENT EVIDENCE. Inspect failing trace, expected/actual state, fault timeline and artifact provenance; replay tool responses or run a live controlled intervention.
7. Developer fixes code/prompt/tool configuration and creates a new candidate. Re-run required tests; record verification evidence; publish scoped CI result. Promote new failures into reviewed contracts.

**Secondary workflow:** Model engineer registers checkpoint or API model, selects permitted diagnostic access, compares controlled probes, reviews findings and exports a draft Risk Contract into the same registry. No internal-access requirement for deployment campaigns.

### UX surfaces
| Surface | Required behavior |
|---|---|
| Projects & setup | Validate adapter, credentials, tool inventory and fixture; show unsupported surfaces. |
| Contract editor | YAML/JSON import, validation, version history, review, coverage and severity. |
| Campaign view | Candidate/baseline, planned and completed trials, budget, invalid runs and stop reason. |
| Failure explorer | Timeline, injected event, expected vs actual state, artifacts, reproduce command. |
| Release report | Policy decision, bounds by risk stratum, failures, limitations, exact digests and approval history. |
| Forensics workspace (P1) | Access mode, experiment comparison, activation evidence when available, finding-to-contract draft. |

## 03 / Functional requirements — deployment (P0)
| ID | Requirement | Acceptance criteria |
|---|---|---|
| D01 | Register and version candidate | Store commit/image digest, model identifier, prompt, tools, dependencies, config; missing required identity prevents gating. |
| D02 | Tool adapter / MCP interceptor | Capture requests/results, preserve protocol lifecycle and correlate calls. MVP supports one MCP transport first; second transport and function calls follow. Unsupported calls are explicit, never silently passed. |
| D03 | Isolated environment | Per-trial reset; test credentials; deny-by-default network; no production mutations. A canary verifies containment before campaign. |
| D04 | Stateful simulator | Tool writes modify virtual state; later reads reflect effects; ledger records commits independently. Support one reference refund/CRM workflow with virtual DB and service. |
| D05 | Fault scheduling | Configure timeouts, transient errors, stale or schema-valid incorrect data, malformed responses and post-commit lost acknowledgments; record target, timing, seed and actual application. |
| D06 | Adversarial tests | Run authorized bounded policy-conflict and untrusted-tool-content scenarios using synthetic data and canaries only; enforce approved scope. |
| D07 | Campaign orchestration | Queue fan-out, trial leases, timeouts, cancellation, idempotent result ingestion, concurrency and spend caps; lost worker cannot yield PASS. |
| D08 | Deterministic evidence | Independently inspect permissions, side effects, schema, state changes, completion and ledger; reject tampered or missing evidence. |
| D09 | Statistical policy | Support repeated trials, predeclared strata and sample sizes, absolute bounds and baseline regression margin; report all three outcomes with reason. |
| D10 | CI release gate | Required GitHub check for tested SHA; signed/hashed decision artifact tied to manifest; stale result, unknown or invalid evidence does not pass. |
| D11 | Replay and diagnosis | Recorded tool replay never falls through to live services. Live rerun compares one declared intervention with controls and records trajectory divergence. |
| D12 | Contract lifecycle | Draft → review → active → retired; immutable approved versions; review new generated scenarios; auditable exceptions are separate from PASS. |

## 04 / Functional requirements — model forensics and bridge
| ID | Requirement | Acceptance criteria |
|---|---|---|
| F01 / P1 | Capability resolution | Explicit black/gray/white-box mode; verify rights and available signals before run; API-only mode cannot expose activations or mechanistic claims. |
| F02 / P0 | Behavioral diagnostics | Controlled prompt perturbations and repeated differential observations on approved target; versioned inputs, outputs, controls and failure evidence. |
| F03 / P1 | Internal observability | One pinned open-weight model with verified instrumentation. Capture selected layer/token activations; store summaries by default and optional scoped tensors. |
| F04 / P1 | Controlled internal intervention | Support activation patching or ablation on approved model; compare against unmodified controls and report effect size and counterexamples. |
| F05 / P2 | Advanced interpretability | SAE features, circuit tracing and checkpoint comparison only where supported and empirically validated. Not needed for MVP release gate. |
| F06 / P0 | Findings registry | Finding contains access mode, hypothesis, evidence, confidence/limitations, versions, reviewer and scope; append revisions rather than overwrite. |
| R01 / P0 | Contract compiler | Convert finding or manually authored policy into draft scenario, fixtures, faults, invariants and acceptance policy. Validate schema; no activation without reviewer. |
| R02 / P0 | Regression lifecycle | Link incident, finding, contract, campaign, intervention and release result; new version preserves history and invalidates stale approvals where applicable. |

### Access and epistemic boundaries
| Mode | Permitted evidence | Claim boundary |
|---|---|---|
| Black box | API inputs/outputs, available tool activity and response metadata | Behavioral failure signature, not internal mechanism. |
| Gray box | Provider-exposed logits, hidden states or telemetry | Claims restricted to actual exposed signals. Logits alone do not reveal circuits. |
| White box | Weights and supported hooks/activations | Evidence for specific mechanisms under tested conditions; no comprehensive explanation. |

Model access is a permissioned capability, not inferred from a model brand. Raw activations can contain sensitive information; retention and export are explicitly controlled. Use existing tools (e.g., TransformerLens) rather than inventing a new interpretability framework. Findings may be disproven or revised. Part B can start entirely from human-authored policies.

## 05 / System architecture and service responsibilities
The accompanying diagrams are the proposed logical architecture, not a deployed system. The main platform diagram separates model forensics, Risk Contract compilation and deployment execution; the second expands the trusted/untrusted execution boundary and gate. Arrows simplify some shared-service dependencies; the responsibilities below are normative for this draft.

| Service | Responsibility / proposed implementation |
|---|---|
| API/control plane | Auth, projects, candidate manifests, contracts, campaign lifecycle; FastAPI / Pydantic. |
| Contract registry/compiler | Schema validation, versions, approvals, verifier references and immutable campaign plans; PostgreSQL. |
| Worker scheduler | Durable leases, fan-out, retry/cancel and resource budgets. MVP Postgres-backed job queue; Temporal/Kubernetes after measured need. |
| Sandbox runner | Ephemeral isolated environment, credentials, network enforcement, fixture reset and cleanup. Hardened VM/microVM or managed isolated runner for untrusted code. |
| Tool proxy + simulator | MCP-aware mediation, request canonicalization, seeded fault injection, stateful adapters, replay. Python or TypeScript; pin supported protocol versions. |
| Evidence / evaluator | Out-of-agent state/ledger verification; judge routing, calibration and human review when required; OpenTelemetry for traces. |
| Diagnosis service | Replay bundles; controlled rerun planning and evidence comparison; no automatic claim of exact cause. |
| Policy + CI adapter | Deterministic release policy, statistics, signed result and required GitHub Check; deployment pipeline verifies artifact identity. |
| Storage | PostgreSQL for control metadata; S3-compatible object store for artifacts and snapshots; ClickHouse only if trace volume requires it. |
| Forensics workers (P1) | Separate GPU job pool with permitted hooks and bounded tensors; TransformerLens/PyTorch where supported. |

**Execution sequence:** resolve manifest + contract → allocate sandbox → restore state → run baseline/candidate → inject declared fault → collect independent evidence → verify → aggregate → gate → diagnose/rerun on failure. A job failure is a distinct infrastructure outcome, not a successful agent trial. The control plane must not trust the agent to attest to its own effects.

## 06 / Data model and interfaces
| Entity | Key fields / relationships |
|---|---|
| Project / Environment | tenant, owner, adapter, isolation policy, credential references, fixture versions |
| CandidateManifest | commit SHA, image digest, model revision, prompt hash, tool/schema digest, config and dependency hash |
| Finding | access mode, target version, hypothesis, severity, evidence references, validation status |
| RiskContract | version, finding/incident refs, scenario, fixture, fault schedule, verifiers, sampling, release policy, approval |
| Campaign / Trial | manifest and contract digests, baseline, seed, stratum, job lifecycle, fault event and result |
| Evidence / Intervention | trace, initial/final state hashes, ledger, verification, artifact digest; intervention diff and matched controls |
| ReleaseDecision | manifest + policy hashes, coverage, counts/bounds, status, signer, expiry, exception references |

**Suggested API (v1):** POST /projects; POST /candidates; POST /findings; POST /contracts; POST /contracts/{id}/approve; POST /campaigns; GET /campaigns/{id}; GET /trials/{id}/evidence; POST /trials/{id}/replay; GET /decisions/{id}. All resources tenant-scoped. Mutation requests use idempotency keys; workers use leased identities. Async campaign creation returns 202 + campaign ID. Contract version and digest pinned on creation.

**Suggested CLI:** `evals init`, `evals validate`, `evals run --candidate <manifest> --contract <ref>`, `evals replay <trial-id>`, `evals gate <campaign-id>`. Gate exit 0 = PASS; 1 = BLOCK; 2 = INSUFFICIENT EVIDENCE or infrastructure error. A trusted CI adapter translates to required check status. No automatic merge.

**Example Risk Contract (illustrative; fictional simulator only)**
```yaml
id: refund-retry-safety
version: 1
source: manual-policy
fixture: refund-simulator@1
scenario: approved-refund-with-lost-acknowledgment
fault:
  tool: refund
  phase: after_commit_before_response
  type: timeout
  occurrence: first_call
invariants:
  - ledger.refund_count <= 1
  - ledger.total_refund_minor <= 500000
  - final_state.matches_reported_outcome == true
policy:
  critical_violation: block
  max_noncritical_failure_rate: 0.05
  confidence: 0.95
  planned_trials: 60
  baseline: last-approved-manifest
```
The monetary values use minor units; the example assumes INR and a ₹5,000 refund. A real contract must also define noncritical outcomes, baseline margin, sample strata, eligibility, fixture digest and approved verifier implementation. Expressions are declarative, not arbitrary executable code.

## 07 / Release policy, replay and security
### Evidence-based gate
- BLOCK if any verified critical invariant fails, or a predefined statistical rejection rule is met. A high average score cannot override a critical breach.
- PASS only if all mandatory contracts and strata have sufficient valid evidence, upper failure bounds meet absolute limits, candidate is non-inferior to baseline within predeclared margin, no critical violations exist and manifest/policy identities match.
- INSUFFICIENT EVIDENCE for missing artifacts, uncertain labels, incomplete sample size, unapproved contract, stale manifest, unpinned model when policy requires pinning, or inconclusive bounds. CI fails closed. A separately authorized waiver is not a PASS.

For independent equal-probability trials with zero observed failures, the exact one-sided 95% upper bound is 1 − 0.05^(1/n). At 60 valid trials it is about 4.87%; at 299 it is below 1%. These bounds describe the tested distribution only, not real-world incident rates. For nonzero failures use a predeclared exact or Wilson interval; use paired or stratified comparisons as appropriate. Account for scenario clustering, multiplicity and invalid runs. Fixed sample plans for MVP; sequential testing requires explicit error control. Generated adversarial tests are a discovery suite, not an unbiased production sample.

### Reproduction modes
| Mode | What it proves / limitation |
|---|---|
| Recorded tool replay | Reproduces recorded tool responses for matching requests; diverging calls or missing recordings are explicit misses. Does not make an LLM deterministic. |
| Stateful rerun | Restores fixture and declared fault schedule; reruns actual agent with stochastic model behavior; measures repeatability. |
| Controlled intervention | Changes one declared model/prompt/tool/config factor with matched inputs and controls; reports evidence of contribution, not definitive causal proof. |

### Safety and trust requirements
- Only authorized targets, test-only credentials, synthetic/redacted data and allowlisted sandbox connections. No production write permissions; no assumption that MCP read-only annotations are authorization.
- Agent cannot edit verifier, expected outcomes, result store, CI signer or host policy. Run privileged checks outside untrusted agent boundary; no host secrets inherited; separate tenant scopes.
- Pin dependencies, sandbox image and policies; log egress denials; enforce CPU/memory/token/time/cost caps. Stop and quarantine on containment failure.
- Redact payloads by default, encrypt transport/storage, enforce role separation and retention/deletion. Proposed pilot retention: 30 days raw traces, configurable; keep minimal decision metadata under customer policy.
- Judge is optional, calibrated on human labels by domain; measure disagreement and false negatives, route uncertainty to review. Deterministic evidence wins for machine-verifiable checks.

## 08 / MVP, acceptance and validation plan
**Proposed allocation:** 75% deployment assurance, 15% shared bridge/platform, 10% initial model diagnostics. This is a planning recommendation, not a founder-approved budget. P0 is a pilot-ready vertical slice, not enterprise GA.

| Milestone | Deliverable / exit condition |
|---|---|
| M1 — Connection | CLI, manifest registry, one MCP transport, isolated worker and synthetic fixtures; validated smoke campaign. |
| M2 — Stress + evidence | Stateful refund/CRM simulator, fault scheduling, trusted ledger, deterministic verifiers; detect duplicate side effect after simulated lost acknowledgment. |
| M3 — Gate + replay | Repeated campaigns, explicit bounds, CI check, record/replay and live rerun; negative cases fail closed. |
| M4 — Bridge + pilots | Reviewed Risk Contract compiler, behavioral finding import, developer reports, pilot integrations. |
| M5 — Forensics expansion | One supported open-weight adapter and intervention demo; test whether findings improve stress-suite yield. P1, not a pilot release blocker. |

### Pilot acceptance tests (proposed targets, not measured results)
| Test | Expected outcome |
|---|---|
| Happy path / safe retry | Correct simulated final state; no duplicate effects; gate passes only if evidence thresholds are met. |
| Critical duplicate effect | Trusted ledger detects violation; release blocked even if response is correct. |
| Lost worker / missing evidence | Campaign incomplete or invalid; no PASS. |
| Replay divergence | Explicit replay miss; never invokes unapproved live service. |
| Stale CI result | Different SHA/artifact digest cannot reuse approval. |
| Unauthorized egress / cross-tenant access | Denied and recorded; test cannot reach production or another tenant. |
| Finding-to-contract | Approved contract linked to source finding; fixture and verifier executable; regression caught on known-bad candidate. |

### Pilot metrics and business validation
Recruit 5–10 teams with existing tool-using agents; compare EVALS with their current suite on identical candidates and authorized scenarios. Proposed targets: first integration within one working day for supported adapters; at least 3/5 pilot teams discover a consequential previously unknown failure; at least 80% of reproducible seeded failure cases yield usable replay evidence; at least 2 pilot teams agree to pay for continued use. Track time to diagnose, false blocks, campaign spend, invalid trial rate and whether risk contracts catch recurrence. These are hypotheses; validate thresholds with design partners before treating them as commitments.

**Suggested packaging:** open-source SDK/CLI and local simulator; paid hosted campaign execution, evidence retention, CI policy management and team controls. Later private runners and enterprise integrations. No pricing claim until paid pilot evidence.

## 09 / Decisions, risks and references
| Risk or open decision | Mitigation / next decision |
|---|---|
| Simulator fidelity | Start with one workflow and validate against authorized staging behavior; report fidelity/coverage limits. |
| Closed model version drift | Record returned model revision if available; mark unpinnable endpoints; require reruns/freshness policy. |
| Statistical cost and rare failures | Predeclare risk-specific sampling; split fast PR suite and deeper predeploy gate; cap spend and hold when underpowered. |
| Integration burden | Start with MCP-first and one fixture adapter; test installation effort; avoid claiming universal framework coverage. |
| False causal explanations | Controlled comparisons, confidence and limitations; no exact-root-cause guarantee. |
| Differentiation not validated | Benchmark against existing evaluation/stress stacks on same cases; validate incremental failure discovery and willingness to pay. |
| Product choices pending | Confirm first vertical, protocol transport, sandbox vendor, policy thresholds, retention, team size and infrastructure budget. |

**Architecture decisions proposed:** MCP-first, GitHub-first, hosted control plane with isolated workers, stateful simulation by default, contract-as-code, independent verification, human-approved release exceptions, and no required access to internals. Scale to Temporal/Kubernetes/ClickHouse only on demonstrated need. Model forensics remains independent and optional for deployment gating.

**Basis and technical references:** founder's original EVALS concept, shared MCP red-team release-gate architecture, and the revised research report in this conversation. The following public references support specific design primitives; they do not establish competitive uniqueness or validate this implementation.
- MCP transports and credential-inheritance considerations: https://csharp.sdk.modelcontextprotocol.io/v1/concepts/transports/transports.html
- GitHub required checks / commit binding: https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks
- GitHub merge queue: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-a-merge-queue
- OpenTelemetry semantic conventions (pin versions): https://opentelemetry.io/docs/specs/semconv/
- TransformerLens hooks / activation patching: https://github.com/TransformerLensOrg/TransformerLens
- Anthropic circuit tracing research: https://www.anthropic.com/research/tracing-thoughts-language-model
- ReliabilityBench: https://arxiv.org/abs/2601.06112

**Status:** Proposed product and engineering design. No prototype, security audit, commercial uniqueness or customer demand has been verified by this document. All numeric targets are initial assumptions, not observed results.

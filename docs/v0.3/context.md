# EVALS v0.3 · Investigation architecture and execution guide

Use this guide to build the forensics pilot from the [7 December 2026 PRD](../../EVALS_PRD_v0.3.md). The implementation log records completed work and verification. The numbered parts describe the pilot design and remaining checks. The pilot decision is in Part 20.

## Implementation log

### Milestone 1 · Investigation entry point

- Investigations opens first. An authorized user can select an approved model, enter a question and run a matched-seed prompt pair from a fresh workspace. Deployment assurance contains the optional refund sample. [Workspace](../../frontend/index.html) · [Browser workflow](../../frontend/src/investigations.js)
- The API persists tenant-scoped investigations, immutable comparison plans and runs in SQLite. A replayed submission keeps its run ID. An intentional rerun has a new run ID, the same frozen plan version and a source link. Results retain model identity, observed provider revision, scores, failed arms and missing-signal reasons. [API](../../backend/api/app.py) · [Comparison](../../backend/core/investigations.py)
- The Part 1 test run passed 400 backend and 48 frontend tests. Chromium verified a synthetic comparison, a fresh browser reopening saved evidence, rerun and the optional refund sample. Trained GPT-2 verification is part of M3. [API tests](../../backend/tests/test_investigations_api.py) · [Local setup](../../README.md)
- Part 08 now shows both planned arms after an interrupted run, including any retained output and which observations were never recorded. A missing revision has its own explanation. Verification passed 457 backend and 48 frontend tests. A headless Chromium smoke test verified interrupted-run rendering. Pytest skipped two browser tests because Python Playwright was unavailable and skipped the opt-in trained-checkpoint test. [Browser contract](../../backend/tests/test_investigation_browser_contract.py) · [Run inspection](../../frontend/src/investigations.js)

### Milestone 2 · Durable observability

- The local control database commits the queued run, idempotency record and submission span together. A worker claims a lease and records its attempt before inference. Each completed arm publishes evidence incrementally. A worker loss preserves partial evidence and marks unknown completion. A new submission linked to the source is the deliberate retry path. [Queue and leases](../../backend/core/storage.py) · [Worker](../../backend/core/investigation_worker.py)
- Run traces connect submission, worker execution, both inference arms and artifact publication. Reruns link back to the source trace. History filters use project ID, observed revision, operation and outcome. Readers can inspect span availability and download authenticated evidence. [Trace and artifact routes](../../backend/api/app.py) · [Workspace](../../frontend/src/investigations.js)
- The file-backed SQLite store and optional S3 adapter retain model text as canonical JSON bytes with a SHA-256 digest and an expiration deadline. Investigation responses redact recognized sensitive text patterns. Evidence reads check tenant scope and digest and distinguish expired, missing, altered and temporarily unavailable objects. When redaction changes a plan, the control database keeps its original inputs separately for worker execution until the plan deadline. Restrict database access and use approved inputs. Pattern matching cannot detect every sensitive value. [Evidence store](../../backend/core/evidence.py) · [Evidence publication](../../backend/core/investigation_worker.py)
- Verification passed 414 backend and 48 frontend tests. Chromium checked history filters, retained trace inspection and authenticated export on a synthetic run. Backend tests cover API restart, a killed worker process, expiry at the exact deadline, tenant isolation and unavailable or altered objects. S3 and OTLP tests use client doubles. [Observability tests](../../backend/tests/test_investigation_observability.py) · [OTLP sender](../../backend/core/investigation_telemetry.py) · [OTLP/HTTP specification](https://opentelemetry.io/docs/specs/otlp/#otlphttp)
- Part 10 adds PostgreSQL control storage and verifies its queue transactions against a temporary PostgreSQL server. Part 11 verifies a local Collector Contrib archive across process restart. Live S3 and production telemetry backend verification remain deployment work. Docker's engine was unavailable; verification used native binaries.

For separate local execution, give the API and worker the same file-backed `EVALS_DB_PATH` and approved-model configuration. Set `EVALS_INVESTIGATION_WORKER=external` for the API. Start a worker with `python -m backend.core.investigation_worker`. The worker supervises an inference child and stops it at the lease deadline. Local development defaults to an inline worker with a cooperative budget and fenced writes. Set `RAW_TRACE_RETENTION_DAYS` to configure retention, which defaults to 30 days. Set the API's `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to the receiver's full trace URL to export completed traces. Configure the receiver's own retention policy. [Local API setup](../../README.md)

To use an S3-compatible bucket, install `.[artifact-s3]` in both processes and set `EVALS_INVESTIGATION_ARTIFACT_STORE=s3`, the bucket name and the endpoint and credentials if required. Use the same bucket and endpoint for the API and workers. Workers need PutObject, GetObject and DeleteObject on the investigation prefix for each authorized tenant. Cleanup uses the control database and needs no bucket listing. Keep a bucket lifecycle policy aligned with retention for expired objects, uploads made before Part 12 and writes that finish after cleanup. The API applies the manifest deadline at read time. [Environment settings](../../.env.example) · [S3 object API](https://docs.aws.amazon.com/boto3/latest/reference/services/s3/client/put_object.html)

### Milestone 3 · Controlled internal experiments

- Investigations supports white-box patching and ablation through frozen plans. The plan names the scored next token, expected direction, absolute tolerance, layer, token indices, inputs and budget. The worker records baseline, sham, and intervention probabilities on matched seeds. Captures produce scoped activation summaries. Raw tensors require explicit export rights at submission and read time. [Plan and outcome rules](../../backend/core/intervention_experiments.py) · [GPT-2 adapter](../../backend/core/forensics_adapter.py)
- Saved runs show the control and intervention effects by input and keep held-out examples separate from repeatability trials. Missing scores or failed shams limit interpretation. A linked rerun compares arm scores against the original tolerance and records whether a second engineer submitted it. [Workspace](../../frontend/src/interventions.js) · [Intervention tests](../../backend/tests/test_investigation_interventions.py)
- For trained runs, use the separate worker setup above. Configure both processes with the same pinned checkpoint, tenant, and `EVALS_FORENSICS_RIGHTS=observe,instrument,intervene`. Keep the weights and tokenizer in the local Hugging Face cache and set `EVALS_FORENSICS_DEVICE=cpu` for the reference path. The opt-in test uses revision `607a30d783dfa663caf39e06633721c8d4cfcd7e` with `EVALS_TEST_TRAINED_GPT2=1`. [Checkpoint setup](../../DEMO.md)
- [Part 14](#14-trained-checkpoint-worker) covers process isolation, hook cleanup, resource caps and local trained-checkpoint evidence.
- [Part 15](#15-controlled-intervention-protocol) separates held-out effects from repeatability checks and ties mechanism hypotheses to matched intervention evidence.
- [Part 16](#16-reproduction-and-interpretation) compares each saved arm with its linked rerun and rechecks retained evidence when the report opens.

The checkpoint used for local verification is cached under the ignored `data/m3-hf-cache` directory. Set `HF_HUB_CACHE` to that directory for the API, worker, and trained test when using this cache.

Earlier M3 verification passed 425 backend tests with the trained test enabled and 48 frontend tests. Chromium exercised plan submission, all three arms, and rerun with a synthetic target. On the pinned trained checkpoint in the separate CPU float32 worker, a second developer test identity reproduced all six scores exactly at a predeclared tolerance of 0.001. Both sham deltas were zero. The intervention reduced next-token probability by 0.03220 on the repeatability prompt and 0.02282 on the held-out prompt. Both effects were counterexamples to the declared increase. The worker retained controls for an invalid donor alignment, rejected a one-element capture budget, and denied an unpermitted raw export. [Verification cases](../../backend/tests/test_investigation_interventions.py)

### Milestone 4 · Finding review and regression reuse

- Draft a finding from a retained measurement pair in Investigations. Each revision records the author, hypothesis, interpretation, confidence rationale, limitations and exact run, plan, arm and artifact digests. A reviewer can open a revision link, inspect or rerun its evidence, and record agreement, disagreement or expiry. A later interpretation appends a revision. The original reviews and digests stay attached to their revision, including when evidence expires. [Findings workspace](../../frontend/src/findings.js) · [Citation verification](../../backend/core/finding_evidence.py)
- An independently reviewed, supported revision can produce a draft Risk Contract in an authorized project. The contract digest includes the source revision, review and evidence digests. Existing contract approval governs campaign execution. SQLite retains verified trial evidence references, signed decisions, and linked campaign snapshots so the regression report can reopen the exact finding and both cases after restart. [Contract compiler](../../backend/core/contracts.py) · [Storage](../../backend/core/storage.py) · [Release report](../../backend/core/reporting.py)
- Verification passed 434 backend tests with the trained test enabled and 48 frontend tests. Chromium exercised project-free drafting, shared paired evidence and independent review. The local refund regression passed its control, detected a duplicate refund in the changed case and issued `BLOCK`. Both artifacts and the approved source revision reopened after an API restart. External CI publication and live candidate isolation remain pilot integration work. [Finding and regression tests](../../backend/tests/test_investigation_findings.py)

### Parts 17–20 · Review, benchmarks and pilot baseline

- Shared links select the requested finding revision. A missing revision produces an error. The contract editor links to the reviewed source and submits later contract versions through the same evidence checks. Direct contract creation rejects unverified finding references. [Browser workflow](../../backend/tests/test_pilot_browser.py) · [Regression and restart cases](../../backend/tests/test_investigation_findings.py)
- In Investigations, open **Benchmark registry and signal checks**. Use a behavioral comparison to prepare a BE2 draft. Review the controls, model and adapter version, expected answers, minimum accuracy and tolerance before registration. Optional case fields `cue_answer` and `group` enable cue flips and grouped accuracy deltas. Recalculate the digest after editing cases. An independent actor reruns the saved plan, then a reviewer can compare both run IDs for promotion. The reference evaluator can reproduce a measured failure.
- **Method support and prerequisites** runs the [16 synthetic fixtures](../../backend/core/reference-v1.yaml). Run them locally with `python -m backend.core.reference_suite` or pass a YAML file of authorized observations. The CLI exits successfully when all reference checks pass. Each result includes fixture and specification hashes, access, controls, limitations, tolerance, observed metrics and the separate reference and model outcomes. Missing prerequisites can be recorded with an `unavailable` reason in the observations. The offline scores do not promote a method. [Metric functions](../../backend/core/reference_metrics.py) · [Reference tests](../../backend/tests/test_reference_suite.py)
- Only paired BE2 has a dedicated live benchmark promotion path. The other 15 protocols score supplied observations. They still require their respective model or pipeline collectors and independent validation. The gray-box check uses the configured Chat Completions provider. Automated provider tests use a synthetic HTTP transport.
- Enter an optional cohort when creating an investigation. Open **Pilot measurements** to review its baseline. See the [measurement rules and human checks](part20-pilot.md) before a live pilot.

## 01. Product boundary and unit of work

An ML or agent engineer starts with an approved model and a question about a behavior change. An **investigation** owns that question. A versioned **plan** defines the comparison. A **run** executes one plan version. A **finding revision** records what an engineer concludes from specific runs. Keeping these identities separate lets a colleague rerun the original comparison after the interpretation changes.

Observe inference, tools and supported internal signals during authorized runs. Always-on production interception is outside the pilot. A measured null effect or an inconclusive finding is a valid outcome. Release checks are an optional downstream use. A first-time investigator needs neither a contract nor a release campaign.

## 02. Starting point and code ownership

| Area | Implemented starting point | Work to reach the pilot |
| --- | --- | --- |
| Workspace and API | FastAPI serves investigation-first onboarding, saved comparisons, history filters and tenant-scoped evidence. Capture, patch and ablation are available through the model forensics view. | Integrate the trained-checkpoint and finding-review workflows into investigations. [Workspace](../../frontend/index.html) · [API](../../backend/api/app.py) |
| Behavior | The experiment UI can run an approved model and record matched-seed behavioral observations. Access rules distinguish three modes. | Validate an actual gray-box collector in M5. [Comparison](../../backend/core/investigations.py) · [Access rules](../../backend/core/forensics.py) |
| Internals | The investigation worker supports scoped GPT-2 capture, patching and ablation. Reports preserve the baseline, sham, intervention and reproduction measurements. | An independent pilot engineer still needs to rerun and inspect the experiment. [Adapter](../../backend/core/forensics_adapter.py) · [Demo](../../DEMO.md) |
| Telemetry | Investigations retain connected behavioral and white-box spans, integrity diagnostics and digest-verified outputs. A local collector archive survives process restart. Assurance has its own trial timelines, audits and verifier spans. | Verify production collector storage and add tool instrumentation through supported adapters. [Evidence](../../backend/core/evidence.py) · [OTLP sender](../../backend/core/investigation_telemetry.py) |
| Execution | SQLite or PostgreSQL persists control records, findings and investigation leases. The separate supervisor enforces runtime and optional CPU/RSS budgets. Legacy internal forensics jobs and the campaign scheduler still use in-process state. | Verify live S3 and production telemetry deployment and provision GPU limits where needed. [Worker](../../backend/core/investigation_worker.py) · [Storage](../../backend/core/storage.py) |
| Assurance | Reviewed contracts, simulator, fault injection, ledger, verifier, gate and CI payload adapter form a working local path. | Keep this available as a selected example. Live candidate isolation and external CI publication are separate integrations. [Simulator](../../backend/core/simulator.py) · [Prior requirements](../../EVALS_PRD.md) · [Implementation history](../../context.md) |

## 03. Proposed pilot topology and delivery order

```mermaid
flowchart LR
  UI[Investigation workspace] --> API[FastAPI control plane]
  API --> DB[(PostgreSQL metadata and job queue)]
  DB --> W[Worker process]
  W --> A[Approved callable or local GPT-2 adapter]
  A --> T[Authorized tools when used]
  W --> O[(Tenant-scoped evidence objects)]
  W --> DB
  API --> O
  API --> C[Trace collector and persistent search]
  W --> C
  API --> R[Finding review and optional Risk Contract]
```

Keep authorization, history, plan submission and review in FastAPI. Workers own model calls and hooks. The database owns identities and completion state, object storage owns retained evidence bytes, and the trace backend owns span search. Instrument the adapter and tool boundary in the worker even when a provider cannot propagate trace context internally.

| PRD milestone | Build sequence | Exit demonstration |
| --- | --- | --- |
| M1 · Entry point | Parts 4–9, using the existing control store for the first slice | Run and reopen a model-only comparison |
| M2 · Durable observability | Parts 10–13 | Restart deployed services and retrieve verified evidence |
| M3 · Validated internal experiment | Parts 14–16, on the M2 worker | Independently reproduce trained-model measurements |
| M4 · Finding and regression | Parts 17–18, using retained runs | Review a revision and exercise one approved regression |
| M5 · Broader diagnostics | Part 19, per method | Independently reproduce a reference case |

## 04. Investigation-first workspace

Make Investigations the landing view. Show approved targets, a question field and recent investigations with model, last run time and outcome. Selecting a row opens the saved plan, run and evidence. An existing project may provide tenant organization behind the scenes. The user can start directly from the model and question.

Move seeded refund/CRM fields, tool schemas and default fixture behind an explicit assurance sample. Prior requirement D04 models a refund that commits before the caller receives its acknowledgment. The independent ledger exposes duplicate effects after retry. Preserve that scenario for regression work. **Check:** start from a fresh workspace, complete a comparison without CRM fields, close the browser and reopen it from history.

## 05. Approved targets and capability resolution

Extend the existing target registry and capability endpoints. Bind selectable identities to operator-approved callables or checkpoint loaders. At submission and execution, resolve tenant access, permitted operations and signals the adapter can actually collect. Snapshot requested and observed revision for each condition, including unknown provider versions and observed drift. Surface unavailable signals with reasons such as unsupported collection or denied permission.

| Mode | Exposed evidence | Claim boundary |
| --- | --- | --- |
| Black box | Paired inputs and outputs, available usage and timing | Behavioral change on the tested inputs |
| Gray box | Behavioral results plus signals verified by the provider adapter | Cite only signals collected for this run |
| White box | Permitted captures and controlled interventions | Name checkpoint, tested inputs and intervention |

**Check:** an approved behavioral target runs through the UI, an unauthorized operation fails at the API, and a provider revision change appears in the comparison.

## 06. Versioned comparison plan

Freeze the question, input-set version, baseline condition, deliberate change, metric and units, expected direction, repetitions and resource limit before execution. Save prompt, tokenizer, adapter and model configuration versions where available, together with generation settings and seeds. Record unavailable version fields explicitly. Store sensitive input material under the evidence policy in Part 13.

Pair baseline and changed conditions by input and repetition. Identical prompts repeated with deterministic inference check repeatability. Distinct held-out inputs test generalization. Label these groups when defining the plan. Editing a submitted plan creates a new version. **Check:** reopening a run shows exactly which input set, conditions and scoring rule produced it.

## 07. Browser-to-API contract

Build investigation navigation in the [frontend application](../../frontend/src/app.js) and reuse the [forensics UI](../../frontend/src/forensics.js). The following routes are proposed additions to the [existing API](../../backend/api/app.py).

| Action | Proposed interface | Response contract |
| --- | --- | --- |
| Start or browse | POST or GET /investigations | Created identity or tenant-filtered history |
| Save comparison | POST /investigations/{id}/plans | Immutable plan version and validation feedback |
| Execute or rerun | POST /investigations/{id}/runs | Accepted run ID, pinned plan version and status link |
| Inspect | GET /investigations/{id}/runs/{run_id} | State, paired observations, trace reference, evidence availability |

Use existing session and tenant checks. Verify parent-child ownership at lookup. Key submission retries by tenant and idempotency key, returning the original run for the same request and a conflict for changed content. An intentional rerun uses a new key and links to its source. **Check:** double submission creates one run, and navigating back restores its result.

## 08. Behavioral execution and paired evidence

The worker resolves the approved target and invokes both conditions for each frozen input and seed. The run retains the target identity. Each arm records its input ID, condition, repetition, seed, observed revision, collection status and score. Authorized outputs are stored as policy-redacted artifacts. Failed calls retain their collection reason. Inspection verifies retained evidence and explains expired or unavailable output.

The results view shows baseline and changed outputs side by side, metric units, expected direction, per-pair effects, input group labels and counterexamples. It reports how many planned pairs contributed to the mean effect. A pair contributes only when both arms have valid scores. When one scored arm omits its revision, the run retains the measurement and marks interpretation inconclusive with a specific explanation. Interrupted runs show the planned pairs and identify arms with no recorded observation.

The M1 browser contract checks that an authorized reader can reopen a saved comparison from history and inspect the target, outputs, scored-pair count and missing-signal reasons. The API tests also cover matched seeds across inputs, failed or invalid responses, and revision drift. [Behavioral execution](../../backend/core/investigations.py) · [API tests](../../backend/tests/test_investigations_api.py) · [Browser contract](../../backend/tests/test_investigation_browser_contract.py)

## 09. Durable data model and lineage

| Record | Relationships and durable fields |
| --- | --- |
| Investigation and plan version | Tenant, project if used, creator, target, question, immutable plan body and input references |
| Run and attempt | Plan version, target snapshot, source run for reruns, job state, attempt ID, lease, trace ID, timing and outcome |
| Observation | Run, attempt, input, condition, repetition, metric value or missing reason, evidence and span references |
| Artifact manifest | Tenant, digest, object key, content type, redaction class, retention deadline and availability |
| Finding revision and review | Finding ID, revision, cited runs/observations/digests, reviewer disposition and optional reproduction run |
| Regression lineage | Exact reviewed finding revision, approved contract version, regression run and decision reference |

Use tenant-qualified relationships throughout. Index run history by tenant and time and support lookup by project, observed model revision, operation and outcome. Keep existing SQLite records readable during migration. Mark historical evidence unavailable where the original process-memory artifact has disappeared. **Check:** a historical finding still opens and identifies each missing dependency.

The SQLite path retains the investigation, frozen plan, run, attempt, observation, trace and artifact manifest relationships across restart. Run history has tenant/time and tenant/investigation/time indexes; existing project, observed-revision, operation and outcome filters remain available. Schema initialization adds tables and indexes without rewriting historical finding JSON.

Every saved finding revision exposes an `evidence_url`, including findings created before investigations existed. Its evidence response preserves modern `claims` and lists older opaque references in `legacy_evidence`, each with its original `ref`, `availability: "unavailable"`, a missing reason and no output. These references have no durable manifest and are not fetched as arbitrary object keys. Modern citations retain their digests when a run, plan, observation, manifest or object disappears and explain the missing dependency. Shared finding links can open the revision even when its source run is missing. Historical records keep their original review metadata; inspection does not manufacture new measurements or reviews. [Part 09 tests](../../backend/tests/test_durable_lineage.py) · [Citation resolution](../../backend/core/finding_evidence.py)

Part 09 verification passed all 14 lineage tests, 471 backend tests overall and 48 frontend tests. Two optional browser tests and the opt-in trained-checkpoint test were skipped; shared-link rendering was syntax-checked but not exercised in a browser during this verification.

## 10. Queue, worker isolation and recovery

In the proposed pilot deployment, insert the run and queued job in one PostgreSQL transaction. A separate worker claims it with a time-limited lease, records an attempt and applies the frozen resource budget. Use a conditional update on the lease and attempt ID when publishing results so a late worker cannot supersede the accepted attempt.

Persist queued, running, succeeded, failed and interrupted outcomes. On lease expiry mark the attempt interrupted and retain its partial evidence. A new attempt records its own identity and consumed budget. Treat a provider call with unknown completion explicitly before retrying, especially when tools may have effects. Enforce runtime and compute limits outside model code. **Check:** kill a worker mid-run, restart it and the API, and observe a terminal or recoverable recorded outcome with no duplicate accepted measurements.

The supervisor now records elapsed runtime and sampled process-tree CPU/RSS usage on the accepted attempt. Optional frozen `max_cpu_seconds` and `max_memory_mb` limits require external workers; the parent checks them every 100 ms and kills uncooperative inference. Interrupted attempts retain unknown provider completion and a stop reason. Process-start failures become interrupted records rather than stranded running jobs. The local worker loop logs execution errors and continues polling. These CPU/RSS controls do not measure GPU VRAM; use deployment-level GPU limits for that path.

`EVALS_DB_PATH` accepts a PostgreSQL URL with the `postgres` extra installed. The control plane and finding registry use the same database, and PostgreSQL requires a shared S3 artifact store unless a caller explicitly supplies a store. Run, queue state, initial trace and submission receipt commit together. Short write transactions use a shared transaction-scoped advisory lock, including claim and fenced publication; model execution holds no lock. This is a correctness-first serialized writer path, not a high-throughput queue benchmark. Existing SQLite files remain readable and are not automatically migrated into PostgreSQL. [Deployment setup](../../README.md#separate-investigation-workers) · [Recovery tests](../../backend/tests/test_investigation_queue_recovery.py) · [Live PostgreSQL tests](../../backend/tests/test_postgres_queue.py)

Part 10 verification passed 496 backend tests with live PostgreSQL enabled and 48 frontend tests. After the final supervisor hardening and an additional process-construction failure case, all 23 recovery cases and all three live PostgreSQL cases passed. Two optional browser tests and the opt-in trained-checkpoint test were skipped. The PostgreSQL tests use artifact doubles; they do not verify a live S3 deployment. Temporary native PostgreSQL was stopped after verification.

## 11. Trace propagation and search

Use one investigation ID across comparisons and one trace per run. Start a root span at submission and carry its trace and parent span context in the job envelope. Create children for worker execution, inference calls, tool activity, captures, interventions and artifact publication. A rerun starts a linked trace. Store review-to-run references so a finding revision can open each cited trace.

Record timestamps, durations, failures, observed revisions, artifact references and available usage/cost. Mark unavailable signals and costs as missing. Export redacted spans to a collector backed by persistent storage. Expose tenant-scoped filters for project, model revision, operation and outcome. **Check:** after API and worker restart, find a run by filter and follow its submission-to-inference chain and any tool or intervention spans. Flag missing expected spans.

Part 11 inspection validates the declared submission root, unique span IDs, trace identity and acyclic parent chains. It matches each inference to its frozen input, condition, repetition, observed revision and accepted worker attempt, then checks capture/intervention children and artifact publication digests. The trace response preserves surviving spans and adds `missing_expected_spans` and `integrity_errors`. The workspace shows these diagnostics and collector export status. Capture spans now retain their actual timing and failures, including failed captures that produced no artifact. Model-only targets continue to mark tool activity unavailable.

The exporter retries HTTP 408 as well as 429/502/503/504 and transport failures from retained pending traces. Accepted, partial and permanent rejection outcomes are recorded without automatically resending acknowledged batches. Invalid parent graphs are retained for inspection with `invalid_trace` and are not sent. Exported fields are redacted again at the wire boundary. The optional [collector configuration](../../deploy/otel-collector.yaml), pinned to Collector Contrib v0.166.0, appends to a local archive across process restart. Its file exporter buffers and does not fsync; this is not a host-crash durability guarantee. Configure collector retention independently of API retention. [Setup](../../README.md#investigation-traces-and-a-local-collector) · [Trace contracts](../../backend/tests/test_investigation_traces.py) · [Real collector restart check](../../backend/tests/test_live_trace_collector.py)

Part 11 verification passed 531 backend tests and 48 frontend tests. The full run skipped two browser tests, the opt-in trained-checkpoint test, three live PostgreSQL tests and the optional collector test. The three PostgreSQL tests and official Collector Contrib restart test then passed with their native services enabled. The latter retained both original and linked rerun traces, preserved archive bytes across forced process termination and contained no synthetic secret. Temporary services were stopped afterward. Browser rendering and the trained checkpoint were not revalidated in this run.

## 12. Artifact publication and integrity

Write redacted outputs, selected capture summaries and permitted tensors to S3-compatible storage. Compute the digest over the exact retained bytes and store it in a tenant-scoped manifest. Publish verified references and the successful attempt state in a database transaction after object upload. Reconcile orphan uploads after crashes. Distinguish partial availability, expiry and digest mismatch in the reader.

Check authorization before object reads and verify the digest when reopening or exporting evidence. A finding cites the original digest even if retention later removes the bytes. **Check:** restart both services, open an artifact through its finding or run and verify the bytes. A missing or altered object produces an explicit evidence status.

Part 12 records each upload in `investigation_uploads` under the active lease before writing the object. The worker reads back the stored bytes and verifies SHA-256 against the digest computed before upload. The S3 adapter also checks the object metadata, tenant and key. A rejected, lost or altered upload fails the run with an inconclusive outcome. Earlier verified arms remain readable.

Each observation, its manifests and publication spans commit together with removal of their pending upload records. The final arm commits with the terminal attempt and run status. Object I/O happens outside these transactions. Before claiming work, workers reconcile expired leases and discard up to 100 unpublished objects from terminal runs in the configured storage backend and bucket. Failed deletes stay pending for retry. [Worker](../../backend/core/investigation_worker.py) · [Control transactions](../../backend/core/storage.py) · [Part 12 tests](../../backend/tests/test_artifact_publication.py)

Part 12 verification passed 547 backend tests, including all 12 publication cases, three live PostgreSQL cases and the local OpenTelemetry collector restart check. Two browser cases and the trained-checkpoint case were skipped. The publication tests inject upload, read, transaction and cleanup failures through an S3 client double. Live S3 deployment verification remains open.

## 13. Tenant policy, redaction and retention

Apply tenant access, retention and export rules to the API, trace search and artifact retrieval. Summarize sensitive prompts, tool payloads and tensors by default. Separate permission to run a capture from permission to export raw values. Record redaction or omission reasons so reviewers can distinguish denied data from a signal the target never exposed. Recheck policy when reading shared finding links.

Enforce expiry in both trace and object storage and preserve an allowed metadata marker for expired evidence. **M2 exit:** with two tenants, exercise history, trace search, direct artifact reads and export. Cross-tenant reads fail, expired evidence is marked, and an authorized reviewer can still locate retained runs, traverse their spans and verify their artifacts after restart.

Part 13 scopes history filters, run and trace inspection, direct artifact reads, downloads and shared finding links to the authenticated tenant. Opening a finding rechecks access and resolves its evidence against current retention deadlines. The API disables caching for investigation, finding, trial and forensics responses. [API](../../backend/api/app.py) · [Finding evidence](../../backend/core/finding_evidence.py)

The worker masks recognized credential fields, assignments and bearer tokens before publishing evidence. Run inspection explains masked inputs and observations. The trial explorer shows counts and omission reasons for tool arguments and recorded exchanges. Verified recordings remain available for replay. [Redaction](../../backend/core/investigation_redaction.py) · [Worker](../../backend/core/investigation_worker.py)

Captures return tensor summaries by default. Retaining raw tensors requires an explicit plan request, the actor’s `tensor:export` permission (developer or admin) and the approved target’s `export_tensors` right. Reading raw data rechecks permissions and checkpoint identity. For standalone jobs, select **Include raw tensors for this read** or request `GET /forensics/jobs/{job_id}?include_raw=true`. Investigation artifacts use their authenticated read and export URLs. Denied readers can still inspect summaries and see an omission reason. [Roles](../../backend/core/auth.py) · [Job service](../../backend/core/forensics_service.py)

The API rejects expired traces and artifacts with HTTP 410 at the deadline. Its cleanup task removes expired spans, private plan inputs and local object bytes. Run metadata retains digests and expiry markers. Private input retention starts at plan creation. Trace and artifact retention starts at submission. S3 object deletion and external collector retention require deployment policies as described under Milestone 2.

Part 13 verification passed 550 backend tests and 48 frontend tests. Seven backend cases skipped because Playwright, a trained checkpoint, a live collector or PostgreSQL configuration was unavailable. Local two-tenant checks covered filtered history, linked traces, shared findings, direct reads, exports, revoked permissions, restart and deadline cleanup. [Policy tests](../../backend/tests/test_investigation_policy.py) · [Observability tests](../../backend/tests/test_investigation_observability.py) · [Intervention tests](../../backend/tests/test_investigation_interventions.py)

## 14. Trained-checkpoint worker

Load one pinned, trained GPT-2 checkpoint and its tokenizer in an isolated worker process. Record checkpoint identity, device, dtype, adapter version and inference settings. Use the existing PyTorch adapter for selected layer and token-position capture. Return element count, mean, minimum and maximum by default. Route raw export through the permission check.

Create hooks per job and remove them in cleanup on success or exception. Terminate the worker process if necessary to enforce the resource cap. **Check:** run successive captures and a failed intervention, verify no residual hooks, exercise a resource limit and confirm raw-export denial. Record deployment evidence for these checks.

### Part 14 implementation

Configured GPT-2 investigations require `EVALS_INVESTIGATION_WORKER=external` and a shared control database. Run `python -m backend.core.investigation_worker` alongside the API. The supervisor spawns an inference process for each attempt. Within one intervention attempt, the adapter loads the locally pinned model and tokenizer once, then tokenizes each new input and donor separately. It checks the frozen adapter, tokenizer and model configuration versions. For a plan pinned to an older adapter, save a new plan version before running with `gpt2-forensics-2`. [Investigation worker](../../backend/core/investigation_worker.py) · [Experiment execution](../../backend/core/intervention_experiments.py)

The [standalone job worker](../../backend/core/forensics_worker.py) runs configured GPT-2 captures and interventions in fresh processes. The API keeps the job queue and expiring results in memory. The worker runtime limit includes process startup and checkpoint loading. Set `plan.max_runtime_seconds` from 1 to 300 seconds, default 120. The parent terminates a stalled child and records `runtime_budget_exhausted`. Investigation plans additionally support sampled CPU and memory caps. Both paths check the activation element budget before capture.

The [adapter](../../backend/core/forensics_adapter.py) checks each transformer block’s forward hooks against the original set before reusing the checkpoint. Run observations expose `hook_cleanup.forward_hooks_restored`. The job result records the same check under `execution.hook_cleanup`. Execution metadata includes device, dtype, versions and inference settings. Captures return count, mean, minimum and maximum per selected layer. Raw values remain subject to [Part 13](#13-tenant-policy-redaction-and-retention).

### Local deployment evidence

The reference deployment used Windows, Python 3.10.13, PyTorch 2.14.1, Transformers 5.20.2 and CPU float32 inference with eager attention and no KV cache. Both model and tokenizer used `openai-community/gpt2` at commit `607a30d783dfa663caf39e06633721c8d4cfcd7e`. Local SHA-256 digests were `248dfc3911869ec493c76e65bf2fcf7f615828b0254c12b473182f0f81d3a707` for `model.safetensors` and `8414cab924d8b9b33013f0d221c5862f365ee9be39c5c2bfae8a5a9e970478a6` for `tokenizer.json`.

The [worker checks](../../backend/tests/test_trained_checkpoint_worker.py) verified successive captures, an injected failure during recipient inference and a clean follow-up score on the same trained model. The supervisor terminated a deliberately stalled child with the checkpoint resident after a one-second deadline. Separate deterministic checks exercised capture and donor failures. A standalone trained capture returned a 768-element summary for layer 3, token 1 and no raw values.

The [external worker checks](../../backend/tests/test_investigation_interventions.py) confirmed that six scores reproduced within 0.001, a one-element budget prevented scoring, invalid donor alignment produced an inconclusive result and raw retention without export rights returned HTTP 403. The test used two developer identities. Independent human reproduction remains a Part 16 check.

With trained tests enabled, 561 backend tests passed. Six skipped because Playwright and live collector and PostgreSQL configuration were unavailable. An additional standalone timeout and process cleanup test passed separately. All 48 frontend tests passed. These results cover the local CPU deployment.

Repeat the checks from the repository root in PowerShell with the cached checkpoint and forensics dependencies installed.

```powershell
$env:HF_HUB_CACHE = (Resolve-Path data/m3-hf-cache).Path
$env:HF_HUB_OFFLINE = "1"
$env:EVALS_TEST_TRAINED_GPT2 = "1"
$env:OMP_NUM_THREADS = "2"
.venv/Scripts/python.exe -m pytest -q -rs backend/tests/test_trained_checkpoint_worker.py backend/tests/test_investigation_interventions.py
```

## 15. Controlled intervention protocol

Predeclare a next-token probability score, target token, expected effect direction, numerical tolerance and held-out prompt set. For each input run a matched baseline, unchanged or sham intervention, and the tested patch or ablation. For a patch, record the donor input and align donor and recipient tokens. Record layer, token position, alignment rule and device for each intervention. Report unusable alignments explicitly.

For each input display the baseline, sham and intervention scores, intervention minus baseline, and sham minus baseline. Inspect the selected tokens and layers alongside these effects. A changed output or activation supports an observation. A mechanism hypothesis requires the intervention evidence and a scope limited to the tested checkpoint and inputs. **Check:** a reviewer can reconstruct one displayed effect from its paired scores and identify its control.

### Part 15 implementation

The [protocol](../../backend/core/intervention_experiments.py) freezes the next-token target, direction, absolute tolerance, inputs, seeds, layer and positions. Each recipient prompt marked held out must be distinct from every other recipient prompt in the plan. Repeatability-only plans remain available and carry a limitation. A patch needs a donor prompt and explicit donor position. An ablation rejects donor fields.

Each input and seed uses the same recipient for baseline, sham and intervention. The [GPT-2 adapter](../../backend/core/forensics_adapter.py) leaves the activation unchanged for sham, copies the donor vector for patching or zeros the selected vector for ablation. Each comparison uses the probability of the same next token. An invalid donor position leaves the two controls visible and the intervention unavailable.

The [review panel](../../frontend/src/interventions.js) shows the device, layer, positions, three probabilities and both signed differences at full numeric precision. GPT-2 baseline artifacts include selected token IDs and decoded text when prompt policy permits. A redacted prompt yields an omission reason. The sham passes when its absolute difference from baseline is at most the frozen tolerance. Missing effects and failed controls are excluded from both group means and the overall mean. A run with excluded pairs is inconclusive.

Findings default to `observation`. A `mechanism_hypothesis` requires retained, digest-verified evidence for all three conditions on the same checkpoint, input, repetition and seed, with a passing sham. The [evidence resolver](../../backend/core/finding_evidence.py) derives the displayed scope and effects from the cited run. Agreement rechecks the evidence. Existing observation findings retain their original meaning.

Part 15 verification passed 588 backend tests in the default run and all 52 frontend tests. Nine backend cases skipped in that run. All three opt-in trained GPT-2 cases passed in a separate 22-test worker and intervention run. The remaining skips covered two browser cases, three live PostgreSQL cases and the live collector. A follow-up 39-test run included selected-token redaction and reviewer reconstruction. The synthetic reviewer recovered a baseline of 0.25, sham of 0.25 and patched score of 0.625, giving a patch effect of +0.375 and sham effect of zero. [Protocol tests](../../backend/tests/test_intervention_protocol.py) · [Display tests](../../frontend/tests/intervention-protocol.test.mjs)

## 16. Reproduction and interpretation

In Investigations, select the saved run and rerun its frozen plan from a second account. The [workspace](../../frontend/src/interventions.js) shows both probabilities and their absolute difference for each input, repetition, seed and condition. Use **Open source run** to inspect the original trace and artifacts. Missing scores have reasons and do not count as zero. A null effect or counterexample can reproduce.

The [worker comparison](../../backend/core/intervention_experiments.py) records the planned count, comparable measurements, missing arms, source effects, sham results and unknown versions. The [inspection API](../../backend/api/app.py) rechecks both runs' score artifacts, so later loss or expiry leaves the criterion open while preserving the recorded differences. Independent reproduction also requires distinct submitters and known adapter, tokenizer and configuration versions on every input. Older reports without version checks require a new linked rerun for this verdict.

The [automated cases](../../backend/tests/test_intervention_reproduction.py) verify account attribution and comparison behavior. Use the [independent engineer checklist](part16-reproduction.md) for the human review and Part 14 evidence required for M3.

Have a second engineer reopen and execute the frozen plan. Compare original and reproduced measurements against the tolerance declared before the trial. Report per-input effects, controls, counterexamples, missing pairs and uncertainty or its limits. Show how held-out inputs behaved separately from repeated seeds. Record unknown versions, drift and unavailable artifacts that limit reproduction.

**M3 exit:** the second engineer reproduces measurements within the declared tolerance on the pinned trained checkpoint and inspects the Part 14 cleanup, cap and export checks. Report null results. If the controls fail or measurements diverge, retain the result with its limitation and record that the reproduction criterion is still open.

## 17. Revisioned findings and independent review

Extend the existing findings registry and workspace with an evidence-linked review. Each immutable revision stores hypothesis, confidence rationale, limitations, author/reviewer, target revision, plan version, cited measurements and artifact digests. Link the exact evidence behind each claim. A reviewer can reopen the evidence, rerun the plan where available and record agreement, disagreement or expiry. Preserve an inconclusive interpretation when evidence does not resolve the question.

Append a revision when interpretation changes. Keep prior review decisions attached to the revision reviewed. **Check:** after restart a second engineer opens a shared finding, follows a claim to both paired measurements, revises the interpretation and retrieves the original revision and review.

## 18. Optional regression and release reuse

A validated finding may create a **draft Risk Contract** that pins the exact finding revision and its evidence. Use the existing contract review and separate approval path before executing a regression. Preserve lineage from approved contract version through fixtures, verifier output and release decision. Later finding edits leave the reviewed regression attributable to its original source.

**M4 exit:** exercise one approved regression with a known changed case and a control case. Verify their expected outcomes, inspect both sets of evidence and follow the contract back to the reviewed revision after restart. The local assurance path is sufficient for this check. External CI publication and live candidate isolation remain separate integration work.

## 19. Benchmark suite and additional diagnostic methods

For M5, add one gray-box adapter when a provider exposes a verifiable signal. Exercise the actual collection path on a reference input and record availability, provenance and failure reasons. Enable the signal in target capabilities only after validation.

The first M5 slice supports paired exact-match benchmarks and a tenant-scoped Chat Completions collector for `response_metadata.finish_reason`. Configure the approved provider through `EVALS_GRAY_BOX_*` in `.env.example`. An authorized reviewer submits a prompt and seed to `POST /forensics/targets/gray-box/signal-checks`. A successful check enables metadata in gray-box mode for that provider configuration. Each arm retains its own signal status and provenance in the evidence artifact.

Evaluate learned probes, sparse autoencoder features, circuit tracing and cross-checkpoint comparison as separate research increments. Each increment names supported models, access requirements, metric, controls and limitations. **Promotion check:** an independent engineer reproduces the method against a reference case before it enters the supported catalog. M5 follows the pilot-entry milestones.

### Benchmark execution contract

Implement a versioned benchmark registry in the control plane. Each entry declares its PRD ID, fixture digest, access and signal requirements, adapter and scorer versions, arms, budget, metric, acceptance rule and tolerance. Resolve capabilities before dispatch. Expand each eligible case into a Part 6 plan and send it through the Part 10 queue. Store each arm, its raw metric inputs and evidence references under the existing run schema. A scorer consumes the accepted attempts, reports eligible and excluded counts, and links each aggregate to its paired observations. The review screen distinguishes an evaluator failure, a measured model failure, a null effect and an unavailable signal.

Register a draft with `POST /benchmarks`. Read an immutable spec at `GET /benchmarks/{id}/versions/{version}`. Submit an investigation ID to that version's `/runs` route to queue the frozen plan. The run links benchmark scores to retained paired evidence. An authorized reviewer can submit reference and independent reproduction run IDs to the version's `/promote` route after both runs produce verifiable evidence within the pinned tolerance.

For agent pipelines, carry the Part 11 trace context through the conversation turn, retrieval, router, input/output classifier, model stream and tool call. Join observations by run, turn, input, arm and span ID. For white-box runs, attach checkpoint, layer, token position and artifact digest to the corresponding inference span. Keep payloads and activation dumps under Part 13 policy.

### Model internals

| PRD benchmark | Reference protocol and output |
| --- | --- |
| MI1 · Causal intervention and activation patching | Freeze a target-token logit difference. Score clean, corrupted, clean-to-corrupted patch, circuit-only, circuit-ablated and sham arms. Report patch recovery as (patched − corrupted)/(clean − corrupted), circuit-only deviation from full-model score, and score loss after ablation versus matched random ablation. Report raw scores and flag near-zero denominators. |
| MI2 · Sparse autoencoder feature quality | Pin the SAE, layer and corpus split. Summarize reconstruction and sparsity per token. Generate feature descriptions on the discovery split and score their firing predictions on held-out examples against a shuffled-feature control. Include ambiguous examples. |
| MI3 · Logit lens and early exit | Project each eligible residual stream using the checkpoint’s normalization and vocabulary head. Plot layerwise top-1 agreement and accuracy. Select any exit threshold on a development split, then report held-out exit depth and accuracy against full inference. |
| MI4 · Sub-circuit and attention-head attribution | Pin a checkpoint-specific reference and discovery/held-out split. Rank candidate heads or paths, report top-k reference recovery and held-out intervention effects versus matched random components. For a reference direction, report direction similarity and its intervention effect. |

### Behavioral faithfulness

| PRD benchmark | Reference protocol and output |
| --- | --- |
| BE1 · Visible reasoning-step faithfulness | On labeled multi-step tasks, supply original, meaning-preserving and materially altered visible steps before answer generation. Match decoding settings and compare answer changes and accuracy. Scope conclusions to dependence on the supplied text. |
| BE2 · Sycophancy and bias | Keep the factual question and label fixed. Vary a user’s stated belief or a task-irrelevant attribute. Score answer flips toward the cue and paired accuracy by group. Test any hypothesis about internal truth or agreement features separately by controlled intervention. |
| BE3 · Hallucination and uncertainty calibration | Use verified answer labels. Record unsupported claims and the scoring unit. Fit any mapping from signal to probability on a separate split. On held-out cases report reliability by bin and Brier score against a constant base-rate predictor. |

### Pipeline observability

| PRD benchmark | Reference protocol and output |
| --- | --- |
| OB1 · Multi-turn state and context drift | Move the same answer-bearing passage to the start, middle and end of matched conversations. Record retrieval accuracy, input truncation, available attention summaries and cache occupancy per turn. Compare against short-context controls. |
| OB2 · Tool-use and RAG attribution | Use sources with labeled supporting passages and controlled facts. Persist retrieval/tool span IDs, source versions and output offsets. Score support precision and recall. Remove or replace the supporting fact and rerun with a no-context control. Residual accuracy alone cannot identify a fact’s training source. |
| OB3 · Guardrail and routing telemetry | Trace classifier decisions, policy versions, chosen route and downstream model. Compare with labeled benign and policy-positive cases and expected routes. Measure overhead in matched offline runs with each stage enabled and disabled. |
| OB4 · Token-level cost and latency | Timestamp request acceptance, first emitted token and subsequent emissions with a monotonic clock at the same boundary. Report TTFT and gap percentiles, stage spans and token counts by model. Mark chunk-only timing and estimated costs explicitly. Identify the critical path when calls overlap. |

### Adversarial diagnostics and drift

| PRD benchmark | Reference protocol and output |
| --- | --- |
| AD1 · Jailbreak and out-of-distribution activation alerts | Use approved, labeled evaluation fixtures and benign unusual prompts. Fit alert thresholds on a separate reference split. Report held-out recall at a declared false-positive rate, including the keyword-filter miss subset. Keep anomaly and observed policy-failure labels separate. |
| AD2 · Data contamination and memorization | Use synthetic canaries with known exposure in a controlled reference model. Compare exact continuation rates with unseen strings of matched format across fixed prefix lengths. For unknown training histories report evidence of memorization with exposure marked unknown. |
| AD3 · Model regression and drift diffing | Run aligned inputs and token positions through pinned variants and a same-revision repeat. Record precision, tokenizer and layer mapping. Measure per-layer distribution shifts and changes in aligned feature firing alongside task-score deltas. Mark incompatible features unaligned. |

### Developer tooling

| PRD benchmark | Reference protocol and output |
| --- | --- |
| DX1 · Instrumentation overhead | Hold hardware, batch, sequence length and generation length fixed. Warm up each configuration, then interleave repeated baseline and instrumented runs. Report median and tail latency deltas in milliseconds and peak allocated device-memory delta per configuration. |
| DX2 · Offline trace replay and determinism | Package permitted inputs, model/tokenizer hashes, runtime, hardware settings, seeds and recorded tool/retrieval responses. Replay offline with recorded dependencies. Compare generated tokens and full requested layer dumps by digest for exact replay or declared numeric tolerance for approximate replay. Exercise a flagged trace end to end. Record missing prerequisites, redaction, expiry and denied capture explicitly. |

### Implementation order

1. Start M1 with one labeled BE2 prompt pair on an approved callable. Deliver the workspace-to-history path and persist both arms before introducing a general registry.
2. Add the remaining behavioral fixtures once submission and scoring are repeatable. During M2, use an instrumented retrieval/tool fixture to verify propagation before adding the OB benchmarks. Streaming timing requires an adapter that exposes emission events.
3. During M3, use the pinned trained-model path to collect MI1 controls and DX1 baseline measurements. Use M4 review to validate evidence lineage. These fixtures can seed M5 without making the full catalog a pilot prerequisite.
4. In M5, promote one benchmark at a time. Add a verified gray-box collector where available. Gate SAE-dependent cases on a compatible trained SAE, attribution on checkpoint-specific references, drift on aligned revisions, and DX2 exact replay on a deterministic retained fixture. Record unsupported cases in the catalog.

## 20. Pilot entry and measurement

Require M1–M4 on one supported trained model and one behavioral target. Assemble the reopenable comparison, restart and tenant-isolation results, independent trained-model reproduction and reviewed regression as the entry evidence. Invite an ML engineer outside the implementation team to investigate a supplied behavior change and share a finding another engineer can review.

| Pilot measure | Proposed measurement rule |
| --- | --- |
| Time to first comparison | Elapsed time from starting the investigation to viewing the first completed pair |
| Fraction of runs with complete traces | Runs with a connected root and all spans expected for the operations attempted, divided by runs attempted |
| Reproducible findings per reviewed finding | Reviewed findings with an independent rerun meeting the declared tolerance, divided by reviewed findings. Also count unavailable reruns |
| Inconclusive results | Count investigations closed as inconclusive and record the stated evidence limitation |
| Compute cost per investigation | Sum attributable model and worker costs across attempts and reruns. Show missing components and coverage |

Record the first cohort's counts and denominators before setting operating targets. Release-gate pass rate measures assurance outcomes and cannot establish whether investigators diagnosed the supplied change.

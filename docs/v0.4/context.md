# EVALS v0.4 | 20-part execution guide

[Product requirements](../../EVALS_PRD_v0.4.md) · [Decisions](../../tasks/plan.md) · [Task status](../../tasks/todo.md) · [Baseline audit](implementation-audit.md) · [Pilot kit](../v0.3/pilot-kit.md)

## How to work through this guide

Start from upstream 7ab3796 or its verified descendant. The sequence below is the delivery order. Dependencies name the inputs required for each part. Complete the preceding phase gate before advancing. Keep the application usable between increments. Each part has two separately testable tasks in the [checklist](../../tasks/todo.md). Begin with a failing contract test or a recorded baseline, then implement the smallest change that satisfies it.

Paths beginning with core refer to backend/core. A UI change includes an integration test against the serialized server payload. A persisted change includes legacy reads, restart and tenant tests. Every part ends with its linked acceptance case. Attach a result, environment, revision and evidence location to the checklist. Mark skipped prerequisites as pending. Keep private inputs and credentials out of Git.

## Reading map

- [Architecture and routes](architecture.md) and [model configuration](model-registry.md) define runtime behavior.
- [Explorer](model-explorer.md), [experimental protocol](experiment-protocols.md) and [statistics](statistical-validation.md) define what an investigator sees and can conclude.
- [Benchmark coverage](benchmark-collectors.md), [evidence and replay](evidence-and-replay.md) and [acceptance](acceptance-tests.md) define what the release can claim.

## Part index

| Part | Requires | Verification |
|---|---|---|
| [01 · Baseline and reproducible setup](#part-01) | — | [A01](acceptance-tests.md#a01) |
| [02 · Benchmark execution and promotion](#part-02) | 01 | [A02](acceptance-tests.md#a02) |
| [03 · Evidence classification](#part-03) | 01 | [A03](acceptance-tests.md#a03) |
| [04 · Correct bundle export](#part-04) | 03 | [A04](acceptance-tests.md#a04) |
| [05 · Statistical validity](#part-05) | 01 | [A05](acceptance-tests.md#a05) |
| [06 · Approved runtime registry](#part-06) | 02, 03 | [A06](acceptance-tests.md#a06) |
| [07 · Trained Qwen reference](#part-07) | 06 | [A07](acceptance-tests.md#a07) |
| [08 · Device selection and budgets](#part-08) | 06, 07 | [A08](acceptance-tests.md#a08) |
| [09 · Durable diagnostic execution](#part-09) | 03, 05, 08 | [A09](acceptance-tests.md#a09) |
| [10 · Frozen diagnostic plans](#part-10) | 04, 09 | [A10](acceptance-tests.md#a10) |
| [11 · Architecture and tokens](#part-11) | 06, 10 | [A11](acceptance-tests.md#a11) |
| [12 · Layer and residual inspection](#part-12) | 11 | [A12](acceptance-tests.md#a12) |
| [13 · Prediction evolution](#part-13) | 10, 12 | [A13](acceptance-tests.md#a13) |
| [14 · Attention and MLP inspection](#part-14) | 08, 12 | [A14](acceptance-tests.md#a14) |
| [15 · Heatmap to follow-up](#part-15) | 05, 11, 12, 13, 14 | [A15](acceptance-tests.md#a15) |
| [16 · Dataset and template workflow](#part-16) | 10, 15 | [A16](acceptance-tests.md#a16) |
| [17 · Controlled validation](#part-17) | 05, 15, 16 | [A17](acceptance-tests.md#a17) |
| [18 · Live benchmark collectors](#part-18) | 02, 13, 17 | [A18](acceptance-tests.md#a18) |
| [19 · Findings and linked replay](#part-19) | 04, 17, 18 | [A19](acceptance-tests.md#a19) |
| [20 · Release investigation](#part-20) | 19 | [A20](acceptance-tests.md#a20) |

## Phase 1 · Correctness and scientific integrity

<a id="part-01"></a>
### 01 · Baseline and reproducible setup

**Prerequisites** —

**Implementation area** backend/tests, frontend/tests, shared/tests

**Contract** [implementation-audit](implementation-audit.md)

1. Record the source SHA, dependency versions, checkpoint digests and enabled services. Inventory existing plans, promotions and evidence formats in a disposable fixture.
2. Run the complete baseline with trained GPT-2, browser, PostgreSQL and collector enabled. Save counts, skip reasons and environment details, then run the synthetic suite separately.

**Verify [A01](acceptance-tests.md#a01)** — Reproduce the 756 baseline cases or explain every difference against the audit. Preserve a legacy behavioral and intervention run for compatibility tests.

<a id="part-02"></a>
### 02 · Benchmark execution and promotion

**Prerequisites** 01

**Implementation area** core/benchmarks.py, API promotion route, investigation worker

**Contract** [benchmark-collectors](benchmark-collectors.md)

1. Turn the arithmetic-as-MI1 reproduction into a failing regression test. Bind each protocol version to one collector, measurement schema, scorer and evidence validator.
2. Validate access and inputs before dispatch. Recheck both runs, controls, digests, provenance and tolerance at promotion. Preserve legacy records with an explicit verification state.

**Verify [A02](acceptance-tests.md#a02)** — Reject the mismatched registration or execution and also reject a legacy mismatched promotion. Independently repeated BE2 remains eligible even for a measured model failure.

<a id="part-03"></a>
### 03 · Evidence classification

**Prerequisites** 01

**Implementation area** core/finding_evidence.py, core/pilot.py, Explorer labels

**Contract** [evidence-and-replay](evidence-and-replay.md)

1. Define one server-side evidence assessment for a claim and its retained sources. Include the level, reasons, coverage and missing records.
2. Use it for API responses, UI labels, exports and review. Recheck availability on read and preserve the original decision history.

**Verify [A03](acceptance-tests.md#a03)** — A behavioral outcome never implies intervention. Missing sham, changed checkpoint or expired evidence blocks a new mechanism claim in every surface.

<a id="part-04"></a>
### 04 · Correct bundle export

**Prerequisites** 03

**Implementation area** API bundle route, core/bundles.py, storage readers

**Contract** [evidence-and-replay](evidence-and-replay.md)

1. Add a completed-run fixture with two plan versions. Resolve the selected run, nested target snapshot, actual frozen plan, traces and manifests using tenant-scoped readers.
2. Generate a consistent JSON manifest and ZIP. Add offline integrity verification, explicit missing-file reasons and separate replay eligibility. Never execute supplied archive code.

**Verify [A04](acceptance-tests.md#a04)** — Unpack a real completed bundle and match its identity, revision, plan digest and score artifacts to source. Reject tampering and unauthorized export.

<a id="part-05"></a>
### 05 · Statistical validity

**Prerequisites** 01

**Implementation area** core/forensics_scoring.py, core/forensics_adapter.py

**Contract** [statistical-validation](statistical-validation.md)

1. Split exploratory ranking from validation summaries. Preserve per-arm values and assign independent group IDs before scoring.
2. Aggregate repetitions within input and inputs within group. Implement matched exclusions, deterministic group resampling and explicit unavailable intervals.

**Verify [A05](acceptance-tests.md#a05)** — One prompt with 24 cells yields one independent unit and no interval. Repeating a seed cannot narrow uncertainty. Test negative, null and unstable restoration.

**Phase 1 gate** — The arithmetic MI1 case fails closed, exports are faithful and one input cannot produce a population interval.

## Phase 2 · Unified models and execution

<a id="part-06"></a>
### 06 · Approved runtime registry

**Prerequisites** 02, 03

**Implementation area** core/model_registry.py, configured_forensics, worker configuration

**Contract** [model-registry](model-registry.md)

1. Map legacy environment targets into a shared registry. Validate operator entries and resolve architecture-specific hooks from local configuration.
2. Expose verified capabilities and reasons through the target API. Compare API and worker fingerprints before loading weights and recheck rights at execution.

**Verify [A06](acceptance-tests.md#a06)** — Legacy GPT-2 still works. A second configured model appears only for authorized tenants. Unsupported adapters and stale tokenizer revisions fail before inference.

<a id="part-07"></a>
### 07 · Trained Qwen reference

**Prerequisites** 06

**Implementation area** core/forensics_adapter.py, core/intervention_experiments.py

**Contract** [model-registry](model-registry.md)

1. Stage the pinned Qwen snapshot in an approved local cache. Verify tokenizer boundaries and prompt lengths on CPU. Remove GPT-2-only identity and cleanup branches from the shared path.
2. Exercise a paired comparison, capture, sham, residual patch, ablation and multi-token scoring on both trained checkpoints. Include a forced hook failure and a clean subsequent inference.

**Verify [A07](acceptance-tests.md#a07)** — Record per-model scores, tensor shapes and cleanup. Compare against direct inference without assuming equal token IDs, layer numbers or effects between models.

<a id="part-08"></a>
### 08 · Device selection and budgets

**Prerequisites** 06, 07

**Implementation area** core/investigation_worker.py, model registry, target selector

**Contract** [model-registry](model-registry.md)

1. Estimate forward passes, selected activation elements and memory before dispatch. Reject impossible selections and show the limiting resource.
2. Keep CPU float32 as default. Introduce explicit CUDA profiles only after a device probe and matched execution. Enforce worker deadlines, memory and cleanup.

**Verify [A08](acceptance-tests.md#a08)** — Run boundary and over-limit cases. Timeout and unavailable GPU leave explicit outcomes. No silent device changes or leaked hooks after failure.

<a id="part-09"></a>
### 09 · Durable diagnostic execution

**Prerequisites** 03, 05, 08

**Implementation area** API sweep route, core/investigation_worker.py, core/storage.py, trace validation

**Contract** [architecture](architecture.md)

1. Introduce the minimal versioned sweep plan and cell locator. Queue a one-cell residual sweep through an external worker and expose progress in run history.
2. Expand to bounded grids with incremental artifacts, attempt fencing, cancellation and linked retries. Migrate the Explorer caller with the route. Reconcile stranded standalone jobs.

**Verify [A09](acceptance-tests.md#a09)** — Restart API and kill a worker mid-grid. Completed cells remain readable, missing cells stay missing, duplicate submissions share a run and a deliberate retry links a new run.

<a id="part-10"></a>
### 10 · Frozen diagnostic plans

**Prerequisites** 04, 09

**Implementation area** core/intervention_experiments.py, core/investigations.py, client plan forms

**Contract** [experiment-protocols](experiment-protocols.md)

1. Expand the minimal plan with inspection, validation, multi-token metrics, explicit token mapping, controls and component selection. Preserve old serialized defaults.
2. Carry the metric and units through worker evaluation, storage, result rendering, comparison and citations. Add round-trip fixtures for old and new plans.

**Verify [A10](acceptance-tests.md#a10)** — Compare multi-token scores with a direct teacher-forced calculation. Reject incompatible foil tokenization and show immutable revisions after plan edits.

**Phase 2 gate** — Two pinned models execute through the worker. Restart, resource and old-plan checks pass.

## Phase 3 · Interactive Model Explorer

<a id="part-11"></a>
### 11 · Architecture and tokens

**Prerequisites** 06, 10

**Implementation area** target API, adapter token selection, frontend/src/explorer.js

**Contract** [model-explorer](model-explorer.md)

1. Populate the architecture panel from the resolved target. Capture token IDs, display text and positions on both sides subject to redaction.
2. Render selectable aligned rows with explicit differences, special tokens and unsupported positions. Freeze human corrections into the next plan.

**Verify [A11](acceptance-tests.md#a11)** — Inspect both models with leading spaces and different token counts. No fabricated architecture values or inferred alignment across ambiguous spans.

<a id="part-12"></a>
### 12 · Layer and residual inspection

**Prerequisites** 11

**Implementation area** core/forensics.py, frontend/src/explorer.js, explorer_dom.js

**Contract** [model-explorer](model-explorer.md)

1. Normalize legacy layer dictionaries and new position-specific summaries at a single client boundary. Test the backend payload directly.
2. Render residual statistics per layer and selected token, with element counts, units and linked evidence. Use aggregate-only display when raw export is denied.

**Verify [A12](acceptance-tests.md#a12)** — A legacy 768-element capture displays the correct count. Missing values remain unavailable. Selecting another run clears the previous values.

<a id="part-13"></a>
### 13 · Prediction evolution

**Prerequisites** 10, 12

**Implementation area** core/drift.py, adapter projection hooks, Explorer prediction panel

**Contract** [model-explorer](model-explorer.md)

1. Project recorded residuals through the checkpoint’s final normalization and output head in the worker. Limit selected positions and top-k output.
2. Publish candidate probabilities, ranks, entropy and top predictions by layer. Compare the final projection with direct logits and flag incompatible projections.

**Verify [A13](acceptance-tests.md#a13)** — Both checkpoints show trajectories derived from live inference. Final top prediction and candidate probabilities match within frozen tolerance. No early-exit claim.

<a id="part-14"></a>
### 14 · Attention and MLP inspection

**Prerequisites** 08, 12

**Implementation area** adapter component hooks, capture serializer, Explorer component views

**Contract** [model-explorer](model-explorer.md)

1. Collect bounded attention rows and MLP activation summaries at approved sites. Record module identity, shape, normalization and token masks.
2. Render per-head token attention and selected MLP summaries with separate controls for whole-module interventions. Hide raw values without current authorization.

**Verify [A14](acceptance-tests.md#a14)** — Validate causal masking, row sums, dimensions, memory caps and hook teardown. Missing attention support has a reason. The view cannot assert head causality.

<a id="part-15"></a>
### 15 · Heatmap to follow-up

**Prerequisites** 05, 11, 12, 13, 14

**Implementation area** frontend/src/app.js, explorer_dom.js, investigation links

**Contract** [model-explorer](model-explorer.md)

1. Render saved cells from run artifacts with signed scales, exact values, control status and ranked alternatives. Restore selection after reload.
2. Make a cell keyboard-selectable and create a linked validation draft with fixed checkpoint, component, token role, source digest and metric. Require separate validation inputs before dispatch.

**Verify [A15](acceptance-tests.md#a15)** — Reopen a heatmap in a second session and verify the draft cites the same cell. Missing or expired cells cannot initiate a supported claim.

**Phase 3 gate** — A real browser reopens a trained heatmap and creates a linked validation draft.

## Phase 4 · Controlled experiments and review

<a id="part-16"></a>
### 16 · Dataset and template workflow

**Prerequisites** 10, 15

**Implementation area** core/datasets.py, template routes, experiment forms

**Contract** [experiment-protocols](experiment-protocols.md)

1. Expose versioned datasets, split filters, template selection and sample previews. Require stable group IDs and record deterministic sampling.
2. Resolve template parameters and sampled IDs into immutable plans. Check overlap, missing labels, incompatible tokenization and access at submission.

**Verify [A16](acceptance-tests.md#a16)** — Changing a template leaves earlier runs unchanged. Reopening restores the sample. Reject a paraphrase group reused across discovery and validation.

<a id="part-17"></a>
### 17 · Controlled validation

**Prerequisites** 05, 15, 16

**Implementation area** worker intervention collector, result summaries, finding validation

**Contract** [statistical-validation](statistical-validation.md)

1. Run clean, changed, sham, selected patch and matched random controls on the untouched split. Resolve token roles per example and record exclusions.
2. Show group effects, intervals where justified, counterexamples and sensitivity runs separately. Require traceable matched evidence for any mechanism interpretation.

**Verify [A17](acceptance-tests.md#a17)** — Reference fixtures exercise successful, null, reversed, failed-control and near-zero-gap outcomes. No rediscovery on held-out data or unsupported certainty.

<a id="part-18"></a>
### 18 · Live benchmark collectors

**Prerequisites** 02, 13, 17

**Implementation area** core/benchmarks.py, reference metrics, worker dispatch

**Contract** [benchmark-collectors](benchmark-collectors.md)

1. Deliver four separate collector increments in order — BE2 cue pairs, MI1 restoration, MI3 prediction trajectories and DX1 overhead. Use frozen fixtures and raw source references.
2. Expose measured outcomes, evaluator validity, coverage and support status separately. Preserve all 16 reference checks and regression-test cross-method rejection.

**Verify [A18](acceptance-tests.md#a18)** — Each live aggregate recomputes from retained evidence. Partial MI1 and MI3 cannot promote their full protocols. Missing GPU memory stays unavailable.

<a id="part-19"></a>
### 19 · Findings and linked replay

**Prerequisites** 04, 17, 18

**Implementation area** core/finding_evidence.py, core/bundles.py, review workspace

**Contract** [evidence-and-replay](evidence-and-replay.md)

1. Cite selected cell and validation arms with exact plan, versions, locators and digests. Attach limitations and separate the discovery result from the conclusion.
2. Add authorized linked reruns and comparison reports. Export a verified bundle and reopen the source revision through the regression flow. Record reviewer decisions independently.

**Verify [A19](acceptance-tests.md#a19)** — A second identity can compare all matched scores and register disagreement. Missing evidence blocks new approval. Edited drafts preserve the original review.

<a id="part-20"></a>
### 20 · Release investigation

**Prerequisites** 19

**Implementation area** full stack, reference fixtures, reviewer worksheet

**Contract** [acceptance-tests](acceptance-tests.md)

1. Run the browser investigation twice, once per trained model, using the CPU profile and separate plans. Record capability gaps and measured outcomes.
2. Rehearse restart, expiry, rollback and review. Run mandatory suites and assemble the release evidence table. Track the v0.3 pilot decision separately.

**Verify [A20](acceptance-tests.md#a20)** — All mandatory cases pass on their declared profiles. Independent sign-off is attached or release remains pending. Publish no unsupported combinations.

**Phase 4 gate** — Two trained investigations, four scoped collectors and a reviewable evidence package satisfy the release decision.

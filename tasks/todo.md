# v0.4 delivery checklist

[Decision record](plan.md) · [Execution guide](../docs/v0.4/context.md) · [Acceptance](../docs/v0.4/acceptance-tests.md)

All items start open. A baseline observation is separate from acceptance on the implementation branch. Check task A after its focused check, task B after its integration check, and the gate after recording the full phase result. Append evidence using the record format below.

## Phase 1 · Correctness and scientific integrity

### [01 · Baseline and reproducible setup](../docs/v0.4/context.md#part-01)

- [ ] 01A — Record the source SHA, dependency versions, checkpoint digests and enabled services. Inventory existing plans, promotions and evidence formats in a disposable fixture.
- [ ] 01B — Run the complete baseline with trained GPT-2, browser, PostgreSQL and collector enabled. Save counts, skip reasons and environment details, then run the synthetic suite separately. Verify [A01](../docs/v0.4/acceptance-tests.md#a01).

### [02 · Benchmark execution and promotion](../docs/v0.4/context.md#part-02)

- [ ] 02A — Turn the arithmetic-as-MI1 reproduction into a failing regression test. Bind each protocol version to one collector, measurement schema, scorer and evidence validator.
- [ ] 02B — Validate access and inputs before dispatch. Recheck both runs, controls, digests, provenance and tolerance at promotion. Preserve legacy records with an explicit verification state. Verify [A02](../docs/v0.4/acceptance-tests.md#a02).

### [03 · Evidence classification](../docs/v0.4/context.md#part-03)

- [ ] 03A — Define one server-side evidence assessment for a claim and its retained sources. Include the level, reasons, coverage and missing records.
- [ ] 03B — Use it for API responses, UI labels, exports and review. Recheck availability on read and preserve the original decision history. Verify [A03](../docs/v0.4/acceptance-tests.md#a03).

### [04 · Correct bundle export](../docs/v0.4/context.md#part-04)

- [ ] 04A — Add a completed-run fixture with two plan versions. Resolve the selected run, nested target snapshot, actual frozen plan, traces and manifests using tenant-scoped readers.
- [ ] 04B — Generate a consistent JSON manifest and ZIP. Add offline integrity verification, explicit missing-file reasons and separate replay eligibility. Never execute supplied archive code. Verify [A04](../docs/v0.4/acceptance-tests.md#a04).

### [05 · Statistical validity](../docs/v0.4/context.md#part-05)

- [ ] 05A — Split exploratory ranking from validation summaries. Preserve per-arm values and assign independent group IDs before scoring.
- [ ] 05B — Aggregate repetitions within input and inputs within group. Implement matched exclusions, deterministic group resampling and explicit unavailable intervals. Verify [A05](../docs/v0.4/acceptance-tests.md#a05).

- [ ] **Gate 1** — The arithmetic MI1 case fails closed, exports are faithful and one input cannot produce a population interval.

## Phase 2 · Unified models and execution

### [06 · Approved runtime registry](../docs/v0.4/context.md#part-06)

- [ ] 06A — Map legacy environment targets into a shared registry. Validate operator entries and resolve architecture-specific hooks from local configuration.
- [ ] 06B — Expose verified capabilities and reasons through the target API. Compare API and worker fingerprints before loading weights and recheck rights at execution. Verify [A06](../docs/v0.4/acceptance-tests.md#a06).

### [07 · Trained Qwen reference](../docs/v0.4/context.md#part-07)

- [ ] 07A — Stage the pinned Qwen snapshot in an approved local cache. Verify tokenizer boundaries and prompt lengths on CPU. Remove GPT-2-only identity and cleanup branches from the shared path.
- [ ] 07B — Exercise a paired comparison, capture, sham, residual patch, ablation and multi-token scoring on both trained checkpoints. Include a forced hook failure and a clean subsequent inference. Verify [A07](../docs/v0.4/acceptance-tests.md#a07).

### [08 · Device selection and budgets](../docs/v0.4/context.md#part-08)

- [ ] 08A — Estimate forward passes, selected activation elements and memory before dispatch. Reject impossible selections and show the limiting resource.
- [ ] 08B — Keep CPU float32 as default. Introduce explicit CUDA profiles only after a device probe and matched execution. Enforce worker deadlines, memory and cleanup. Verify [A08](../docs/v0.4/acceptance-tests.md#a08).

### [09 · Durable diagnostic execution](../docs/v0.4/context.md#part-09)

- [ ] 09A — Introduce the minimal versioned sweep plan and cell locator. Queue a one-cell residual sweep through an external worker and expose progress in run history.
- [ ] 09B — Expand to bounded grids with incremental artifacts, attempt fencing, cancellation and linked retries. Migrate the Explorer caller with the route. Reconcile stranded standalone jobs. Verify [A09](../docs/v0.4/acceptance-tests.md#a09).

### [10 · Frozen diagnostic plans](../docs/v0.4/context.md#part-10)

- [ ] 10A — Expand the minimal plan with inspection, validation, multi-token metrics, explicit token mapping, controls and component selection. Preserve old serialized defaults.
- [ ] 10B — Carry the metric and units through worker evaluation, storage, result rendering, comparison and citations. Add round-trip fixtures for old and new plans. Verify [A10](../docs/v0.4/acceptance-tests.md#a10).

- [ ] **Gate 2** — Two pinned models execute through the worker. Restart, resource and old-plan checks pass.

## Phase 3 · Interactive Model Explorer

### [11 · Architecture and tokens](../docs/v0.4/context.md#part-11)

- [ ] 11A — Populate the architecture panel from the resolved target. Capture token IDs, display text and positions on both sides subject to redaction.
- [ ] 11B — Render selectable aligned rows with explicit differences, special tokens and unsupported positions. Freeze human corrections into the next plan. Verify [A11](../docs/v0.4/acceptance-tests.md#a11).

### [12 · Layer and residual inspection](../docs/v0.4/context.md#part-12)

- [ ] 12A — Normalize legacy layer dictionaries and new position-specific summaries at a single client boundary. Test the backend payload directly.
- [ ] 12B — Render residual statistics per layer and selected token, with element counts, units and linked evidence. Use aggregate-only display when raw export is denied. Verify [A12](../docs/v0.4/acceptance-tests.md#a12).

### [13 · Prediction evolution](../docs/v0.4/context.md#part-13)

- [ ] 13A — Project recorded residuals through the checkpoint’s final normalization and output head in the worker. Limit selected positions and top-k output.
- [ ] 13B — Publish candidate probabilities, ranks, entropy and top predictions by layer. Compare the final projection with direct logits and flag incompatible projections. Verify [A13](../docs/v0.4/acceptance-tests.md#a13).

### [14 · Attention and MLP inspection](../docs/v0.4/context.md#part-14)

- [ ] 14A — Collect bounded attention rows and MLP activation summaries at approved sites. Record module identity, shape, normalization and token masks.
- [ ] 14B — Render per-head token attention and selected MLP summaries with separate controls for whole-module interventions. Hide raw values without current authorization. Verify [A14](../docs/v0.4/acceptance-tests.md#a14).

### [15 · Heatmap to follow-up](../docs/v0.4/context.md#part-15)

- [ ] 15A — Render saved cells from run artifacts with signed scales, exact values, control status and ranked alternatives. Restore selection after reload.
- [ ] 15B — Make a cell keyboard-selectable and create a linked validation draft with fixed checkpoint, component, token role, source digest and metric. Require separate validation inputs before dispatch. Verify [A15](../docs/v0.4/acceptance-tests.md#a15).

- [ ] **Gate 3** — A real browser reopens a trained heatmap and creates a linked validation draft.

## Phase 4 · Controlled experiments and review

### [16 · Dataset and template workflow](../docs/v0.4/context.md#part-16)

- [ ] 16A — Expose versioned datasets, split filters, template selection and sample previews. Require stable group IDs and record deterministic sampling.
- [ ] 16B — Resolve template parameters and sampled IDs into immutable plans. Check overlap, missing labels, incompatible tokenization and access at submission. Verify [A16](../docs/v0.4/acceptance-tests.md#a16).

### [17 · Controlled validation](../docs/v0.4/context.md#part-17)

- [ ] 17A — Run clean, changed, sham, selected patch and matched random controls on the untouched split. Resolve token roles per example and record exclusions.
- [ ] 17B — Show group effects, intervals where justified, counterexamples and sensitivity runs separately. Require traceable matched evidence for any mechanism interpretation. Verify [A17](../docs/v0.4/acceptance-tests.md#a17).

### [18 · Live benchmark collectors](../docs/v0.4/context.md#part-18)

- [ ] 18A — Deliver four separate collector increments in order — BE2 cue pairs, MI1 restoration, MI3 prediction trajectories and DX1 overhead. Use frozen fixtures and raw source references.
- [ ] 18B — Expose measured outcomes, evaluator validity, coverage and support status separately. Preserve all 16 reference checks and regression-test cross-method rejection. Verify [A18](../docs/v0.4/acceptance-tests.md#a18).

### [19 · Findings and linked replay](../docs/v0.4/context.md#part-19)

- [ ] 19A — Cite selected cell and validation arms with exact plan, versions, locators and digests. Attach limitations and separate the discovery result from the conclusion.
- [ ] 19B — Add authorized linked reruns and comparison reports. Export a verified bundle and reopen the source revision through the regression flow. Record reviewer decisions independently. Verify [A19](../docs/v0.4/acceptance-tests.md#a19).

### [20 · Release investigation](../docs/v0.4/context.md#part-20)

- [ ] 20A — Run the browser investigation twice, once per trained model, using the CPU profile and separate plans. Record capability gaps and measured outcomes.
- [ ] 20B — Rehearse restart, expiry, rollback and review. Run mandatory suites and assemble the release evidence table. Track the v0.3 pilot decision separately. Verify [A20](../docs/v0.4/acceptance-tests.md#a20).

- [ ] **Gate 4** — Two trained investigations, four scoped collectors and a reviewable evidence package satisfy the release decision.

## Evidence log

| Task | Commit and profile | Check and actual result | Evidence reference | Reviewer or remaining limitation |
|---|---|---|---|---|
| Baseline | 7ab3796 · CPU | Historical audit only | [Audit](../docs/v0.4/implementation-audit.md) | Implementation acceptance pending |

## Parallel pilot

- [ ] Collect M1–M4 entry evidence and independent Part 16 decision.
- [ ] Observe the outside engineer, capture a review and reconcile the [cohort worksheet](../docs/v0.3/pilot-kit.md).

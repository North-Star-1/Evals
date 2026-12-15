# v0.4 delivery checklist

[Decision record](plan.md) · [Execution guide](../docs/v0.4/context.md) · [Acceptance](../docs/v0.4/acceptance-tests.md)

All items start open. A baseline observation is separate from acceptance on the implementation branch. Check task A after its focused check, task B after its integration check, and the gate after recording the full phase result. Append evidence using the record format below.

## Phase 1 · Correctness and scientific integrity

### [01 · Baseline and reproducible setup](../docs/v0.4/context.md#part-01)

- [x] 01A — Record the source SHA, dependency versions, checkpoint digests and enabled services. Inventory existing plans, promotions and evidence formats in a disposable fixture.
- [x] 01B — Run the complete baseline with trained GPT-2, browser, PostgreSQL and collector enabled. Save counts, skip reasons and environment details, then run the synthetic suite separately. Verify [A01](../docs/v0.4/acceptance-tests.md#a01).

### [02 · Benchmark execution and promotion](../docs/v0.4/context.md#part-02)

- [x] 02A — Turn the arithmetic-as-MI1 reproduction into a failing regression test. Bind each protocol version to one collector, measurement schema, scorer and evidence validator.
- [x] 02B — Validate access and inputs before dispatch. Recheck both runs, controls, digests, provenance and tolerance at promotion. Preserve legacy records with an explicit verification state. Verify [A02](../docs/v0.4/acceptance-tests.md#a02).

### [03 · Evidence classification](../docs/v0.4/context.md#part-03)

- [x] 03A — Define one server-side evidence assessment for a claim and its retained sources. Include the level, reasons, coverage and missing records.
- [x] 03B — Use it for API responses, UI labels, exports and review. Recheck availability on read and preserve the original decision history. Verify [A03](../docs/v0.4/acceptance-tests.md#a03).

### [04 · Correct bundle export](../docs/v0.4/context.md#part-04)

- [x] 04A — Add a completed-run fixture with two plan versions. Resolve the selected run, nested target snapshot, actual frozen plan, traces and manifests using tenant-scoped readers.
- [x] 04B — Generate a consistent JSON manifest and ZIP. Add offline integrity verification, explicit missing-file reasons and separate replay eligibility. Never execute supplied archive code. Verify [A04](../docs/v0.4/acceptance-tests.md#a04).

### [05 · Statistical validity](../docs/v0.4/context.md#part-05)

- [x] 05A — Split exploratory ranking from validation summaries. Preserve per-arm values and assign independent group IDs before scoring.
- [x] 05B — Aggregate repetitions within input and inputs within group. Implement matched exclusions, deterministic group resampling and explicit unavailable intervals. Verify [A05](../docs/v0.4/acceptance-tests.md#a05).

- [x] **Gate 1** — The arithmetic MI1 case fails closed, exports are faithful and one input cannot produce a population interval.

## Phase 2 · Unified models and execution

### [06 · Approved runtime registry](../docs/v0.4/context.md#part-06)

- [x] 06A — Map legacy environment targets into a shared registry. Validate operator entries and resolve architecture-specific hooks from local configuration.
- [x] 06B — Expose verified capabilities and reasons through the target API. Compare API and worker fingerprints before loading weights and recheck rights at execution. Verify [A06](../docs/v0.4/acceptance-tests.md#a06).

### [07 · Trained Qwen reference](../docs/v0.4/context.md#part-07)

- [x] 07A — Stage the pinned Qwen snapshot in an approved local cache. Verify tokenizer boundaries and prompt lengths on CPU. Remove GPT-2-only identity and cleanup branches from the shared path.
- [x] 07B — Exercise a paired comparison, capture, sham, residual patch, ablation and multi-token scoring on both trained checkpoints. Include a forced hook failure and a clean subsequent inference. Verify [A07](../docs/v0.4/acceptance-tests.md#a07).

### [08 · Device selection and budgets](../docs/v0.4/context.md#part-08)

- [x] 08A — Estimate forward passes, selected activation elements and memory before dispatch. Reject impossible selections and show the limiting resource.
- [x] 08B — Keep CPU float32 as default. Introduce explicit CUDA profiles only after a device probe and matched execution. Enforce worker deadlines, memory and cleanup. Verify [A08](../docs/v0.4/acceptance-tests.md#a08).

### [09 · Durable diagnostic execution](../docs/v0.4/context.md#part-09)

- [x] 09A — Introduce the minimal versioned sweep plan and cell locator. Queue a one-cell residual sweep through an external worker and expose progress in run history.
- [x] 09B — Expand to bounded grids with incremental artifacts, attempt fencing, cancellation and linked retries. Migrate the Explorer caller with the route. Reconcile stranded standalone jobs. Verify [A09](../docs/v0.4/acceptance-tests.md#a09).

### [10 · Frozen diagnostic plans](../docs/v0.4/context.md#part-10)

- [x] 10A — Expand the minimal plan with inspection, validation, multi-token metrics, explicit token mapping, controls and component selection. Preserve old serialized defaults.
- [x] 10B — Carry the metric and units through worker evaluation, storage, result rendering, comparison and citations. Add round-trip fixtures for old and new plans. Verify [A10](../docs/v0.4/acceptance-tests.md#a10).

- [x] **Gate 2** — Two pinned models execute through the worker. Restart, resource and old-plan checks pass.

## Phase 3 · Interactive Model Explorer

### [11 · Architecture and tokens](../docs/v0.4/context.md#part-11)

- [x] 11A — Populate the architecture panel from the resolved target. Capture token IDs, display text and positions on both sides subject to redaction.
- [x] 11B — Render selectable aligned rows with explicit differences, special tokens and unsupported positions. Freeze human corrections into the next plan. Verify [A11](../docs/v0.4/acceptance-tests.md#a11).

### [12 · Layer and residual inspection](../docs/v0.4/context.md#part-12)

- [x] 12A — Normalize legacy layer dictionaries and new position-specific summaries at a single client boundary. Test the backend payload directly.
- [x] 12B — Render residual statistics per layer and selected token, with element counts, units and linked evidence. Use aggregate-only display when raw export is denied. Verify [A12](../docs/v0.4/acceptance-tests.md#a12).

### [13 · Prediction evolution](../docs/v0.4/context.md#part-13)

- [x] 13A — Project recorded residuals through the checkpoint’s final normalization and output head in the worker. Limit selected positions and top-k output.
- [x] 13B — Publish candidate probabilities, ranks, entropy and top predictions by layer. Compare the final projection with direct logits and flag incompatible projections. Verify [A13](../docs/v0.4/acceptance-tests.md#a13).

### [14 · Attention and MLP inspection](../docs/v0.4/context.md#part-14)

- [x] 14A — Collect bounded attention rows and MLP activation summaries at approved sites. Record module identity, shape, normalization and token masks.
- [x] 14B — Render per-head token attention and selected MLP summaries with separate controls for whole-module interventions. Hide raw values without current authorization. Verify [A14](../docs/v0.4/acceptance-tests.md#a14).

### [15 · Heatmap to follow-up](../docs/v0.4/context.md#part-15)

- [x] 15A — Render saved cells from run artifacts with signed scales, exact values, control status and ranked alternatives. Restore selection after reload.
- [x] 15B — Make a cell keyboard-selectable and create a linked validation draft with fixed checkpoint, component, token role, source digest and metric. Require separate validation inputs before dispatch. Verify [A15](../docs/v0.4/acceptance-tests.md#a15).

- [x] **Gate 3** — A real browser reopens a trained heatmap and creates a linked validation draft.

## Phase 4 · Controlled experiments and review

### [16 · Dataset and template workflow](../docs/v0.4/context.md#part-16)

- [x] 16A — Expose versioned datasets, split filters, template selection and sample previews. Require stable group IDs and record deterministic sampling.
- [x] 16B — Resolve template parameters and sampled IDs into immutable plans. Check overlap, missing labels, incompatible tokenization and access at submission. Verify [A16](../docs/v0.4/acceptance-tests.md#a16).

### [17 · Controlled validation](../docs/v0.4/context.md#part-17)

- [x] 17A — Run clean, changed, sham, selected patch and matched random controls on the untouched split. Resolve token roles per example and record exclusions.
- [x] 17B — Show group effects, intervals where justified, counterexamples and sensitivity runs separately. Require traceable matched evidence for any mechanism interpretation. Verify [A17](../docs/v0.4/acceptance-tests.md#a17).

### [18 · Live benchmark collectors](../docs/v0.4/context.md#part-18)

- [x] 18A — Deliver four separate collector increments in order — BE2 cue pairs, MI1 restoration, MI3 prediction trajectories and DX1 overhead. Use frozen fixtures and raw source references.
- [x] 18B — Expose measured outcomes, evaluator validity, coverage and support status separately. Preserve all 16 reference checks and regression-test cross-method rejection. Verify [A18](../docs/v0.4/acceptance-tests.md#a18).

### [19 · Findings and linked replay](../docs/v0.4/context.md#part-19)

- [x] 19A — Cite selected cell and validation arms with exact plan, versions, locators and digests. Attach limitations and separate the discovery result from the conclusion.
- [x] 19B — Add authorized linked reruns and comparison reports. Export a verified bundle and reopen the source revision through the regression flow. Record reviewer decisions independently. Verify [A19](../docs/v0.4/acceptance-tests.md#a19).

### [20 · Release investigation](../docs/v0.4/context.md#part-20)

- [x] 20A — Run the browser investigation twice, once per trained model, using the CPU profile and separate plans. Record capability gaps and measured outcomes.
- [ ] 20B — Rehearse restart, expiry, rollback and review. Run mandatory suites and assemble the release evidence table. Track the v0.3 pilot decision separately. Verify [A20](../docs/v0.4/acceptance-tests.md#a20).

- [ ] **Gate 4** — Two trained investigations, four scoped collectors and a reviewable evidence package satisfy the release decision.

See the [release evidence and open decision](../docs/v0.4/release-evidence.md).

## Evidence log

| Task | Commit and profile | Check and actual result | Evidence reference | Reviewer or remaining limitation |
|---|---|---|---|---|
| Baseline | 7ab3796 · CPU | Historical audit only | [Audit](../docs/v0.4/implementation-audit.md) | Implementation acceptance pending |
| 01A | `696c964a84a66e4769345802bc5e8973dda1ecdd` · Windows x64, CPU float32 | Verified descendant of `7ab3796` with documentation-only differences. Recorded Python 3.10.13, PyTorch 2.14.1+cpu, Transformers 5.20.2, pytest 8.4.2, Playwright 1.58.0, Bun 1.4.5, PostgreSQL 17.6, Collector 0.166.0, YAML 2.9.1 and Zod 4.6.7. Verified offline GPT-2 revision `607a30d783dfa663caf39e06633721c8d4cfcd7e` and weights SHA-256 `248dfc3911869ec493c76e65bf2fcf7f615828b0254c12b473182f0f81d3a707`. | [Dependency versions](../data/v04-baseline/python-dependencies.txt) · [Checkpoint digests](../data/v04-baseline/gpt2-sha256.txt) | Reused local packages and model cache. No CUDA configured. |
| 01A | `696c964` · disposable SQLite and local evidence store | Preserved the frozen behavioral and intervention plans in SQLite, plus exported runs, traces, and 16 JSON evidence objects with verified SHA-256 digests. Behavioral reference and independent rerun each retained two text arms. The intervention retained 12 baseline, sham and patch observations across two inputs and two seeds. The two text runs reproduced the historical MI1 `causal-restoration-v1` promotion with HTTP 200 and `supported` status. | [Disposable fixtures](../data/v04-baseline/legacy) · [Historical promotion](../data/v04-baseline/legacy/legacy-promotion.json) | Synthetic inputs and test-only identities. Fixture data is local and Git-ignored. |
| 01B | `696c964` · Bun and separate synthetic profiles | 83 Bun tests passed with zero failures. All 16 synthetic reference checks passed in a separate invocation. | [Bun log](../data/v04-baseline/bun.log) · [Synthetic results](../data/v04-baseline/synthetic-reference.json) | Local engineering verification. |
| A01 | `696c964` · trained GPT-2 CPU, PostgreSQL, Collector and Chromium | Fully enabled rerun passed all 673 backend cases with zero skips. The first run passed 671 and skipped two browser cases before Python Playwright was installed. Both passed after installation with Chromium 145.0.7632.6. Backend and Bun matched the 756-case audit. | [Full report](../data/v04-baseline/backend-full.xml) · [Initial report](../data/v04-baseline/backend.xml) · [Browser rerun](../data/v04-baseline/browser.xml) · [PostgreSQL log](../data/v04-baseline/postgres-full.log) | Local engineering verification. |
| A02 | `696c964` + working tree · disposable SQLite and Chromium | Both arithmetic-as-MI1 dispatch regressions reproduced HTTP 202 before the change and now return 409. Legacy MI1 promotion fails closed while historical decisions stay readable. Independent BE2 runs can qualify alongside a measured model failure. Missing references, changed digests and missing arms fail promotion. 29 focused backend tests and the benchmark/pilot browser workflow passed. | [Before](../data/v04-baseline/a02-before.log) · [Backend](../data/v04-baseline/a02-final.log) · [Browser](../data/v04-baseline/a02-browser.log) | Live dispatch currently binds BE2 `exact-match-v1`. Other protocols remain discoverable with an unavailable reason. |
| A03 | `696c964` + working tree · disposable SQLite, Bun and Chromium | Retained behavioral claims resolve to L0 in the run, finding and export. Matched intervention evidence reaches L3. Failed sham and changed checkpoint reject a mechanism claim. Expired evidence loses its classification while review history remains readable. 58 backend tests, 83 Bun tests and the browser evidence-label check passed. | [Backend](../data/v04-baseline/a03-backend.log) · [Bun](../data/v04-baseline/a03-bun.log) · [Browser](../data/v04-baseline/a03-browser.log) | The standalone sweep has only a shared sham and no retained matched cell evidence. |
| A04 | `696c964` + working tree · disposable SQLite | A two-plan investigation reproduced the original ambiguous HTTP 200. It now requires run selection. ZIP and JSON agree on run identity, original plan version and digest, trace, and hashes of retained score artifacts. Tampering, unsafe paths and cross-tenant export are rejected. 53 focused backend tests passed. | [Before](../data/v04-baseline/a04-before.log) · [Backend](../data/v04-baseline/a04-backend.log) | Archive verification checks integrity and can compare against the retained manifest digest. |
| A05 | `696c964` + working tree · CPU and synthetic controls | The 24-cell regression failed before the change. It now reports one independent input with no interval. The validation test verifies fixed-seed group resampling, repeated-seed invariance, sham exclusion, reversed effects, null restoration and unstable denominators. 50 focused backend tests passed. | [Before](../data/v04-baseline/a05-before.log) · [After](../data/v04-baseline/a05-after.log) | Full worker collection of matched validation arms belongs to Part 17. |
| Gate 1 | `696c964` + working tree · integrity acceptance | A01–A05 passed their declared checks. The fully enabled post-change backend regression passed 682 cases with zero skips. | [JUnit report](../data/v04-baseline/gate1.xml) · [Regression log](../data/v04-baseline/gate1.log) | Local engineering verification. |
| A06 | `696c964` + working tree · SQLite with two tenant scopes | Target discovery scopes the manifest entries by tenant, retains the GPT-2 environment target, and explains stale tokenizer and unsupported adapter entries. A changed worker fingerprint fails a queued run before any observation. 46 registry, queue, plan and benchmark checks passed. | [Backend](../data/v04-baseline/a06-rerun.log) | The manifest is operator-controlled. CPU is the supported device selection. |
| A07 | `696c964` + working tree · both trained CPU float32 checkpoints | Staged seven files for Qwen2.5-0.5B at `060db6499f32faf8b98477b0a26969ef7d8b9987`. Safetensors SHA-256 matched `88c142557820ccad55bb59756bfcfcf891de9cc6202816bd346445188a0ed342`. Both models preserved the leading space, produced 768 and 896 capture elements respectively, and matched direct teacher forcing within `1e-5`. Both shams matched their baselines. Forced recipient-hook failures were followed by clean inference. Separate-worker runs and linked reruns passed on both checkpoints. | [Checkpoint digests](../data/v04-baseline/qwen-sha256.txt) · [Measured CPU scores](../data/v04-baseline/a07-direct.xml) · [Worker verification](../data/v04-baseline/a08.xml) | Independent human review remains pending. |
| A08 | `696c964` + working tree · CPU, process supervisor | Exactly 64 estimated forward passes were accepted. 128 exceeded the operator cap and failed before inference. Registered Qwen rejected invalid donor and activation selections before loading a model. The supervisor terminated a stalled model process and recorded sampled process CPU and RSS. 27 selected backend cases passed. | [JUnit report](../data/v04-baseline/a08.xml) · [Backend](../data/v04-baseline/a08.log) | CUDA is unavailable and requests fail without fallback. |
| A09 | `696c964` + working tree · SQLite and Chromium | Chromium submitted a one-cell sweep, closed, and reopened the same retained result from history. A fenced partial grid retained one completed cell through reconciliation, rejected stale writes, and supported an explicit linked retry. A queued cancellation was idempotent and left cells marked missing. 29 focused backend cases and seven browser/persistence/API cases passed. | [Queue checks](../data/v04-baseline/a09-first.log) · [Browser and persistence](../data/v04-baseline/a09.xml) | The partial-grid test simulated worker loss at the cell boundary. Trained process termination was verified under A08. |
| A10 | `696c964` + working tree · both trained CPU profiles and SQLite | ` New York` matched the sum of direct conditional log probabilities on GPT-2 and Qwen within `1e-5`. A multi-token margin foil was rejected on both checkpoints. The v1 sweep round-tripped with an identical digest and stayed immutable after saving a v2 plan. 34 focused backend cases passed. | [Trained metric and plan checks](../data/v04-baseline/a10.xml) · [Immutable plan check](../data/v04-baseline/a09.xml) | Validation plans can be frozen. The matched validation collector belongs to Part 17. |
| Gate 2 | `696c964` + working tree · CPU workers, SQLite and Chromium | Both pinned CPU targets completed linked runs through separate worker processes. Queue restart, resource limits, retained cells, browser reopening and frozen plan compatibility passed focused checks. | [Worker report](../data/v04-baseline/a08.xml) · [Queue report](../data/v04-baseline/a09.xml) · [Plan report](../data/v04-baseline/a10.xml) | External pilot and release review remain pending. |
| A11–A14 | `696c964` + working tree · separate trained CPU worker and Chromium | Chromium rendered both model architectures, leading spaces, unequal token lengths and explicit donor positions. Retained residual and MLP summaries displayed the measured widths of 768 and 896. Final predictions passed direct projection parity. Per-head attention rows had normalized weights and zero future-token mass. The first attention implementation left library hooks installed. A scoped module hook fixed teardown, and both models passed subsequent inference. Six focused trained/browser cases and 84 Bun cases passed. | [Trained and browser JUnit](../data/v04-baseline/explorer-trained.xml) · [Initial hook regression](../data/v04-baseline/a11-a14-direct.log) · [Bun](../data/v04-baseline/explorer-bun.log) | Observations cover selected outputs on the verified CPU profiles. |

| A15 and Gate 3 | `696c964` + working tree · both pinned CPU checkpoints and Chromium | On each checkpoint, Chromium reopened the retained 24-cell grid, selected the ranked signed cell by keyboard, and created a draft pinned to the exact source run and cell. Separate expiry checks reject a new supported claim when source evidence expires. | [Chromium and persistence](../data/v04-baseline/browser-reference.xml) · [Citation and expiry](../data/v04-baseline/finding-proof.log) | Engineering verification passed. |
| A16–A17 | `696c964` + working tree · SQLite, both CPU checkpoints and Chromium | The seeded dataset and frozen templates retained stable selections. Group overlap and missing labels were rejected. The worker retained changed, clean, sham, patch and matched random scores for ten eligible groups per checkpoint. Reversed, null and unusable controls were exercised separately. | [Controlled checks](../data/v04-baseline/controlled.xml) · [Trained results](../data/v04-baseline/reference-final.xml) | Findings are scoped to the frozen datasets and controls. |
| A18 | `696c964` + working tree · trained CPU and synthetic references | BE2 recorded a valid evaluator and measured model failure. MI1 retained ten groups per target. MI3 retained labeled prediction results. DX1 retained 30 matched CPU timing pairs after warm-up. All 22 reference-suite tests passed, including the 16 synthetic reference checks. | [Live collector results](../data/v04-baseline/collectors.xml) · [Reference suite](../data/v04-baseline/release-synthetic.xml) | The collector scopes and unsupported capabilities are listed in the release evidence. |
| A19 | `696c964` + working tree · SQLite and offline archive verifier | The reviewer reran an exact saved cell and received a comparison. Agreement, disagreement, expiry and replacement-author-draft cases preserved the original revision. Four trained archives passed verification against retained digests. | [Review checks](../data/v04-baseline/finding-proof.log) · [Archive digests](../data/v04-baseline/reference-export-digests.json) | Disposable reviewer identities verified the workflow. |
| A20 | `696c964` + working tree · both pinned CPU checkpoints and Chromium | Both browser investigations completed 24 discovery cells and ten held-out groups. Separate runs verified the historical probability grid and all four audited phrasings on both models. Disabling the registered target rejected a new run and preserved historical reads on both. Four complete traces covered 68 planned cells. All 84 Bun tests passed. | [Chromium](../data/v04-baseline/browser-reference-final.xml) · [Historical compatibility](../data/v04-baseline/reference-audit.xml) · [Bun](../data/v04-baseline/release-bun-final.log) · [Release evidence](../docs/v0.4/release-evidence.md) | Independent review and the separate v0.3 pilot are open. |
| A20 mandatory suites | `696c964` + working tree · both pinned CPU checkpoints, Chromium, PostgreSQL and OpenTelemetry Collector | The full release backend suite passed 692 cases with zero skips. After the final reviewed-source guard was added, all 23 focused backend cases passed, including the new disagreement case. All 16 synthetic reference checks passed in a separate invocation, and all four evidence ZIPs passed verification against their retained manifest digests. | [Backend](../data/v04-baseline/release-final.xml) · [Final focused regression](../data/v04-baseline/regression-protection.xml) · [Synthetic reference results](../data/v04-baseline/release-synthetic-reference.json) · [Archive digests](../data/v04-baseline/reference-export-digests.json) | Engineering verification passed. Gate 4 remains open for independent review. |

## Parallel pilot

- [ ] Collect M1–M4 entry evidence and independent Part 16 decision.
- [ ] Observe the outside engineer, capture a review and reconcile the [cohort worksheet](../docs/v0.3/pilot-kit.md).

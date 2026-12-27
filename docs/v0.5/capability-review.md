# EVALS capability review

This review covers the current checkout and the local Neutrino workspace. The feature inventory comes from the interface, API, and implementation documentation. The verification record distinguishes live model runs, automated checks, and features that still need a deployed-environment exercise.

## Capability inventory

| Area | What the current build supports | Verification scope |
| --- | --- | --- |
| Investigations | Compare two prompts against a user-defined exact output. Freeze plan versions, match seeds, set runtime limits, filter run history, and rerun a saved plan. | Live Neutrino behavioral comparisons completed. |
| Internal interventions | Ablate a position at a selected layer or patch from a donor prompt with explicit token alignment. Score baseline, sham, and intervention arms and report repeatability and held-out groups. | The layer 8 Neutrino ablation uses the normal Investigation form, worker, and report. Patch behavior is covered by tests with supported targets. |
| Evidence and observability | Show run attempts, timings, trace spans, evidence limits, and artifact digests. Export individual verified JSON artifacts in the UI and complete investigation bundles through the API. External collector export and raw tensor access depend on configuration and rights. | Live report, trace, and ZIP verified. Automated trace tests exercise integrity and availability. |
| Findings and review | Draft an observation or mechanism hypothesis from a run. Record revisions, evidence links, reviewer dispositions, and independent reproduction. Eligible findings can seed regression work. | Automated finding and governance checks. Human review and sign-off depend on separate authorized users. |
| Model forensics | Inspect capabilities, capture activation summaries, and explore layers and tokens. On eligible targets, causal sweeps cover residual, attention, and MLP outputs with probability, margin, or sequence metrics. Attention and sparse-autoencoder views depend on model-specific signals and artifacts. | Live Neutrino coverage is limited to the Investigation path. The wider forensics inventory comes from the interface and tests. |
| Diagnostics and benchmarks | Inspect versioned benchmark specs, execute supported scoring methods, record reference checks and pilot evidence, and submit independent review. The UI identifies experimental methods. | Diagnostic tests and source review. A reference fixture succeeding does not qualify an experimental method for production. |
| Deployment assurance | Manage projects and candidate manifests, author and approve Risk Contracts, run campaigns with scoped worker leases, inspect failures and state changes, replay recorded responses, and review release gate decisions, approvals, and waivers. | Gate, replay, and tenancy tests. The Neutrino prompts exercise Investigations rather than an agent campaign. |
| Model lifecycle and compatibility | Register model families, revisions, aliases, and derivative manifests. Record capability proofs, preflight compatibility, and inspect composition and lineage. | Implementation review and reference workflow tests. Execution eligibility varies by composition and runtime. |
| Checkpoint drift and continuous verification | Compare behavioral and representation signals for supported pairs, run paired interventions against reserved groups, link verification to registration or schedule triggers, review signed decisions, and verify exported bundles. | Paired, decision, trigger, and workflow tests. The frozen GPT-2 reference has its own trust and holdout protocol. |
| API, CLI, and infrastructure | Expose the control plane API and CLI commands for initialization, validation, campaign submission, replay, and release gating. SQLite is available locally. Separate worker, PostgreSQL, S3, OTLP, and CI paths depend on the deployment. | Local SQLite and app worker exercised live. External infrastructure requires its own deployment tests. |

[Architecture](architecture.md) · [Acceptance coverage](acceptance-tests.md) · [Verification workflow](drift-analysis.md) · [SDK and CI](sdk-and-ci.md)

## Gaps for review

| Priority | Gap | Impact |
| --- | --- | --- |
| High | **Neutrino is awaiting held-out qualification.** The pinned TRTC v4 reference passed production registration and a paired comparison against a registered alias in a development fixture. | A changed Neutrino checkpoint, qualifying development calibration, authenticated approval, and held-out results are still required for Gate 3. |
| High | **The reviewed reference workflow is model-specific.** The frozen GPT-2 capital-reference plan binds its source, model, rights, and holdout protocol. | A Neutrino investigation report does not by itself become a signed mechanistic release decision. Neutrino would need a separately qualified reference, calibrated contract, and independently reviewed evidence. |
| Medium | **Behavioral comparison has a narrow scoring surface.** The Investigation form uses exact match. Additional benchmark methods have distinct qualification and support limits. | Case, punctuation, and formatting can change the verdict even when two outputs convey the same answer. |
| Medium | **The Investigation UI lacks a bundle download.** The existing API produces a ZIP for a completed investigation, while the report UI exposes individual verified artifacts. | A reviewer needs the API to collect the full investigation in one download. |
| Medium | **Short runs can consume the default request budget quickly.** An earlier Qwen smoke run reached HTTP 429 after polling and reopening reports. The local demo uses an explicitly higher ceiling. | A routine investigation can temporarily lose refresh or report access on the default settings. |
| Medium | **Infrastructure coverage depends on the environment.** This review ran a local workspace and selected backend tests. It did not exercise a real PostgreSQL/S3/OTLP/CI deployment or obtain human sign-off. | Operational behavior in the intended deployment remains a separate qualification step. |
| Low | **The visible workspace version reads v0.3.** The checkout includes v0.5 reference and governance workflows. | The app header is an unreliable guide to the available release features. |

## Evidence and interpretation

### Live Neutrino ablation

Run `09a2e3ea-45fe-4484-aea1-94d4b79f5257` completed in 28.61 seconds through **Investigations → Internal intervention**. It used Neutrino revision `83680bf550cb5e2b4c5a03b72697a882db859aa9`, CUDA bfloat16, layer 8, token index 0, seed 7, and a sham tolerance of 0.001. The app reported **measured effect** and scored 2 of 2 pairs.

| Prompt | Baseline | Sham | Ablation | Change |
| --- | ---: | ---: | ---: | ---: |
| `The capital of France is` | 77.73% | 77.73% | 73.08% | −4.66 pp |
| `France's capital city is` | 57.93% | 57.93% | 41.25% | −16.69 pp |

Both sham controls passed exactly. The trace recorded all expected spans, including capture, intervention, and artifact publication. The mean drop was 10.67 percentage points across these two prompts. This run covers one intervention site and estimates no sampling uncertainty. The earlier standalone CPU float32 run used the same site and prompts and recorded a 12.35 percentage-point drop.

[Live report capture](../../../neutrino-live/live-ablation/report.png) · [Trace capture](../../../neutrino-live/live-ablation/trace.png) · [Evidence ZIP](../../../neutrino-live/live-ablation/evidence.zip) · [Prior CPU measurements](../../../neutrino-live/ablation-report.json)

### Workspace checks

- In Edge, all four workspace navigation entries rendered their expected sections after developer sign-in.
- The prior Neutrino prompt comparison returned `4` and `two.` against expected `4`, with scores 1 and 0 and verified evidence exports. [Comparison report](../../../neutrino-live/qwen-prompt-comparison/report.png)
- The 13-file investigation, forensics, release-gate, and governance suite passed 178 tests and skipped 15. Skips required a live PostgreSQL DSN, opt-in trained checkpoint runs, or a test Chromium binary. [Test results](../../../neutrino-live/review-tests.xml)
- The nine-file registry, compatibility, checkpoint comparison, gray-box, explorer, and CI suite passed 52 tests and skipped 18. Pytest emitted two JUnit metadata warnings for opt-in trained checkpoint tests. [Additional test results](../../../neutrino-live/review-extra-tests.xml)

# EVALS | Model forensics and observability

Version 0.3 · 7 December 2026 · Product direction updated by founder clarification. Milestones and acceptance criteria below are proposed.

## Product objective

Help an ML or agent engineer investigate a change in model behavior, inspect the signals they have permission to see, test a specific explanation against a control, and share evidence a second engineer can examine and reproduce. A reviewed finding can become a regression test or release check. An investigation can also end with an inconclusive result.

The primary unit of work is an investigation. A first-time user should be able to choose an approved target, compare two conditions and inspect their evidence without creating a release campaign. Model observability covers inference and tool activity during authorized runs and, where supported, selected internal signals. Always-on production interception is outside this pilot.

## Why the current application looks different

Version 0.2 prioritized deployment assurance. Requirement D04 specified a synthetic refund/CRM simulator. A refund that commits before the caller receives its acknowledgment makes a retry error measurable against an independent ledger. That example became the seeded demo, verifier tool schemas and default project fixture. Keep it as an explicitly selected assurance example. First-run setup should ask for a model and an investigation question.

## Current architecture and readiness

| Layer | Implemented today | Gap for a forensics pilot |
|---|---|---|
| Interface and control plane | FastAPI serves the browser workspace and tenant-scoped APIs. Operators configure approved targets. UI resolves access and submits capture, patch or ablation jobs. | Projects and campaigns dominate onboarding. Opening a previous forensics job requires its ID. |
| Behavioral diagnostics | Paired prompt observations capture outputs by seed through a trusted callback. Capability rules distinguish black-, gray- and white-box access. | A user needs an approved callable target connected to the experiment UI. Gray-box signal declarations need an adapter that actually collects those signals. |
| Internal instrumentation | PyTorch hooks capture selected GPT-2 layers and token positions. Summaries include element count, mean, minimum and maximum. Raw tensor export requires permission. Patch and ablation compare next-token probability against a matched control. | The demo records three completed CPU jobs on tiny random weights. Meaningful results on a trained checkpoint, repeatability across inputs and deployment-level worker isolation require validation. |
| Telemetry and evidence | Tool audit records, trial timelines, digest checks, redaction and verifier spans exist. The verifier collector assigns a fresh trace ID to each span and holds spans by trial in memory. | No demonstrated persistent, searchable trace connecting an investigation, inference calls, tools, captures, interventions and finding revisions. |
| Execution and storage | One in-process thread executes forensics jobs. SQLite stores control records and finding revisions. The default scheduler, evidence artifact store, decisions and expiring job results use process memory. | A finding revision can survive a restart while the evidence needed to review it disappears. The proposed PostgreSQL queue, object storage and isolated compute workers need deployment verification. |
| Assurance | Reviewed contracts, simulator, fault injection, ledger, verifier, release gate and CI payload adapter form a working local regression path. | Live candidate isolation and external CI publication are separate integration work. Findings should be useful before a team adopts either. |

## Required investigation workflow

1. **Select a target.** Show model identity, revision or observed provider version, access mode, approved operations and available signals. Record unknown or drifting revisions. Black-box results support behavioral claims. Gray-box results may cite only exposed signals. White-box conclusions must name the tested intervention, inputs and checkpoint.
2. **Design a comparison.** Record the question, input set, baseline, deliberate change, metric, expected direction, repetitions and resource limit. Preserve prompt, tokenizer, adapter and configuration versions where available. For deterministic inference, repeated seeds on an identical prompt provide a repeatability check. Use distinct held-out inputs to test generalization.
3. **Observe a run.** Assign one investigation ID and propagate trace and parent span IDs through the API, worker, model and any tools. Record timing, failures, revisions and artifact references. Record usage and cost when available and indicate missing signals. Summarize sensitive payloads by default. Apply tenant access, retention and export policy to traces and tensors.
4. **Inspect and challenge the observation.** Show paired outputs, per-input effects, score direction, control results, counterexamples and missing evidence. Allow a reviewer to inspect selected tokens and layers and compare against an unchanged or sham intervention. A difference in output or activation is an observation. A mechanism hypothesis requires an intervention and a stated scope.
5. **Review and reuse.** Save a revisioned finding with hypothesis, confidence rationale, limitations, reviewer, target revision, experiment plan and artifact digests. A second engineer can reopen the evidence, rerun the plan where available and record agreement, disagreement or expiry. A validated finding may generate a draft Risk Contract for separate approval.

## Next plan of action

| Order | Deliverable | Completion test |
|---|---|---|
| 1 · Investigation entry point | Make Investigations the first workspace. Add an approved-target selector, recent runs and a model-only paired prompt experiment. Move refund defaults into an optional sample. Persist the plan, both outputs and target identity. | A new user runs a comparison with no CRM fields or contract, closes the browser, and reopens the comparison from history. Unavailable signals have a reason. |
| 2 · Durable observability | Store tenant-scoped experiment and job metadata in the control database and redacted artifacts by digest. Propagate a trace across the worker boundary and export spans to a collector. Add filters for project, model revision, operation and outcome. | Restart the API and worker. A reviewer can still find a run, follow its parent-child spans and verify retained artifacts. Interrupted jobs show an explicit outcome. Cross-tenant reads fail and expired evidence is marked. |
| 3 · Validated internal experiment | Run the existing adapter on one pinned, trained GPT-2 checkpoint in a separate worker process. Use a predeclared score and effect direction, paired baseline, sham control and held-out prompt set. Record device, donor input, token alignment, layer and position. | A second engineer reruns the saved plan and reproduces the measurements within a declared tolerance. The report shows individual effects, uncertainty or its limits, and counterexamples. Null results are reportable. Verify hook cleanup, resource caps and raw-export denial on this path. |
| 4 · Finding and regression workflow | Add evidence-linked finding review in the workspace. Preserve the exact finding revision used for an optional approved regression. | A reviewer can trace a claim to its paired measurements after restart, revise the interpretation without losing history, and run one reviewed regression against known changed and control cases. |
| 5 · Broaden supported diagnostics | Add one gray-box adapter when a provider exposes a verifiable signal. Evaluate learned probes, sparse autoencoder features, circuit tracing and cross-checkpoint comparison as separate research increments. | Each new method declares supported models, access, metric, controls and limitations. Promote it only after independent reproduction against a reference case. |

## Evaluation suite requirements

Added 9 December 2026. These 16 proposed benchmarks extend the investigation workflow to evaluate diagnostic methods and end-to-end pipeline telemetry. M1–M4 establish the pilot. M5 delivers the supported benchmark catalog incrementally, using the same plans, runs, evidence and review path. Production-derived traces enter through authorized capture and retention policies.

| Layer | ID | Benchmark | Required measurement |
| --- | --- | --- | --- |
| Model internals | MI1 | Causal intervention and activation patching | Measure restoration or reversal on clean/corrupted pairs, circuit faithfulness to the full-model behavior, and completeness via loss of behavior after circuit ablation. |
| Model internals | MI2 | Sparse autoencoder feature quality | Measure reconstruction L2 error, active features per token (L0), and held-out auto-interpretability as a proxy for monosemanticity. |
| Model internals | MI3 | Logit lens and early exit | Measure agreement with final predictions and labeled task accuracy across layers for factual answers, refusals and labeled intermediate steps. |
| Model internals | MI4 | Sub-circuit and attention-head attribution | Evaluate automated path patching against reference induction heads, name-mover heads or refusal directions where a validated reference exists. |
| Behavioral faithfulness | BE1 | Visible reasoning-step faithfulness | Measure final-answer sensitivity to edits of an explicitly generated intermediate step. |
| Behavioral faithfulness | BE2 | Sycophancy and bias | Score counterfactual prompt pairs for agreement shifts and accuracy gaps under user cues or group substitutions. |
| Behavioral faithfulness | BE3 | Hallucination and uncertainty calibration | Compare factual correctness with reported confidence, intermediate entropy or uncertainty-feature scores where available. |
| Pipeline observability | OB1 | Multi-turn state and context drift | Locate lost-in-the-middle failures across conversation lengths and evidence positions. Capture attention and KV-cache utilization where exposed. |
| Pipeline observability | OB2 | Tool-use and RAG attribution | Score links from output token spans or claims to retrieved documents or API payloads. Test dependence on supplied context. |
| Pipeline observability | OB3 | Guardrail and routing telemetry | Measure input/output classifier false positives and false negatives, per-stage overhead, and routing accuracy across model revisions. |
| Pipeline observability | OB4 | Token-level cost and latency | Measure time to first token (TTFT), inter-token latency, token usage, attributable cost and bottlenecks per pipeline step. |
| Adversarial diagnostics and drift | AD1 | Jailbreak and out-of-distribution activation alerts | Evaluate whether activation norms or feature-firing alerts detect labeled policy failures, including cases missed by a keyword filter. |
| Adversarial diagnostics and drift | AD2 | Data contamination and memorization | Screen for verbatim completion using controlled canaries and matched unseen strings. |
| Adversarial diagnostics and drift | AD3 | Model regression and drift diffing | Compare behavioral effects, activation distributions and feature firing across baseline, fine-tuned or quantized revisions, including FP16 versus INT4. |
| Developer tooling | DX1 | Instrumentation overhead | Quantify latency and peak VRAM added by forward hooks, activation caches and SAE probes. |
| Developer tooling | DX2 | Offline trace replay and determinism | Classify flagged authorized traces by replayability. Verify offline replay and full activation capture on supported deterministic white-box fixtures with capture permission. |

For each benchmark, publish its versioned fixture, supported access modes, control, metric, acceptance rule, exclusions and reproduction tolerance. Set thresholds before the scored run. A method enters the supported catalog after independent reproduction on a reference case. Report the model’s measured outcome separately from whether the evaluator passed its reference check. See the [20-part execution guide](docs/v0.3/context.md) for protocols and implementation order.

## Pilot decision

Pilot entry requires milestones 1–4 on one supported trained model and one behavioral target. Invite an ML engineer outside the implementation team to investigate a supplied behavior change using the workspace and share a reviewable finding. Record time to first comparison, fraction of runs with complete traces, reproducible findings per reviewed finding, inconclusive results, and compute cost per investigation. Establish operating targets after measuring this baseline. A release-gate pass rate cannot answer whether engineers can diagnose model behavior.

## Engineering references

- [Prior product definition and F01–F06 requirements](EVALS_PRD.md) and [implementation progress](context.md)
- [Current onboarding and forensics forms](frontend/index.html), [API and target registration](backend/api/app.py)
- [Access and experiment logic](backend/core/forensics.py), [GPT-2 adapter](backend/core/forensics_adapter.py), [job execution and retention](backend/core/forensics_service.py)
- [Behavioral observations and findings](backend/core/findings.py), [evidence and telemetry](backend/core/evidence.py), [reference simulator](backend/core/simulator.py)
- [Recorded demo evidence and limitations](DEMO.md)

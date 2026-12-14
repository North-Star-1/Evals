# EVALS v0.4 | Reproducible model forensics

Approved direction · 14 December 2026 · Implementation pending

[20-part execution guide](docs/v0.4/context.md) · [Audit](docs/v0.4/implementation-audit.md) · [Acceptance tests](docs/v0.4/acceptance-tests.md) · [Delivery checklist](tasks/todo.md)

## Product decision

An ML engineer investigating a behavior change should be able to select a trained checkpoint, compare prompts, inspect what changed, test a proposed explanation and hand a second engineer enough evidence to challenge it. A defensible inconclusive result is a successful investigation.

The [v0.3 PRD](EVALS_PRD_v0.3.md) established the investigation, review and optional regression workflow. The [upstream implementation log](context.md) records earlier work. This PRD governs v0.4 acceptance. A registered method, a UI panel or a passing synthetic test alone establishes no live model capability.

## First investigation

Compare “The capital of France is” with “The capital of Italy is”. Track the preference for “ Paris” over “ Rome”, including the leading spaces. Locate candidate sites by patching the changed prompt with activations from the original. Select a site, freeze a new validation plan, test other inputs and share a claim scoped to the tested checkpoint and conditions. Repeat separately on GPT-2 and Qwen. A different location, a null result or an opposite effect must remain visible.

## Requirements

| ID | User outcome | Acceptance | Parts |
|---|---|---|---|
| F01 | Trust a benchmark label | A behavioral comparison cannot promote a causal method. Legacy promotions expose their verification status. | 01–02 |
| F02 | Inspect the basis of a claim | Every label resolves to retained evidence. Export reconstructs the selected plan and identifies missing prerequisites. | 03–04 |
| F03 | Understand uncertainty | Discovery cells, independent inputs and repeated seeds have separate counts. Invalid controls stay visible. | 05, 17 |
| F04 | Select a usable model | Both pinned checkpoints execute on CPU. Capabilities explain unavailable devices and operations. | 06–08 |
| F05 | Resume work | Closing the browser preserves the run. Worker loss preserves completed evidence and supports a linked retry. | 09–10 |
| F06 | Inspect a change visually | Real tokens, layers, candidate trajectories, attention and MLP summaries resolve to the selected run on both models. | 11–14 |
| F07 | Test an explanation | A selected heatmap cell launches a controlled follow-up using versioned data and untouched validation inputs. | 15–17 |
| F08 | Run live diagnostics | BE2 and scoped MI1, MI3 and DX1 collectors retain verifiable measurements and explicit coverage limits. | 18 |
| F09 | Share and reproduce | A reviewer can reopen an exact revision, rerun the plan and record agreement, disagreement or expiry. | 19–20 |

## Release boundaries

- Ship in the existing FastAPI workspace with local CPU as the reference path. CUDA is optional and requires its own execution evidence. Existing approved behavioral and gray-box targets retain their access limits.
- Keep single-site residual, whole-attention-output and MLP-output interventions. Individual heads can be inspected where supported. Individual head and neuron edits are deferred.
- Preserve existing plans, citations, reviews and regression approvals. New diagnostics use the investigation worker and evidence store. Raw activation access is explicit and revocable.
- Run the [v0.3 human pilot](docs/v0.3/pilot-kit.md) in parallel. Track pilot results independently of engineering completion. No automated account can sign for a participant.

## Release decision

Require all mandatory [acceptance cases](docs/v0.4/acceptance-tests.md), including trained runs on both checkpoints, no open evidence-integrity defects, and an independent review of the reference investigation. Report pending human checks separately. Release only the tested model, device and method combinations. Keep unsupported catalog entries discoverable with a reason.

Measure time to first paired result, sweep runtime and resource use, complete traces per attempted run, reproducible findings per reviewed finding, exclusions and inconclusive outcomes. Publish denominators and missing observations. Establish operating targets from the first measured cohort.

## Later releases

v0.5 expands checkpoint comparisons, calibration, streaming telemetry, pretrained SAE experiments, finer interventions and deterministic offline execution. v0.6 targets validated circuit discovery, attribution, learned probes and automated hypothesis testing. Full circuit claims and learned feature interpretations require separate references and validation.

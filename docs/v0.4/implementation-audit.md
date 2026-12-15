# Implementation audit | 14 December 2026

**Baseline** [7ab3796a6511d9376e079a01f68f86da3f4bcb7a](https://github.com/Shresth-Senwal/Evals/commit/7ab3796a6511d9376e079a01f68f86da3f4bcb7a). Results below summarize the isolated audit preceding v0.4. They are historical observations, not release sign-off. [Original handoff](../../EVALS_VERIFICATION_REPORT.md) · [Repeat the checks](acceptance-tests.md).

## Evidence collected

The handoff reported 666 backend passes and seven skips. The isolated rerun used Python 3.10, CPU PyTorch, the pinned trained GPT-2 cache, Chromium, a disposable PostgreSQL cluster and a local OpenTelemetry collector. All 673 backend tests and 83 Bun frontend/shared tests passed. The seven additional cases covered three browser workflows, three database checks and collector restart. The 16 synthetic reference checks passed separately. Do not add those or focused reruns to the 756-test baseline.

The browser rendered a live GPT-2 heatmap and lost it on refresh. Independent teacher-forced checks matched single-token and two-token log probabilities within 0.000001. Small randomly initialized Qwen2, Qwen3, Llama, Gemma, Gemma2 and Mistral models completed six interventions each with successful hook cleanup. Trained Qwen, CUDA, external providers, live object storage, trained SAE behavior and independent human acceptance remain unverified.

## Observed results

The recipient was “The capital of Italy is”. The donor substituted France. The CPU sweep measured the probability of “ Paris” at layers 0, 3, 7 and 11, positions 3 and 4, for residual, attention and MLP outputs. Baseline and sham were both 0.0008234464. The largest absolute probability change among those 24 cells was residual layer 7, position 3, reaching 0.04242120.

The follow-up measured log P(Paris) minus log P(Rome) with leading spaces. Indices are zero-based. Adjacent controls patched the next token at the same layer.

| Recipient wording | Country index | Original France | Italy baseline and sham | Country patch | Adjacent patch |
|---|---:|---:|---:|---:|---:|
| The capital of Italy is | 3 | 2.45696 | -5.25272 | 2.38939 | -4.97560 |
| The capital city of Italy is | 4 | 1.36641 | -4.89700 | 1.17867 | -4.53324 |
| The national capital of Italy is | 4 | 1.62373 | -3.98763 | 1.38869 | -3.68649 |
| Q: What is the capital of Italy? A: | 7 | 4.90569 | -4.07362 | 4.79659 | -4.07120 |

All examples share one country pair and have already been inspected. Treat them as development fixtures. They demonstrate a local intervention effect without establishing unique storage or generalization. The release protocol uses a predeclared candidate margin and fresh validation data.

## Defects to reproduce before fixing

| Priority | Reproduction and consequence | Owner in plan |
|---|---|---|
| P0 | Submit the arithmetic BE2 fixture as MI1 with causal-restoration-v1. Two text arms and an independent test identity obtained HTTP 200 and supported status. [Promotion](../../backend/core/benchmarks.py) checks eligible pairs without actual MI1 measurements. | 02 |
| P0 | Export a completed behavioral investigation. [Bundle route](../../backend/api/app.py) returned L3, null model and revision, an ID-only plan and empty digests. The generated script only prints identity. | 03–04 |
| P0 | The [sweep](../../backend/core/forensics_adapter.py) passed 24 locations from one input into the interval calculation. The single sham used the first location. No independent sample exists for that interval. | 05, 17 |
| P0 | The causal-sweep route calls the adapter in the API process. Reload drops the view. The queue, lease, budget and finding lifecycle do not cover this execution. | 09–10 |
| P0 | Feed [capture summaries](../../backend/core/forensics.py) keyed by layer with element_count into the [array-based inspector](../../frontend/src/explorer.js). It returns zero layers. Token, attention and trajectory inputs were absent. | 11–14 |

## Reuse and limits

Retain the durable investigation worker, trace validation, tenant controls, signed regression lineage, artifact retention, dataset and template APIs. Standalone job records persist, but interrupted jobs need reconciliation. The registry exists while runtime configuration still selects GPT-2 and the gray-box provider explicitly. The adapter accepts multi-token targets while saved interventions still name next-token probability. Whole-module patches do not isolate a head or neuron.

The drift and lens functions consume supplied arrays. SAE arithmetic uses synthetic weights in tests. Provider metadata parsing has synthetic transport coverage. These are useful components with pending live validation. See the [collector matrix](benchmark-collectors.md) for release limits.

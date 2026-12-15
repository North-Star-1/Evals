# EVALS v0.4 release evidence

**Release decision pending independent human review.** The external v0.3 pilot has a separate pending decision. [Acceptance cases](acceptance-tests.md) · [Delivery checklist](../../tasks/todo.md) · [Pilot kit](../v0.3/pilot-kit.md)

Local engineering verification ran on December 15, 2026 against the v0.4 working tree based on `696c964a84a66e4769345802bc5e8973dda1ecdd`. The reports and archives live in the Git-ignored local evidence directory. No release commit or external promotion was created.

## Reference investigation

Both pinned CPU float32 checkpoints scored the logit margin for ` Paris` over ` Rome` on the France and Italy prompts. Each discovery run retained 24 cells from one factual group. The highest signed valid cell fixed the layer, component and token role for a separate validation plan. Each validation used ten fresh country pairs with frozen labels and explicit mappings. Group effects compare the selected patch with the matched random patch. [Protocol](experiment-protocols.md) · [Capital labels](https://www.ign.es/web/en/datos-geograficos/paises-capitales) · [Worker results](../../data/v04-baseline/reference-final.xml)

| Checkpoint | Selected residual site | Eligible groups | Mean matched effect | 95% group interval | Counterexamples |
|---|---|---:|---:|---:|---:|
| GPT-2 | Layer 11, token 4 (` is`) | 10/10 | 11.0118 nats | 8.5379 to 13.6133 | 0/10 |
| Qwen2.5-0.5B | Layer 0, token 3 (` Italy`) | 10/10 | 16.9052 nats | 14.4238 to 19.6760 | 0/10 |

Both selected effects favored the frozen direction on these groups. The result is scoped to each checkpoint, selected site, prompt format and controls. The discovery grid has no population interval. [Statistical rules](statistical-validation.md)

Chromium repeated the discovery and validation on both checkpoints through the product UI. In a fresh page, the test reopened the retained grid from history, selected the highest signed valid cell using the keyboard, and froze and submitted the ten-group validation plan. On both targets, removing the approved profile blocked new submissions while retained validation stayed readable. [Chromium results](../../data/v04-baseline/browser-reference.xml) · [Worker rollback results](../../data/v04-baseline/reference-final.xml)

The repeated Chromium check selects the saved history row for the exact model before reopening it. [Model-specific history check](../../data/v04-baseline/browser-reference-final.xml)

The historical 24-cell probability sweep reproduced GPT-2’s largest change at residual layer 7, token 3, with probability rising from 0.00082345 to 0.04242120. Qwen’s largest change was at residual layer 0, token 3, from 0.00174231 to 0.32385631. Both checkpoints also completed the four audited phrasings at residual layer 7 using country and adjacent positions. Qwen’s adjacent-position effect on the original wording was negative at −0.17191 nats. All four phrasings share the France–Italy group and stay in the development evidence. [Historical audit](implementation-audit.md) · [Compatibility and phrasing JUnit](../../data/v04-baseline/reference-audit.xml)

## Evidence for review

| Checkpoint | Discovery archive | Validation archive |
|---|---|---|
| GPT-2 | [ZIP](../../data/v04-baseline/gpt2-discovery-evidence.zip) | [ZIP](../../data/v04-baseline/gpt2-validation-evidence.zip) |
| Qwen2.5-0.5B | [ZIP](../../data/v04-baseline/qwen-discovery-evidence.zip) | [ZIP](../../data/v04-baseline/qwen-validation-evidence.zip) |

All four archives passed offline verification against retained manifest digests. Each contains the exact plan and artifact locators for its run. [Digests and replay states](../../data/v04-baseline/reference-export-digests.json) · [Verification command](evidence-and-replay.md#reproduction-states)

| Collector | Measured coverage | Qualification |
|---|---|---|
| BE2 | One matched factual cue pair and both retained text arms on GPT-2 | Evaluator valid. The model failed the exact-match criterion. |
| MI1 | Ten matched restoration groups per checkpoint | Restoration subset. Full circuit and random-ablation coverage remains unavailable. |
| MI3 | Verified projections on both checkpoints, with one explicitly labeled GPT-2 position in the collector check | Prediction trajectory subset. Held-out early exit remains unavailable. |
| DX1 | Five warm-ups per arm and 30 matched CPU timing pairs on GPT-2 | Scoped identity-hook measurement with sampled process memory. CUDA allocation remains unavailable. |

[Live collector JUnit](../../data/v04-baseline/collectors.xml) · [Trained Explorer JUnit](../../data/v04-baseline/explorer-trained.xml) · [Protocol coverage](benchmark-collectors.md)

## Operational observations

| Metric | GPT-2 discovery | Qwen discovery |
|---|---:|---:|
| Submission to first retained cell | 22.84 s | 21.14 s |
| Worker attempt runtime | 28.14 s | 27.85 s |
| Sampled peak process RSS | 986.3 MiB | 2,359.5 MiB |

The four reference attempts retained four complete traces and 68 of 68 planned cells. There were zero excluded cells and zero inconclusive terminal validation outcomes among the two validation attempts. The time to first viewed pair and the rate of reproduced findings among independently reviewed findings are unavailable. Human denominator is zero. [Operational measurements](../../data/v04-baseline/reference-operational-metrics.json)

## Reproduction commands

The fully enabled backend regression passed 692 tests with zero skips. After adding the final reviewed-source guard, the 23 focused findings, decisions and diagnostic checks passed. Bun passed 84 tests, and the separate synthetic reference invocation passed all 16 checks. [Backend JUnit](../../data/v04-baseline/release-final.xml) · [Final focused JUnit](../../data/v04-baseline/regression-protection.xml) · [Bun output](../../data/v04-baseline/release-bun-final.log) · [Synthetic results](../../data/v04-baseline/release-synthetic-reference.json)

Use the pinned CPU caches and set `HF_HUB_CACHE`, `HF_HUB_OFFLINE=1`, `EVALS_TEST_TRAINED_GPT2=1` and `EVALS_TEST_TRAINED_QWEN=1`.

| Check | Command and additional settings |
|---|---|
| Backend regression | `python -m pytest backend/tests` with `EVALS_TEST_V04_REFERENCE=1` and paths or connection settings for `EVALS_TEST_CHROMIUM`, `EVALS_TEST_OTELCOL` and `EVALS_TEST_POSTGRES_DSN`. |
| Full Chromium workflow | `python -m pytest backend/tests/test_diagnostic_runs.py -k trained_inspections` with `EVALS_TEST_CHROMIUM` and `EVALS_TEST_V04_BROWSER_REFERENCE=1`. |
| Live collectors | `python -m pytest backend/tests/test_v04_reference.py -k gpt2` with `EVALS_TEST_V04_REFERENCE=1` and `EVALS_TEST_V04_COLLECTORS=1`. |
| Historical probability and phrasing checks | `python -m pytest backend/tests/test_v04_reference.py` with `EVALS_TEST_V04_REFERENCE=1` and `EVALS_TEST_V04_AUDIT=1`. |
| Synthetic protocol references | `python -m backend.core.reference_suite`. |
| Frontend and shared packages | `bun test` from the repository root. |

## Release decision

Independent reviewer agreement or disagreement on the exact reference revision remains open. The external v0.3 pilot also remains open. The automated reviewer tests exercise authorization, matching reruns, disagreement, and expiry with disposable identities. The regression report tests reopen both verified trials and the exact approved finding revision after restart. CUDA and unqualified collector scopes remain unavailable. [Review contracts](../../data/v04-baseline/finding-proof.log) · [Regression report](../../data/v04-baseline/regression-protection.xml) · [Pilot kit](../v0.3/pilot-kit.md)

| Review item | GPT-2 | Qwen2.5-0.5B |
|---|---|---|
| Frozen source plan | Discovery v1 and validation v2 | Discovery v1 and validation v2 |
| Independent reviewer and date | Pending | Pending |
| Linked rerun and comparison | Pending | Pending |
| Agreement, disagreement or unavailable evidence | Pending | Pending |

Use the run IDs, model revisions and trusted manifest digests in the [export record](../../data/v04-baseline/reference-export-digests.json) when recording the review.

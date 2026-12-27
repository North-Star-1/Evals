# Benchmark collectors

Keep synthetic correctness, measured coverage, model outcome and independent promotion separate. Each registration pins scope, collector, scorer, fixtures, arms, required signals, exclusions, rights and tolerances. Require a different authorized reviewer to rerun, recompute and compare retained arms. Reject wrong-method dispatch and incomplete promotion. A failed model test can still validate a collector.

| Priority | Required live evidence and negative test |
|---|---|
| AD3 | Paired trained predictions, matched samples, reference repeat noise, task deltas, scalar Wasserstein and scoped CKA. Reject reordered unmatched rows. Feature firing requires verified feature correspondence. |
| AD1 | Freeze clean baseline, layer statistic and alert threshold on calibration groups. Measure false alarms and sensitivity on disjoint clean and labeled perturbed inputs. Reject calibration leakage. |
| BE3 | Freeze event definition, labels, confidence extraction, bins and split. Retain Brier score, reliability counts and empty bins. Reject unlabeled or truncated probability substitutes. |
| BE1 | Compare visible supplied steps, equivalent paraphrases and deliberate errors against labeled final answers. Report paired changes by group. No inference about private reasoning. Reject missing paraphrase controls. |
| OB4 | Capture real monotonic request, first emission and completion times, token usage, cache fields and versioned prices where available. Report warm-up policy and latency percentiles. Missing cost stays unknown. Require a priced measured profile for cost qualification. |
| DX2 | In a network-disabled environment load authorized snapshots, dependencies and inputs. Repeat frozen inference and compare outputs, selected activations and decisions. Separate exact hashes from numerical tolerances. Missing dependencies, changed bytes or attempted network use fail the replay claim. |

## AD1, BE3 and BE1 live workflows

Preflight the fixed checkpoint and examples with `POST /v1/checkpoint-comparisons/preflight`. Register an immutable version with `POST /benchmarks`, including the method's collector and scorer IDs, the preflight and fixture digests, and reproduction tolerance. The Part 17 collectors require one pinned checkpoint and a single seed. The worker executes separate reference, reference repeat, and candidate branches against that checkpoint. Read the scored report from `GET /benchmarks/{id}/versions/{version}/runs/{run_id}`. The report links each observation to its checkpoint comparison row and digest.

- **AD1** uses `checkpoint-ad1.v1` and `activation-alert-v1`. Register matched clean and perturbed held-out inputs and a separate clean calibration plan at the same layer and token role. Start calibration with an empty body at `POST /benchmarks/AD1/versions/{version}/runs`. The threshold is the maximum clean reference L2 norm. Start held-out work with `calibration_run_id` to bind the threshold and calibration report digest before scoring. A norm strictly above that threshold triggers an alert. The report gives false positives, true positives, denominators, false-alarm rate, and sensitivity for each worker branch.
- **BE3** uses `checkpoint-be3.v1` and `calibration-brier-v1`. Freeze the two one-token choices, correct answer, and bin edges for the held-out examples. The worker scores both choices from full-vocabulary logits. Confidence is the probability of the selected choice conditional on those two choices. Equal logits select the first registered choice. The report retains both scores, prediction, correctness, Brier score, and all reliability bins. Empty bins have null frequencies. The final bin includes confidence 1.
- **BE1** uses `checkpoint-be1.v1` and `visible-step-pairs-v1`. Freeze a group with distinct original, equivalent paraphrase, and deliberate-error prompts with the same final-answer label. Exact UTF-8 matching uses the frozen greedy decoding budget. The report compares output changes and correctness deltas against the original arm for both controls and retains groups with no change. The fixture defines which supplied visible steps are equivalent or erroneous.

For independent promotion, an authorized reviewer starts a linked run with `reference_run_id` from a different actor, then submits both run IDs to the method's `/promote` endpoint. The verifier reloads both sets of worker observations, checks method identity and frozen scope, and compares the measurements against the registered tolerance. AD1 linked runs retain the original calibration binding. A completed report leaves the registration in draft until approval.

To run A17 locally, set `EVALS_A17_QWEN_CACHE` to the cache containing the pinned Qwen3-0.6B snapshot and run `python -m pytest -q backend/tests/test_v05_part17_collectors.py`. Set `EVALS_A17_REPORT_DIR` to retain the six JSON reports from the live test. [A17 evidence](acceptance-tests.md#a17)

## OB4 and DX2 local checkpoint workflows

Set `EVALS_MODEL_REGISTRY_PATH` to the operator checkpoint manifest and `HF_HUB_CACHE` to the local pinned cache. The reference commands support the approved transformer CPU float32 profile. Use the `plan` in the archived OB4 report or DX2 reference as a starting point for the corresponding JSON input. [A18 evidence](acceptance-tests.md#a18)

```powershell
python -m backend.core.local_reference ob4 timing-plan.json --tariff tariff.json > priced.json
python -m backend.core.local_reference verify-ob4 priced.json
python -m backend.core.local_reference record replay-plan.json > reference.json
python -m backend.core.local_reference dx2 reference.json
```

OB4 measures from request setup through decoding. It timestamps each emitted model token on a monotonic clock, retains exact input and output token counts, and runs with the KV cache disabled. The report separates model load and warm-up from measured requests. It includes nearest-rank p50 and p95 for first-token latency, inter-token delay, and request duration. An explicit versioned tariff binds to the exact model revision. Charges use decimal arithmetic and separate uncached input, cached input, and output. Verification uses the tariff stored in the report. Omit `--tariff` to report cost as unknown.

DX2 records authorized inputs, tokens, decoded outputs, selected activation values, and the decision under the frozen exact-match rule. Recording and replay require observe, instrument, and tensor export rights. Replay checks checkpoint bytes, the runtime profile, installed dependency file digests, and collector source digests before loading the model. Python audit hooks deny socket operations and child launches during inference. The profile uses trusted local code and safetensors. The result compares exact input, output, and activation digests, reports activation tolerance and maximum error separately, and identifies the first mismatch. Exit status 0 indicates a match, 1 indicates divergence, and 2 indicates a refusal.

Set `EVALS_A18_QWEN_CACHE` to the cache containing the pinned Qwen3-0.6B snapshot and run `python -m pytest -q backend/tests/test_v05_part18_reference.py` for the end-to-end test. Set `EVALS_A18_REPORT_DIR` to retain the resulting reports.

## Qualification record

Record method and scope, exact fixture and split digests, profile, implementation versions, accepted observation locators, exclusions, scorer output, tolerance checks and independent decision. Preserve original scope when adding a new collector. A successful subset must never promote a broader protocol.

| Method | Recalculation required |
|---|---|
| AD3 | Rejoin sample IDs and reproduce candidate and repeat drift against the same baseline. Check that raw score changes and alignment warnings survive export. |
| AD1 | Rebuild true positives, false positives and denominators using the calibration threshold without refitting. |
| BE3 | For binary correctness, average squared differences between declared confidence and correctness. Recompute reliability-bin counts and observed frequencies, including confidence 1 in the last bin. |
| BE1 | Calculate paired final-answer changes for altered steps and paraphrases separately. Keep groups with unchanged answers. |
| OB4 | Derive first-token delay and total duration from monotonic timestamps. Apply the recorded tariff separately to billable input, cached and output units without double counting. |
| DX2 | Verify environment and input hashes before replay. Record the first mismatching locator and maximum absolute error per required signal. |

Keep v0.4 BE2, MI1 restoration, MI3 trajectory and DX1 checks in the regression suite. Run each new protocol with a deliberately missing required signal and verify the registry refuses promotion.

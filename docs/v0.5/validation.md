# Validation lab

Double-click Start EVALS.cmd and select Validation lab in the local desktop sidebar. The page is /app/#validation. It requires the desktop developer session. It does not enable validation on hosted or token-only deployments.

Choose either pinned checkpoint or both. The initial selection includes the shared protocol and interface tests, adapter parity, worker parity and the held-out study. All checks also selects the slower full sweep. A sweep already includes the 13 adapter controls. Choose Run selected tests to start. There is no automatic inference on page load.

The suite runs one stage at a time. A failure does not suppress the other model. Stop run terminates the current local test process tree and cancels remaining stages. Closing the tab leaves the job running while the backend stays up. Reopen the page to follow progress. Old unfinished runs are marked interrupted after a backend restart.

The protocol tests cover classification, worker semantics, intervention and reproduction logic, governance of matched controls, and the validation routes. The frontend stage uses Node's test runner. The other stages reuse scripts/check_torch_parity.py and scripts/worker_parity.py with fixed arguments, no user-entered commands. These jobs use the existing Python environments and pinned files. The launcher's availability indicators only check file presence. CUDA hardware and digests are verified during execution. Missing dependencies require local setup. There is no implicit installation or download.

Choose a completed run to view individual measurement differences, tokenization, sweep cells and matched semantic effects. Save JSON exports the displayed measurements and stage status. Full run artifacts are under data/parity/ui in a directory scoped to the local identity. The interface lists the 40 most recent jobs. The original command-line report directories are separate.

A passed numerical check means worker or adapter measurements agreed within tolerance. A semantic conclusion can still be contradicted or inconclusive. The study uses 30 English antonym pairs and one template. The sections below describe the evidence rules and numerical thresholds.

## Runtime configuration

Set absolute paths before starting the launcher or command-line runner. The desktop uses its current interpreter for CPU tests. The PowerShell runner uses the checkout's virtual environment.

| Variable | Purpose |
| --- | --- |
| `EVALS_PARITY_PYTHON` | CPU Python executable |
| `NEUTRINO_PYTHON` | Python executable with CUDA support |
| `EVALS_NEUTRINO_HOME` | Native runtime directory with vendor, gpu-deps and model subdirectories |
| `EVALS_NEUTRINO_DEPS` | Dependency directory for the native worker |
| `EVALS_PARITY_CACHE` | Qwen snapshot cache |
| `EVALS_TEST_NEUTRINO_MODEL` | Native adapter model directory |
| `EVALS_TEST_NEUTRINO_CACHE` | Neutrino worker snapshot cache |

The lexical study is a separate development check. Gate 3 requires its own reviewed contract and approved challenge.

## Controlled hypotheses and offline parity

Run from the repository root in PowerShell with the pinned checkpoints available.

```powershell
.\.venv\Scripts\python.exe -m pytest -q backend/tests/test_hypothesis_status.py backend/tests/test_intervention_protocol.py backend/tests/test_intervention_reproduction.py backend/tests/test_investigation_interventions.py backend/tests/test_investigations_api.py backend/tests/test_multi_model_forensics.py backend/tests/test_model_forensics.py
node --test "frontend/tests/*.test.mjs"
.\scripts\run_parity.ps1 qwen
.\scripts\run_parity.ps1 neutrino
```

Use `both` to run sequentially. Add `-Sweep` to patch every aligned prompt position at every decoder layer. This costs additional forward passes. No API, worker, browser or tokens are needed. Leave enough GPU memory free for the native model.

The live pytest wrapper is optional. Set `$env:EVALS_LIVE_PARITY='both'` and run `.\.venv\Scripts\python.exe -m pytest -q -s backend/tests/test_live_torch_parity.py` instead of the PowerShell runner. Remove the variable afterward with `Remove-Item Env:EVALS_LIVE_PARITY`. The wrapper writes to the pytest temporary directory.

### Reading results

The PowerShell runner saves a fresh file per model in data/parity. A passing run ends with a complete event and passed=true. Failure, skipped tests, truncated logs and missing files do not establish parity. The suite stops at the first failed assertion per model. The default 13 arms include clean and changed baselines, sham, self-patching, forward and reverse transfer, an unrelated donor, a seeded random donor, incorrect donor position, unchanged prefix, zero ablation, final-layer output restoration and a fresh post-cleanup baseline. The random control samples a prompt from an aligned pool. It does not inject random vectors.

The reference uses the input to the next block or final norm. EVALS edits the previous block output. Both use separate forward passes and tokenizers with one shared frozen model, eager attention and cache disabled. Both checkpoint inventories are pinned in scripts/parity_checkpoints.json. Qwen uses CPU float32 from data/m3-hf-cache. Neutrino uses native CUDA BF16, the local Fermion loader, and the sibling neutrino-live/model directory. Optional path overrides are EVALS_PARITY_CACHE, EVALS_TEST_NEUTRINO_MODEL and NEUTRINO_PYTHON. Use trusted local runtimes. No downloads or weight conversion occur.

The oracle compares all logits on the same runtime at absolute tolerance 1e-5 with zero relative tolerance. Identical operations should round identically even for BF16. Ranks must match exactly. Scalar metrics use relative tolerance 2e-5 plus absolute tolerance 2e-6 for float32 reductions or 1e-12 for probabilities and their differences to protect rare tokens. KL and JS use the same 1e-12 probability floor inside log ratios. The report stores maximum full-logit deviation and selected logits, ranks, probabilities, log probabilities, entropy, logit margin changes and divergences. A boundary-changing continuation must be rejected. Stable one-token variants are scored separately.

These are adapter-level implementation checks. They do not verify API scheduling, worker isolation, human independence, semantic generalization or the causal significance of any selected site. Final-position restoration at the last layer is a positive control only.

### Hypothesis decisions

For a controlled pair, missing measurements or failed sham mean invalid. For a directional claim an effect inside the inclusive tolerance is inconclusive. Outside tolerance, matching and opposite signs give supported and contradicted respectively. A no-change claim is supported inside the tolerance and contradicted outside. Only contradicted counts as a counterexample. A controlled pair has a null counterexample flag when inconclusive or invalid. The run-level measured_effect/null_effect outcome remains separate. Saved original records stay unchanged. The UI reinterprets their measurements with the current rule.

## P0 worker parity and held-out lexical study

Run from the repository root with PowerShell. The two modes can run together.

```powershell
.\scripts\run_parity.ps1 qwen -Worker -HeldOut
.\scripts\run_parity.ps1 neutrino -Worker -HeldOut
```

Use `both` in place of a family for a sequential run. Use either switch alone to isolate a stage. The existing adapter-only command and its -Sweep option are separate. No desktop launcher, existing database, workspace credentials, live server or model download is needed. Do not share a GPU with another model during this check.

The launcher uses .venv for Qwen, the torch-gpu conda Python for Neutrino, and the sibling neutrino-live/vendor and neutrino-runtime-deps folders for native CUDA integration. The exact inventory in scripts/parity_checkpoints.json must already exist under data/m3-hf-cache or the sibling neutrino-runtime-cache. The optional overrides are EVALS_PARITY_CACHE, EVALS_TEST_NEUTRINO_CACHE and NEUTRINO_PYTHON. A loose model directory does not replace the approved snapshot cache. Each child has a 300-second lease and the existing resource limits.

### What is tested

Each command builds a temporary tenant and SQLite database. The actual FastAPI routes run through TestClient. The regular investigation supervisor claims the queued run once and spawns a separate inference child. A process-local observer records the scored vocabulary vectors in temporary scratch for numerical comparison. It is disabled outside this local study. The study never requests raw activations. The worker publishes evidence through the usual artifact store. The harness fetches it again through the API and checks the saved arm scores, revision, alignment, sham, replay lineage and attempt identity. It loads a fresh reference model only after worker jobs finish. The PyTorch oracle uses the next block input instead of the edited block output. Both paths use the same loader family and local device. This is an in-process API integration test, not a network deployment test.

- Worker mode runs seven patch conditions, a linked replay and zero ablation. Each has baseline, sham and edited arms. The seven conditions are forward, reverse, self, unrelated donor, seeded random donor, wrong donor index and unchanged prefix. Expected total is 45 scored arms.
- Held-out mode uses a fixed grass/snow discovery site, then two validation plans with 15 unique groups each under the 20-input API cap. Both datasets are registered before discovery. Both follow-ups are frozen before either validation run. Each pair has clean, changed, sham, patched and seeded matched-position control arms. Expected total is 153 scored arms including discovery.
- A complete combined run has six distinct run IDs and 198 arm comparisons per model. Failed attempts, missing groups, bad controls, nonfinite values, token boundary changes and numerical mismatches block a passing summary. No failed row is silently removed.

### Frozen study design

The fixed 30 opposite-word pairs are in scripts/semantic_protocol.py. This is an internal holdout relative to the discovery example. It is not an independently sequestered benchmark or evidence that the prompts were absent from pretraining. Every pair uses the same English template. The intervention replaces the layer-8 residual at the differing concept token. The target is the donor's correct answer, the foil is the recipient's correct answer. Positive target-minus-foil logit margin favors the donor. The main estimate averages patched minus matched-control margins in nats over all 30 pairs, including baseline errors. The native random control can select a shared prefix with an identical causal history. The summary counts these controls separately because they can be weak comparators.

A fixed seed of 7 generates 10,000 group bootstrap resamples. The combined summary uses a two-sided 97.5% interval for each of two predeclared models. Support requires the lower endpoint above 0.001 nats. Contradiction requires the upper endpoint below -0.001. Otherwise the result is inconclusive. The two batch-level EVALS reports use their own standard 95% intervals. Do not count the batches, seeds or replay as independent replications. Interpret the estimated margins with the baseline correctness and flip counts. A parity pass does not require semantic transfer.

### Outputs

Each run creates data/parity/<model>-worker-<timestamp> with a manifest, API run records, parity.jsonl, summary.json, checksums.json and (for held-out runs) semantic.csv. Missing summary.json or a failure.json means the run did not clear all checks. The log retains selected logits, full-vector maximum error and metrics. Large temporary vocabulary arrays and the scratch database are removed on normal exit. The numerical tolerances are described in [Reading results](#reading-results). The reports are local validation evidence and carry no human signature.

Offline protocol tests can be run separately:

```powershell
.\.venv\Scripts\python.exe -m pytest -q backend/tests/test_worker_semantics.py
```

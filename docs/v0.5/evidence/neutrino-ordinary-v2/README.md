# Neutrino reciprocal development calibration

This follow-up checks whether averaging two donor–recipient directions reduces variation enough for the existing ordinary rule. It uses the pinned Neutrino reference and the same layer-8 `mlp.down_proj` scale-derived checkpoint. The freeze fixes the layer-8 MLP intervention, candidate-margin score in nats, and sample selection before any model forwards. The pinned tokenizer determines eligibility. Countries from the prior development pool supply labels when the new development pool cannot. Each country occurs in one group, including the matched controls. Exclude all frozen countries and prior exposed inputs from future held-out validation.

Each branch scores both directions for every group with a shared unrelated donor. For each direction, subtract the matched-control score from the patched score. Average the two within a group before passing the resulting group effects to the existing production calibration. The ten groups are the independent development units. The primary planned validation size is 20, with predeclared checks at 10 and 15. The loss allowance and impact limit are both 0.25 nats. The reference and candidate effect floors are 0.5 and 0.4 nats. Exact-fixture agreement is disabled for this ordinary-rule study.

Each branch starts a fresh local process with the registered CUDA bfloat16 adapter. The script checks 12 uncached forwards per direction, both shams, hook restoration, and every reference-repeat arm. The records are local development evidence. The held-out split was never opened or scored.

## Results

The three CUDA processes completed 720 uncached model forwards and measured 480 arms. Both shams and hook restoration passed on every input and branch. The 160 reference-repeat arm values matched exactly. Mean development loss was 3.60 nats. The group loss and candidate-effect standard deviations were 4.12 and 1.60 nats, respectively.

| Planned groups | No-loss passes | Loss interval coverage | Candidate interval coverage | False blocks at the boundary |
|---:|---:|---:|---:|---:|
| 20 (primary) | 0/128 | 94.53% | 92.97% | 2.34% |
| 10 | 0/128 | 91.41% | 89.06% | 2.34% |
| 15 | 0/128 | 92.97% | 92.97% | 3.91% |

All reversed-effect trials avoided a pass, and all missing-input trials were inconclusive. The ordinary rule failed its 80% no-loss pass requirement at every planned size. The prior single-direction study measured a 5.17-nat loss standard deviation on a different development cohort. This comparison does not isolate the effect of reciprocal averaging. [Frozen inputs](freeze.json) · [Calibration output and branch digests](calibration.json)

All 12 study tests passed, including the offline replay of the archived measurements. The focused SQLite, PostgreSQL, and Chromium regression passed 44 tests, including ten study tests, with three optional model cases skipped. The collector, integration, and pilot regression passed 36 tests. Its two optional live Qwen3 cases passed separately on the pinned cache.

Gate 3 requires both ordinary calibration and authenticated independent approval before the Neutrino held-out challenge. The challenge must retain the changed, unchanged, and incompatible-candidate outcomes and their independent reproduction. Gate 4 also requires independent collector qualification and deployment and pilot evidence. The [signed Part 20 NO-GO](../part20/gate4-no-go.json) and its artifact digests passed offline verification during this follow-up.

## Reproduce the calibration

Copy `freeze.json`, `reference.json`, `reference_repeat.json`, and `candidate.json` into a new directory. Run from the repository root with the backend environment active. The score stage does not load weights or use a network service.

```powershell
python -m scripts.neutrino_reciprocal_calibration score --output <development-directory>
python -m pytest -q backend/tests/test_neutrino_reciprocal_calibration.py
```

To collect fresh measurements against the staged checkpoints, use the Neutrino CUDA environment with the pinned local cache and the two-entry development registry. Use an empty output directory. Run `freeze` with `--output`, `--cache`, and `--registry`, then run `measure` with the same arguments and a separate `--role` for each of `reference`, `reference_repeat`, and `candidate`. Run `score` after all three finish. The commands refuse to overwrite evidence files.

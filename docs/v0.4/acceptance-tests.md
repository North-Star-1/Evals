# v0.4 acceptance and release record

[Execution guide](context.md) · [Tracking](../../tasks/todo.md) · [Reference case R1](experiment-protocols.md) · [Pilot kit](../v0.3/pilot-kit.md)

These are planned checks. Linked tests provide starting fixtures. Add the described regressions where the current tests do not cover them. Passing the original tests alone cannot close a case.

## Baseline commands

From the application repository root use a test environment with the server, test, postgres and forensics extras, Python Playwright and Chromium. Install the frontend and shared dependencies with Bun. Confirm the repository root has node_modules/yaml/browser/index.js. Use only a disposable PostgreSQL database. Set EVALS_TEST_POSTGRES_DSN and EVALS_TEST_OTELCOL in the test environment as described in the [README](../../README.md). Set EVALS_TEST_CHROMIUM if the Playwright default executable differs. Never put credentials in the record.

```powershell
$env:HF_HUB_CACHE = (Resolve-Path data/m3-hf-cache).Path
$env:HF_HUB_OFFLINE = "1"
$env:EVALS_TEST_TRAINED_GPT2 = "1"
$env:OMP_NUM_THREADS = "2"
.venv/Scripts/python.exe -m pytest -q -rs backend/tests/
bun test frontend/tests/ shared/tests/
.venv/Scripts/python.exe -m backend.core.reference_suite
```

The cache path above is the existing GPT-2 profile. For two-model testing, stage both pinned snapshots in an approved cache, set `HF_HUB_CACHE` to that directory, and also set `EVALS_TEST_TRAINED_QWEN=1`. Require an external worker with the same target settings and database as the API. Review skipped cases even on a zero exit code. Each model has a separate test switch.

Set `EVALS_TEST_V04_REFERENCE=1` for the trained discovery and held-out reference cases in `backend/tests/test_v04_reference.py`. The test retains the selected cell, group effects, exclusions, and trace locators in its JUnit report. The fixture's capital labels were checked against the [Spanish National Geographic Institute gazetteer](https://www.ign.es/web/en/datos-geograficos/paises-capitales).

## Cases

<a id="a01"></a>
### A01 · Baseline and reproducible setup

[Part 01](context.md#part-01) · [Starting test](../../backend/tests/test_monorepo_layout.py)

Use a clean checkout with the frontend YAML dependency installed. Enable trained, browser, collector and disposable database profiles.

**Pass when** — Record the 673 backend and 83 Bun baseline, all skip reasons and 16 synthetic checks separately. Newly added tests increase the expected count.

<a id="a02"></a>
### A02 · Benchmark execution and promotion

[Part 02](context.md#part-02) · [Starting test](../../backend/tests/test_benchmark_registry.py)

Try the synthetic BE2 arithmetic pair under MI1 and causal-restoration-v1. Repeat with two actors and a historical draft. Then run genuine BE2.

**Pass when** — No text-only case can promote MI1. A fully verified BE2 rerun can qualify. Missing, altered and mismatched references fail closed.

<a id="a03"></a>
### A03 · Evidence classification

[Part 03](context.md#part-03) · [Starting test](../../backend/tests/test_investigation_findings.py)

Create a behavioral comparison, an observation and a controlled intervention. Remove the sham or expire an artifact after review.

**Pass when** — UI, API and export agree on underlying claim scope. No behavioral L3. Failed control blocks mechanism support. Prior review stays traceable.

<a id="a04"></a>
### A04 · Correct bundle export

[Part 04](context.md#part-04) · [Starting test](../../backend/tests/test_phase1_phase2_api.py)

Export the second of two plans as JSON and ZIP, verify offline, tamper with an artifact and repeat under another tenant.

**Pass when** — Selected model, revision, plan and digests match. Tampering fails. Unauthorized access is denied. No model replay is claimed from reading files.

<a id="a05"></a>
### A05 · Statistical validity

[Part 05](context.md#part-05) · [Starting test](../../backend/tests/test_multi_model_forensics.py)

Pass one prompt with 24 cells, duplicated seeds, a near-zero denominator and a known set of independent group effects through aggregation.

**Pass when** — One prompt yields no interval. Seeds leave independent count unchanged. Undefined restoration preserves raw scores. Repeated bootstrap runs match.

<a id="a06"></a>
### A06 · Approved runtime registry

[Part 06](context.md#part-06) · [Starting test](../../backend/tests/test_forensics_api.py)

Configure two tenant-scoped targets. Change one tokenizer revision after queueing and request an unavailable hook.

**Pass when** — Only approved targets appear. Stale or unsupported selections fail with a reason before inference. Legacy environment setup still works.

<a id="a07"></a>
### A07 · Trained Qwen reference

[Part 07](context.md#part-07) · [Starting test](../../backend/tests/test_trained_checkpoint_worker.py)

On each pinned trained CPU model compare direct inference, sham and residual patch. Inject a hook failure then repeat the baseline.

**Pass when** — Same-profile baseline and sham agree within tolerance. Record post-failure cleanup, shapes, profile and any model-specific limitations.

<a id="a08"></a>
### A08 · Device selection and budgets

[Part 08](context.md#part-08) · [Starting test](../../backend/tests/test_investigation_interventions.py)

Test exact limit, over-limit, timeout and unavailable GPU. If CUDA is offered repeat the reference workflow on that profile.

**Pass when** — No unauthorized fallback. Child exits after timeout. Peak usage and exclusions are retained. A requested GPU profile requires separate evidence.

<a id="a09"></a>
### A09 · Durable diagnostic execution

[Part 09](context.md#part-09) · [Starting test](../../backend/tests/test_investigation_queue_recovery.py)

Submit twice with one key, close the browser, stop a worker mid-grid, restart both processes, then retry and cancel another run.

**Pass when** — One initial receipt, no duplicate effects, committed cells survive, missing work is explicit, retry has a source link and stale writes fail.

<a id="a10"></a>
### A10 · Frozen diagnostic plans

[Part 10](context.md#part-10) · [Starting test](../../backend/tests/test_intervention_protocol.py)

Round-trip a historical plan and a multi-token diagnostic. Score “ New York” by summing direct per-step conditional log probabilities.

**Pass when** — Legacy digest is unchanged. Score matches within the declared tolerance. Multi-token foil cannot silently become a single logit.

<a id="a11"></a>
### A11 · Architecture and tokens

[Part 11](context.md#part-11) · [Starting test](../../backend/tests/test_investigation_browser_contract.py)

Open both tokenizers in Chromium. Inspect spaces, special tokens, unequal lengths, a redacted span and a missing layer.

**Pass when** — Token indices and model metadata agree with the worker. Ambiguous alignment needs explicit correction. Unavailable values are never displayed as zeros.

<a id="a12"></a>
### A12 · Layer and residual inspection

[Part 12](context.md#part-12) · [Starting test](../../backend/tests/test_forensics_api.py)

Render the actual keyed capture response and a row-array fixture. Switch to a different run before an earlier request resolves.

**Pass when** — The 768-element legacy fixture displays one layer with count 768. No stale, invented or unapproved neuron values appear.

<a id="a13"></a>
### A13 · Prediction evolution

[Part 13](context.md#part-13) · [Starting test](../../backend/tests/test_phase2_diagnostics.py)

Compare the last projected layer to direct inference on two trained checkpoints. Supply an incorrect final normalization in a test double.

**Pass when** — Candidate probabilities and top prediction match on supported profiles. Incompatible projections carry a warning and cannot support a prediction claim.

<a id="a14"></a>
### A14 · Attention and MLP inspection

[Part 14](context.md#part-14) · [Starting test](../../backend/tests/test_multi_model_forensics.py)

Inspect an approved head row and MLP output, then repeat with attention unavailable and raw export denied.

**Pass when** — Permitted rows sum to one within tolerance and future positions remain masked. Unavailable signals have reasons. Module patches never claim individual head edits.

<a id="a15"></a>
### A15 · Heatmap to follow-up

[Part 15](context.md#part-15) · [Starting test](../../backend/tests/test_frontend_api.py)

Use Chromium with the trained worker to run R1. Reload, use keyboard selection, open a validation draft and then expire its source.

**Pass when** — The same signed cell and exact score reopen with a source digest. Expiry blocks a new supported claim. A failed cell is distinct from a zero.

<a id="a16"></a>
### A16 · Dataset and template workflow

[Part 16](context.md#part-16) · [Starting test](../../backend/tests/test_datasets_and_templates.py)

Sample twice with the same seed. Change the template and try placing variants of one country pair in both splits.

**Pass when** — Sample and original plan stay stable. Group overlap, unauthorized data and ambiguous token mappings are rejected.

<a id="a17"></a>
### A17 · Controlled validation

[Part 17](context.md#part-17) · [Starting test](../../backend/tests/test_intervention_reproduction.py)

Exercise matched positive, reversed, null, missing-arm, failed-sham and unstable-gap cases on separate groups.

**Pass when** — Preserve individual measurements and exclusion reasons. No invalid group contributes to a supported claim. Display counterexamples and coverage.

<a id="a18"></a>
### A18 · Live benchmark collectors

[Part 18](context.md#part-18) · [Starting test](../../backend/tests/test_reference_suite.py)

Execute each of the four live scopes and independently recompute metrics from retained observations. Disable one required collector.

**Pass when** — The four reports distinguish scope and model outcome. Missing collector yields unavailable. Full MI1 and MI3 remain unpromoted. All synthetic references still pass.

<a id="a19"></a>
### A19 · Findings and linked replay

[Part 19](context.md#part-19) · [Starting test](../../backend/tests/test_investigation_findings.py)

Have a different reviewer open the exact revision, rerun, record disagreement and verify the exported manifest. Edit the author draft.

**Pass when** — Both reviews and runs remain linked. A new draft cannot replace the approved regression source. An expired arm prevents new verification.

<a id="a20"></a>
### A20 · Release investigation

[Part 20](context.md#part-20) · [Starting test](../../backend/tests/test_pilot_browser.py)

Repeat R1 end to end on both trained CPU profiles, rerun mandatory suites and rehearse a disabled profile with historical reads.

**Pass when** — Each target has complete evidence, explicit limits and independent review. Record a separate pilot status and list all unqualified profiles.

## Release record

For each case enter candidate SHA, test date, tester role, device profile, command or browser steps, actual result, evidence location and remaining limitations. Use pass, fail, blocked or skipped. A mandatory blocked or skipped case keeps the decision open. Optional CUDA applies only if advertised. Historical audit results never automatically close a release case.

| Gate | Required evidence | Initial decision |
|---|---|---|
| Integrity | A01–A05 and before/after defect reproductions | Pending |
| Runtime | A06–A10 with two trained CPU identities | Pending |
| Explorer | A11–A15 with browser and measurement records | Pending |
| Reproduction | A16–A20 with independent reviewer decision | Pending |
| v0.3 external pilot | Separate worksheet and participant record | Pending separately |

A release reviewer checks open defects, unavailable profiles, supported method versions, protected historical reads and rollback evidence. Keep a failed model or method disabled and publish the precise qualification scope. Both trained CPU targets are mandatory for the v0.4 decision.

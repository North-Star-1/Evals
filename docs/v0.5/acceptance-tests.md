# Acceptance tests

[Execution sequence](context.md) · [Evidence checklist](../../tasks/v0.5-todo.md)

Each case requires a positive path and a negative or boundary observation. Retain exact source commit, configuration, fixture, profile, logs and result digest. A missing prerequisite is an open case. A correctly returned inconclusive decision can satisfy a negative test.

## A01

**Baseline.** Pin integrated source, document v0.4.1 schemas and preserve legacy goldens. Read old plans, reviews, decisions and exports byte-for-byte.

Read a historical contract and rerun receipt with the new reader. Compare their serialized digests to pinned goldens. Keep production activation disabled if the source eligibility fixture is absent.

| Cases | Automated evidence |
|---|---|
| A01-01 and A01-02 | Verify ancestry of the v0.4.1 pin, read the historical plan schemas and reject unknown protocols or incomplete signed source records. |
| A01-03 | Open and reopen a disposable copy of the historical SQLite store. Compare raw plan, contract, review, rerun receipt and decision responses and stored digests. |
| A01-04 | Verify the original unsigned v0.4 and HMAC-signed v0.4.1 ZIPs against manifests anchored by the historical build. Compare raw JSON and all ZIP member bytes with the current reader. The HMAC verifier rejects the wrong key. |
| A01-05 and A01-06 | Verify complete signed test evidence offline and reject conflicting project or checkpoint identities, missing arms, generic random-control substitution, mismatched donors and failed reproduction. |
| A01-07 through A01-09 | Reject direct readout replacement, enforce review expiry at the boundary and verify detached signatures against separate trust roots. History and legacy HMAC verification remain available. |
| A01-10 | The same authenticated compile request fails for a missing package and for a synthetic package, with zero contract, subscription or idempotency writes. Removing the archive after approval also blocks activation without changing the signed history. |

The automated cases use disposable stores and isolated test signers. Authoritative source evidence for the trained GPT-2 reference is still open. The read-only reference verifier confirmed 160 arm measurements, zero repeat and sham deltas, and recorded that independent review is pending.

Run the focused checks from the repository root.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part01_baseline.py backend/tests/test_v05_part01_v041.py backend/tests/test_v05_part01_source.py backend/tests/test_v05_part11_compiler.py backend/tests/test_gpt2_capital_reference.py backend/tests/test_governance_hardening.py backend/tests/test_trained_checkpoint_worker.py
```

Observed on Windows, Python 3.10 and SQLite, at integration base `4179ddda72969f5681c526ec90f936453e8a0a9f` with the Part 01 and governance working-tree changes.

| Check | Result |
|---|---|
| Focused command above | 83 passed, 2 trained GPT-2 worker cases skipped. Report `part01-acceptance.xml`, SHA-256 `3159083d61dfc7efeb9b86ff5240e1ed228b2ad8d7ae3f35e1320cf73a710eb9`. |
| `python -m pytest -q -rs backend/tests` | 796 passed, 20 opt-in or environment-dependent skips. The six previous GPT-2 fixture errors are resolved by stubbing the current model loader. |
| `python -m pytest -q -rs 'backend/tests/test_v04_reference.py::test_reference_discovery_to_held_out_validation[gpt2]' backend/tests/test_trained_checkpoint_worker.py` | 13 passed with the pinned offline GPT-2 cache, `EVALS_TEST_TRAINED_GPT2=1` and `EVALS_TEST_V04_REFERENCE=1`. This run includes the two trained worker cases skipped above. |
| `python -m pytest -q -rs 'backend/tests/test_v04_reference.py::test_reference_discovery_to_held_out_validation[qwen]'` | 1 passed with the pinned offline Qwen cache, `EVALS_TEST_TRAINED_QWEN=1` and `EVALS_TEST_V04_REFERENCE=1`. |
| `python -m pytest -q -rs backend/tests/test_investigation_browser_contract.py` with installed Chrome | 3 passed. |
| `bun test frontend/tests/ shared/tests/` | 85 passed. |
| Retained v0.4 exports | All four original GPT-2 and Qwen ZIPs verified against `data/v04-baseline/reference-export-digests.json`. |

## A02

**Version store.** Add family and lineage migrations. Upgrade populated SQLite and PostgreSQL twice. Reject cycles and cross-tenant parents.

Attempt to attach a parent from another tenant and a descendant as its own ancestor. Both transactions must leave the original graph intact.

The [A02 integration suite](../../backend/tests/test_v05_part02_lineage.py) runs four scenarios on each engine. It opens a populated pre-migration schema, runs two upgrades and compares the stored project, version, idempotency and outbox rows byte-for-byte. It verifies ordered parent reads, distinct alias IDs with identical artifact digests, clean rejection of missing and out-of-scope parents and both direct and indirect cycles. Two independent application connections also race to register the same version with different parent orders. The winning order and its single receipt persist.

The focused command passed 23 tests without skips on Windows, Python 3.10, SQLite and PostgreSQL 17.6. Set `EVALS_TEST_POSTGRES_DSN` to a disposable database to include the live PostgreSQL cases.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part02_lineage.py backend/tests/test_v05_registration_dispatch.py backend/tests/test_postgres_queue.py backend/tests/test_db_migrations.py
```

The test run used integration base `4179ddda72969f5681c526ec90f936453e8a0a9f` with the Part 02 changes in the working tree. The focused report `part02-acceptance.xml` has SHA-256 `e528dea74a8735821b56e2ff75e8692bacf9f71ae6bfc56bf80a9b302adae230`. A local wheel build confirmed that the packaged migration initializes both lineage tables.

The full backend run with PostgreSQL and Chrome enabled passed 811 tests, with 13 opt-in trained-model and external collector cases skipped. The frontend and shared Bun suites passed 85 tests.

## A03

**Compositions.** Register base, fine-tune, quantized and LoRA fixtures. Changing adapter order, scaling or tokenizer changes identity. Wrong base fails.

Apply two adapters in opposite orders. Even if a particular numeric output agrees, the composition records must differ.

The [A03 suite](../../backend/tests/test_v05_part03_compositions.py) passed all 30 cases across SQLite and PostgreSQL 17.6. It registers and reopens all four composition kinds. Two rank-one adapter fixtures produce the same additive output in both orders and retain distinct content digests. Independent changes to scale, merge state, tokenizer bytes, special tokens, chat template, adapter weights and training or quantization recipe each change content identity. Alias and precision-only changes retain it. The suite also verifies that wrong parents, mismatched base or adapter weights, an incorrect derived revision, undeclared or changed files, and quantization hidden in a base config fail without partial writes. An unqualified quantizer remains readable and its registration event carries an inference-unavailable reason.

The focused run on Windows and Python 3.10 passed 50 tests with two trained cases skipped. Run with a disposable PostgreSQL DSN to exercise both engines.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part03_compositions.py backend/tests/test_v05_part02_lineage.py backend/tests/test_v05_registration_dispatch.py backend/tests/test_approved_model_registry.py backend/tests/test_gpt2_capital_reference.py
```

The run used integration base `4179ddda72969f5681c526ec90f936453e8a0a9f` with the Part 03 changes in the working tree. The focused report `part03-acceptance.xml` has SHA-256 `b87b156fad5458685cf28119e8bf4e7bd91fa8b10b261c1ceb4c4a2185c27b55`. The full backend run with PostgreSQL and Chrome enabled passed 841 tests with 13 opt-in cases skipped. The frontend and shared suites passed 85 tests.

Five separate offline GPT-2 and Qwen cases passed for the existing trained registry and paired-checkpoint paths, including the two cases skipped in the focused run. The LoRA order test uses a deterministic numeric fixture. Part 04 tracks execution qualification of composite checkpoints.

## A04

**Capability proofs.** Probe approved profiles. Tamper after queueing and confirm zero observations. Unsupported kernels and absent CUDA show reasons.

Change a staged file after submission. Confirm that the claim fails before the first scored cell and that no silent device fallback occurs.

The [A04 suite](../../backend/tests/test_v05_part04_capabilities.py) passed all 13 cases. SQLite and PostgreSQL both retained real worker proofs for a small, locally edited GPT-2 fixture after reopening. The same artifact produced distinct CPU and CUDA probe records. CUDA was explicitly unavailable and never used CPU fallback.

The suite verifies independent operation permissions and budgets, registered and probing states, lifecycle persistence, and failure before exposure for changed bytes, revoked rights, a changed worker identity or a damaged proof. A real paired run retained three distinct branch receipts with the expected forward counts despite seeded response, activation and score caches. Missing provenance, a cached score with no fresh forward, and attempted KV cache use all failed with no published measurements.

The focused run used Windows, Python 3.10 and PostgreSQL 17.6. Set `EVALS_TEST_POSTGRES_DSN` to a disposable database for the live PostgreSQL case.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part04_capabilities.py backend/tests/test_v05_registration_dispatch.py backend/tests/test_v05_paired_verification_worker.py backend/tests/test_v05_verification_holdout.py backend/tests/test_v05_production_paired_inference.py backend/tests/test_gpt2_capital_reference.py
```

The focused result was 41 passes and three opt-in trained cases skipped. All three ran successfully in a separate five-case offline GPT-2 and Qwen run. The focused report `part04-acceptance.xml` has SHA-256 `a72dafa9383d8e5436db8b2ff287b445e72bd7d79bb88c8cc6ec472ab5921230`.

The full backend run on integration base `4179ddda72969f5681c526ec90f936453e8a0a9f` and the Part 04 working tree passed 854 tests with 13 opt-in cases skipped. PostgreSQL and Chrome were enabled. The frontend and shared suites passed all 85 tests. The packaged wheel initialized the capability and receipt tables from migration 0003.

## A05

**Compatibility.** Build metric preflight and budget estimates. Same-index unrelated layers fail. Text-only comparisons survive an unmapped site.

Use a tokenizer split at the scored position and an apparently matching layer index. Require a reason for each rejected metric and a cost estimate for each eligible one.

All 20 cases in the [A05 suite](../../backend/tests/test_v05_part05_compatibility.py) passed across SQLite and PostgreSQL. Tests independently recompute the alignment and report digests, verify UTF-8 offsets and the exact leading space in a label, and check unmapped heads, ambiguous roles and unrelated layers. A split tokenizer leaves decoded text eligible and makes a required intervention inconclusive at preflight. Multi-token labels remain eligible under explicit sequence scoring. The suite also checks ordered CKA rows, all three branches, control forwards, attention and projection costs, memory and aggregate limits, and stale capability proofs.

The preflight tests fail if a model loader is invoked. The signed worker regression also fails if an over-budget pair reaches its loading process. The focused run passed 37 tests, with three opt-in trained cases skipped.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part05_compatibility.py backend/tests/test_v05_part04_capabilities.py backend/tests/test_v05_production_paired_inference.py backend/tests/test_gpt2_capital_reference.py
```

The focused run used Windows, Python 3.10 and PostgreSQL 17.6 with a disposable database, on integration base `4179ddda72969f5681c526ec90f936453e8a0a9f` and the Part 05 working tree. Its report `part05-acceptance.xml` has SHA-256 `0227a10a9e1d3b9d2c8500bca396ad86cbeadadf1a022bc5e4c5b6036c613f30`.

All three trained cases passed with the pinned offline snapshots. Both unchanged CPU pairs retained the alignment digest and the 72-forward budget for two groups. The GPT-2 and Qwen cross-architecture challenge declined the internal mapping before scoring. The trained report `part05-trained.xml` has SHA-256 `61fe082aeb0f5effedcaf27f1d27c5a6d373af18ea104477de3cdc7c7c65bdcf`.

With PostgreSQL and Chrome enabled, the full backend suite passed 874 tests with 13 opt-in cases skipped. The frontend and shared suites passed all 85 tests.

## A06

**Parent and children.** Freeze paired plans and submit group shards. Duplicate requests return one receipt. A conflicting payload returns 409.

Reuse the same event key concurrently and compare receipts. Confirm that a changed candidate under the same manual key cannot inherit the first result.

The [A06 suite](../../backend/tests/test_v05_part06_submission.py) races registration delivery and manual requests through separate API connections on SQLite and PostgreSQL. It verifies one parent, one ordered child set and one complete holdout allocation. The fixture interleaves inputs from two semantic groups and uses two repetitions. Every branch retains the same group membership, input order, scoring events and eight measurement arms. A valid changed candidate under the original manual key returns `409 idempotency_conflict`.

The join tests accept out-of-order arrivals and reject duplicate, omitted and mismatched cells. A replacement signed dataset and altered or missing child manifests reject the run before exposure. Migration tests reopen populated stores with the former required subscription column and verify preserved records and foreign keys. A queued parent without a frozen plan fails before exposure.

The linked-rerun cases retain the plan digest and allocate new parent, child and execution IDs. The local tiny GPT-2 test performs fresh inference for both executions. Three separate offline trained cases passed on the pinned GPT-2 and Qwen snapshots. The unchanged pairs each produced six successful shards and three fresh branch receipts. GPT-2 and Qwen refused an unmapped internal site across architectures. The trained report `part06-trained.xml` has SHA-256 `43eb445d4e92c22acb154834feba1d72a452394bb05841e82b3d227eda6a259f`.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part06_submission.py
```

All 14 A06 cases passed in the full backend run on Windows, Python 3.10 and PostgreSQL 17.6. With PostgreSQL and Chrome enabled, the full backend suite passed 888 tests with 13 opt-in cases skipped. The report `part06-backend.xml` has SHA-256 `dc0f531ed821cd1b5a56a07a5db71cbca4d003939eee2e56384b286c7fe865a4`.

The packaged wheel initialized the plan and child tables from migration 0004. The frontend and shared suites passed all 85 tests.

## A07

**Recovery.** Fence attempts, persist partial work and cancel children. Kill a worker between arms, restart and prove no duplicate contribution.

Terminate a worker after it commits one group. Deliver its final write after a successor owns the lease. The stale write must leave the group count unchanged.

The [A07 suite](../../backend/tests/test_v05_part07_recovery.py) kills a worker process after a group commits, then races two successor connections. The new lease retains the original execution and committed group. The old token cannot add a cell or finish the execution. A companion case kills the worker after it starts a second group, checks that the original run is interrupted, and submits a linked rerun with fresh child IDs and an empty measurement journal.

The suite also checks heartbeat renewal, bounded retry backoff, legacy running rows without leases, cancellation before exposure and during an active shard, and termination of orphaned inference processes. It verifies that cancellation preserves the completed shard and rejects subsequent writes. A real local GPT-2 test cuts delivery after a durable group commit and compares the recovered rows and ordered reduction with an uninterrupted linked run.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part07_recovery.py
```

All 13 A07 cases passed on Windows, Python 3.10 and PostgreSQL 17.6. The focused report `part07-acceptance.xml` has SHA-256 `a741ba7abc3528815ec443c959ede12fb974fe4d233a97bbc840944a8559b0c5`. The packaged wheel initialized migration 0005 from the archive. All 85 frontend and shared tests passed.

All three offline trained regressions passed on the pinned GPT-2 and Qwen snapshots. Both unchanged pairs completed through the cell journal, and the cross-architecture case rejected the unmapped internal site. The report `part07-trained.xml` has SHA-256 `f834df89b8939871793f8ec4409b414592d1d1ac8e00cb2e93ed6e20397b23ad`.

With PostgreSQL and Chrome enabled, the full backend suite passed 901 tests with 13 opt-in cases skipped. All 13 A07 cases passed in that run. The report `part07-backend.xml` has SHA-256 `7c74f64aedf13ef112714f248dbdb4969016db54352bc47df0cf2d1487a1b093`.

## A08

**Behavioral comparisons.** Measure text, probabilities, margin and prediction trajectories. Check direct logits, whitespace, multibyte offsets and multi-token labels.

Score a leading-space target independently. Compare the multi-token sequence score to the sum of teacher-forced conditional log probabilities.

The [A08 suite](../../backend/tests/test_v05_part08_behavioral.py) checks durable job submission, concurrent idempotency, tenant-scoped reads, lease expiry and rejection after a checkpoint approval changes. A labeled fixture independently checks correct-to-wrong and wrong-to-correct flips and the eligible denominator. The divergence test recomputes the full-distribution value independently and rejects top-k inputs.

The local GPT-2 case uses an explicit byte-level tokenizer so ` Paris` and `Paris` have different IDs. It compares queued greedy output, target probabilities, logit margins, final projections and teacher-forced sequence scores against direct inference. It checks the country token's UTF-8 offset after `café`, a multi-token sum and mean contrast, and stable row pagination after publication. The sequence comparison also retains measurable rows when its required single-token trajectory is unavailable.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part08_behavioral.py backend/tests/test_v05_part05_compatibility.py
```

All 31 focused tests passed on Windows with Python 3.10 and PostgreSQL 17.6, including all 11 A08 cases. The focused report `part08-acceptance.xml` has SHA-256 `e8ee244fe7cd4dd756ffc200a71e8127663a46148d7fb529d8520e872334ba6f`. The packaged wheel initialized migration 0006. All 85 frontend and shared tests passed.

All three pinned offline GPT-2 and Qwen paired-inference regressions passed after the shared adapter changes. The report `part08-trained.xml` has SHA-256 `f4e25c122a1d3240621d10fbe821e0e2bb629905df8764e6dde938ff51ed3454`.

With PostgreSQL and Chrome enabled, the full backend suite passed 912 tests with 13 opt-in cases skipped. All 11 A08 cases passed in that run. The report `part08-backend.xml` has SHA-256 `ac4599b5906617137262335fdeaf56bf3b2ba605baee40196e0ad6bde59c7e98`.

## A09

**Representation comparisons.** Add cosine, CKA and attention. Test known matrices, orthogonal transforms, shuffled samples, zero variance, padding and missing heads.

Require CKA near one for a nonconstant matrix and an orthogonal transform. Use a fixed asymmetric shuffled fixture with a known lower value. Constant rows must produce an unavailable result.

The [A09 suite](../../backend/tests/test_v05_part09_representation.py) checks unit cosine, opposite and orthogonal vectors, zero norms and mismatched widths. Its CKA fixtures check an orthogonal transform near one, a fixed shuffled value of `19/37`, constant-row exclusion, and rejection of reordered or duplicate sample identities. It also checks nested group scopes and their repeat and shuffled controls.

Attention fixtures verify normalized common keys, reject future and padding mass, and keep valid heads when another runtime head is missing. Both database engines record explicit reasons for unmapped heads and invalid padding. A local GPT-2 pair with changed weights independently reproduces the reported cosine and nonzero masked attention divergence from direct inference. The paged report leaves the existing release decision byte-for-byte intact.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part09_representation.py backend/tests/test_v05_part08_behavioral.py backend/tests/test_v05_part05_compatibility.py
```

All 39 focused tests passed on Windows with Python 3.10 and PostgreSQL 17.6, including all eight A09 cases. The focused report `part09-acceptance.xml` has SHA-256 `0f3e48392c55562596ceaab6f90da3d70bfa2b55cd7603e5a831963acaede479`. The packaged wheel includes the representation collector. All 85 frontend and shared tests passed.

All three pinned offline GPT-2 and Qwen paired-inference regressions passed after the shared capture changes. Both pinned snapshots also passed a CPU smoke check for residual capture, causal attention masking, fresh forwards and hook cleanup. The paired-inference report `part09-trained.xml` has SHA-256 `ecfdc4ec23734c265d0ba08c2115214b87481faed97192c404ddba63cc050c67`.

With PostgreSQL and Chrome enabled, the full backend suite passed 920 tests with 13 opt-in cases skipped. All eight A09 cases passed in that run. The report `part09-backend.xml` has SHA-256 `4728292312422507f91a185737c622ba2ad117afd91070c5ec87da5d428ef3be`.

## A10

**AD3.** Run a trained pair and independent repeat. Rebuild each metric from retained rows. Reject supplied-array-only promotion.

Remove the repeat from a valid bundle. Require refusal of live AD3 qualification even when both task scores match.

The [A10 suite](../../backend/tests/test_v05_part10_ad3.py) trains a small GPT-2 reference on fixed examples and fine-tunes a derivative. It checks the collector on disjoint prompts, compares its Wasserstein and CKA scores against direct inference, and independently reruns the same scope before promotion. The equal-score case rejects a removed repeat and a repeat with missing CKA operands even after the row and report digests are rebuilt. The suite also rejects reordered sample identity, wrong-method dispatch, missing rights, supplied arrays, self-review and a different reviewer attempting to claim the reproduction.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part10_ad3.py backend/tests/test_v05_part07_recovery.py
```

The combined run passed 19 tests on Windows, Python 3.10, SQLite and PostgreSQL 17.6. Gate 2 recovery resumed from a committed cell and matched the uninterrupted run. The report `part10-gate.xml` has SHA-256 `52ce3c661a0fa35405a8224e8fb8c1dfdd88cdf477437481b64752298a77251c`. Set `EVALS_TEST_POSTGRES_DSN` to a disposable database for the PostgreSQL cases.

The trained fixture measured candidate target-probability Wasserstein-1 of approximately `3.72e-5` and full-scope CKA of `0.482`. The reference repeat had Wasserstein-1 of zero. Both task accuracies were zero, and the reviewer reproduced the measured failure and qualified the collector.

The full backend run passed 926 tests with 13 opt-in skips. The report `part10-backend-final.xml` has SHA-256 `92cd019a7bbdba6bae12b0176dd8a3b4c4b815a4f15fd76d1b50db577f5e6a3a`. The offline regression run separately passed all three pinned GPT-2 and Qwen checks, including the incompatible cross-architecture pair. The frontend and shared suites passed all 85 tests.

## A11

**Contract compiler.** Generate typed versions from eligible revisions. Reject replacement, disagreement, stale evidence, self-approval and mutation after signing.

Attempt approval against an older review digest after disagreement. Preserve the old decision and refuse fresh activation.

The [compiler suite](../../backend/tests/test_v05_part11_compiler.py) verifies exact typed protocol fields, signed investigation and retained citation identity, concurrency, immutable version bytes, independent approval and stale-source refusal. The stale-approval case keeps an earlier signature readable, refuses approval of the reviewed successor and refuses activation of the previously approved version. The registration suite checks the measured reference and family binding, and the recovery suite checks that a disagreement after the model forwards prevents publication.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part11_compiler.py backend/tests/test_v05_part01_source.py backend/tests/test_gpt2_capital_reference.py backend/tests/test_v05_registration_dispatch.py backend/tests/test_v05_subscription_provisioning.py backend/tests/test_v05_paired_verification_worker.py backend/tests/test_v05_part07_recovery.py
```

The focused run passed 97 tests on Windows, Python 3.10, SQLite and PostgreSQL 17.6. The report `part11-acceptance.xml` has SHA-256 `133dbc89d25925fc58189e2e4087bdb338196ef1ed03467533f3f4ccb00ec9fc`. Set `EVALS_TEST_POSTGRES_DSN` to a disposable database for the PostgreSQL cases.

The full backend run passed 937 tests with 13 opt-in skips. The report `part11-backend.xml` has SHA-256 `5e0cf3c02ee36471e6dc77c1396413cefffbffd9223d04ae6f3ba96833018061`. All three pinned offline GPT-2 and Qwen regressions and all 85 frontend and shared tests passed in separate runs.

## A12

**Paired inference.** Run complete within-checkpoint interventions. Test nulls, reversals, control failures, near-zero gaps, missing groups and duplicate seeds.

Duplicate a seed and remove a required control. The extra row must never restore group coverage. Keep valid negative effects in the estimate.

The [A12 suite](../../backend/tests/test_v05_part12_paired.py) verifies signed effects in both directions, zero and near-zero clean gaps, inclusive control tolerance, common group exclusions and an empty eligible set. It covers duplicate seeds in a signed plan, repeated and missing cells, a missing control, and refusal of a forged aggregate at publication. The live case runs the registered GPT-2 reference and its fresh repeat against a locally fine-tuned derivative and checks the retained arms and proof identities.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part12_paired.py backend/tests/test_v05_part06_submission.py backend/tests/test_v05_part07_recovery.py backend/tests/test_v05_production_paired_inference.py
```

Set `EVALS_TEST_POSTGRES_DSN` to a disposable database for the PostgreSQL cases. Set `EVALS_TEST_TRAINED_GPT2=1`, `EVALS_TEST_TRAINED_QWEN=1` and `HF_HUB_CACHE` to run the pinned offline model cases.

The focused run passed all 44 tests on Windows, Python 3.10, SQLite and PostgreSQL 17.6, including all three pinned model cases. The report `part12-acceptance.xml` has SHA-256 `9c2847533f19546baac9cf6ce74c5d42517dc159c68187ba4f247af92abbcf42`. All 85 frontend and shared tests passed.

The full backend run passed 947 tests with 13 opt-in skips. The report `part12-backend.xml` has SHA-256 `fba1a35a648178ce484699e9a92b59725d27069a2a8adceb5202084489de8cea`.

## A13

**Decision engine.** Freeze margins, power and calibration study. Verify boundary examples, exact repeats, invalid signatures, mixed outcomes and empty required sets.

Test loss intervals touching the threshold on either side. Missing common identity must prevent reliance even when one component claims a breach.

The [A13 suite](../../backend/tests/test_v05_part13_decisions.py) covers both inclusive loss boundaries, strict candidate direction, reproducible calibration, holdout separation and impact limits. It checks exact repeat approval, baseline floors, missing arms, invalid signatures, mixed outcomes, duplicate and empty required sets, and an observed breach with incomplete common identity. The API tests also verify idempotent publication and that review withdrawal and signer revocation preserve the historical report and end reliance.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part13_decisions.py backend/tests/test_v05_part11_compiler.py backend/tests/test_v05_part12_paired.py backend/tests/test_v05_production_paired_inference.py
```

Set `EVALS_TEST_POSTGRES_DSN` to a disposable database for the PostgreSQL cases. The pinned offline regressions also use `HF_HUB_CACHE`, `EVALS_TEST_TRAINED_GPT2=1` and `EVALS_TEST_TRAINED_QWEN=1`.

The focused run passed all 58 tests on Windows, Python 3.10, SQLite and PostgreSQL 17.6, including all three pinned model regressions. The report `part13-acceptance.xml` has SHA-256 `f5b87e211de8b146dba4fe7be627105a0e4f2a2b7a1d5d0f9486a15b5ba219fa`. All 85 frontend and shared tests passed.

The full backend run passed 965 tests with 13 opt-in skips. The report `part13-backend.xml` has SHA-256 `c8e308faa47577a8f5fb33f9b5f55dfddc272e4659d4e4a7b238fc3646e882a6`.

## A14

**Continuous triggers.** Implement subscriptions and outbox. Race two schedulers, redeliver registration, pause a subscription and check catch-up and CI deduplication.

Restart between registration commit and event delivery. Confirm one run per subscribed candidate, no unrelated family dispatch and visible skipped schedule slots.

The [A14 trigger suite](../../backend/tests/test_v05_part14_triggers.py) reopens the control database after registration commit and before delivery, races independent application instances, and checks subscription history, replacement, skipped slot ranges, frozen membership, proof deadlines, and fresh execution IDs in later slots. Its CI cases exercise concurrent redelivery and reject mismatched repository, head, artifact, and contract set. The [signed decision test](../../backend/tests/test_v05_part13_decisions.py) verifies that CI runs require a matching event, that the signature covers the workflow and head, and that revoking a grant ends reliance on the original signed report.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part14_triggers.py backend/tests/test_v05_part13_decisions.py backend/tests/test_v05_registration_dispatch.py backend/tests/test_v05_verification_holdout.py backend/tests/test_v05_production_paired_inference.py
```

Set `EVALS_TEST_POSTGRES_DSN` for the PostgreSQL cases. Set `HF_HUB_CACHE`, `EVALS_TEST_TRAINED_GPT2=1`, and `EVALS_TEST_TRAINED_QWEN=1` to include the pinned offline checkpoints.

All 54 focused tests passed on Windows with Python 3.10, SQLite, and PostgreSQL 17.6, including all three pinned checkpoint regressions. The report `part14-acceptance.xml` has SHA-256 `b1c7dbc4d49607d4848d20b048f9a61b7c9fd32336514a569af3f948b74e06af`. All 85 shared and frontend tests passed.

The full backend run passed 987 tests with three opt-in skips for the live OpenTelemetry collector and the two complete v0.4 reference dataset runs. The report `part14-backend.xml` has SHA-256 `ff464b2067ef76394ac97f3b37b1f3606edf7dca42a08ad7b031d80edebcf720`.

## A15

**Reference workflow.** Build finding wizard, comparison view and signed bundle. In a browser complete A/B, A/A′ and C. Independent verifier reproduces decisions and rejects tampering.

Run the challenge below with real worker receipts and independent agreement. Compare recomputed per-arm values before comparing the verdict.

## A16

**Drift dashboard.** Add timeline, heatmap, history and evidence links. Reopen after restart with keyboard only. Confirm expired and missing cells never render as zero.

Navigate from CI to a failed group, revoke raw access, then reload. Verify that aggregate navigation remains usable without protected bytes.

## A17

**AD1, BE3 and BE1.** Deliver three separate collector registrations and held-out live reports. Fail leakage, invalid confidence and missing intervention arms independently.

Retain separate negative reports for calibration leakage, an omitted confidence label and a missing paraphrase. None may be promoted by an unrelated scorer.

## A18

**OB4 and DX2.** Measure streamed timing and usage, verify known pricing, then replay a local reference offline. Reject invented cost and unavailable replay inputs.

Deny outbound calls for replay. Remove one dependency and require an explicit prerequisite error. A separate priced run must retain the original tariff.

## A19

**SDK, CLI and Actions.** Ship schemas, client, trusted Action and extension conformance kit. Verify four exit codes, stale SHA, wrong candidate, revoked key and denied plugin operations.

Simulate a changed PR head between submission and publication. Require a failed check and no auto-merge. Verify CLI behavior for a timed-out request.

## A20

**Release rehearsal.** Run full suites, migration and rollback, isolation, resource and independent reference checks. Publish a profile matrix with omissions and a signed go/no-go record.

Disable the new producers, restore a populated backup and reopen old and new history. Require dated independent evidence, measured resource limits and a list of unsupported profiles.

## Reference experiment

1. **Reference A.** Stage openai-community/gpt2 at `607a30d783dfa663caf39e06633721c8d4cfcd7e` with its pinned tokenizer, eager CPU float32, evaluation mode and cache off. Use the France/Italy capital example and leading-space labels for discovery only. Use versioned, disjoint development and validation country groups with verified token mappings and predeclared matched donors. Record seeds, environment and file digests.
2. **Find a testable effect.** On development groups select one nonterminal MLP output at a mapped country position. Measure the candidate-vs-foil margin under matched patch and control interventions. Exclude direct readout replacement under v0.4.1. Freeze the hypothesis and sample before validation. Seek independent rerun, agreement and separate contract approval. If no eligible effect survives, record the null and stop qualification.
3. **Changed B.** Create a derived GPT-2 snapshot with a controlled attenuation of the selected MLP output projection weights and bias at the frozen site. Freeze layer, scaling factor, recipe, file hashes and predicted margin loss before held-out scoring. Keep architecture, tokenizer and inference settings fixed. Require a measured behavioral shift on preregistered examples and a reproducible matched effect loss beyond D. This is a sensitivity control for a known edit. It cannot establish natural fine-tune prevalence. If either outcome fails, report it and use new untouched validation groups for any redesigned experiment.
4. **Unchanged A′.** Register a distinct lineage record with identical bytes, force fresh execution and require PASS. Confirm no cached result supplied the control. Test a second independent job with a missing arm to ensure hash equality alone cannot pass.
5. **Incompatible C.** Explicitly challenge the contract with Qwen/Qwen2.5-0.5B at `060db6499f32faf8b98477b0a26969ef7d8b9987`. Expect INSUFFICIENT EVIDENCE before internal comparison with tokenizer and architecture reasons. Normal GPT-2 subscriptions must skip unrelated families.
6. **Independent check.** A second engineer opens the exact revision, verifies signatures offline, recomputes decisions and reruns A/B and A/A′ from authorized inputs. Preserve both results and disagreement. Require B BLOCK, A′ PASS and C INSUFFICIENT EVIDENCE as measured release evidence. Record actual outcomes separately from these expectations.

## Release record

Attach the exact candidate and control manifests, signed report IDs, independent comparison, measured profile matrix and outstanding exclusions. Use the [PRD release criteria](../../EVALS_PRD_v0.5.md) for the final decision.

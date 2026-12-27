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

The [A15 workflow suite](../../backend/tests/test_v05_part15_workflow.py) runs the browser against FastAPI with separate test author and approver credentials. It compiles from an exact finding revision, registers derivative and alias lineage, checks an incompatible candidate without holdout exposure, and downloads all three signed decisions. The offline tests verify the release and approval signatures, recompute the paired observations, reject changed evidence, and compare genuine separate worker receipts from the test executor at each arm before checking the verdict.

```powershell
python -m pytest -q -rs backend/tests/test_v05_part15_workflow.py backend/tests/test_v05_part14_triggers.py backend/tests/test_v05_part13_decisions.py backend/tests/test_v05_production_paired_inference.py backend/tests/test_pilot_browser.py
```

Set `EVALS_TEST_POSTGRES_DSN` for PostgreSQL and `EVALS_TEST_CHROMIUM` for the browser. Set `HF_HUB_CACHE`, `EVALS_TEST_TRAINED_GPT2=1`, and `EVALS_TEST_TRAINED_QWEN=1` for the pinned checkpoint regressions.

The focused run passed 45 tests on Windows with Python 3.10, SQLite, PostgreSQL 17.6, Chromium, and the pinned checkpoints. The report `part15-final-acceptance.xml` has SHA-256 `c6d4b563a9fab1dbac6944a446733df74c1b6899b58e07045c0b9cb1bdd57990`. All 86 shared and frontend tests passed.

Two production-worker rehearsals ran the exact staged GPT-2 derivative on four development groups with explicit parent lineage and a temporary development-only activation cap of 250,000. Both measured a mean loss of 0.569717 nats and a mean absolute unpatched margin shift of 0.438026 nats. A separate comparison joined the 96 retained arm scores by branch, cell, and arm. The maximum absolute difference was zero and the six worker receipts were distinct. The runs used the isolated test authority and left the held-out challenge unscored. The JSON evidence has SHA-256 `e85c17815caf713902432da6f2777b3c7dca9cf89affa1412bd271fb5ce6bf1b` and `dc9e197ad6f3caa7fabbf4e429aebe8754a52c4ec5c8b438fb388d0a2ae370b5`, respectively.

The supplemental pinned Qwen challenge passed. It checked the registered GPT-2 and Qwen bytes, recorded family, architecture, and tokenizer mismatches, and created no holdout reservations or worker execution. The report `part15-pinned-qwen.xml` has SHA-256 `94ca9db1b01b591709f60c52f53861363598b933781a1bb83d95434f9b07da22`.

The full backend run passed 995 tests with three opt-in skips for the live OpenTelemetry collector and the two complete v0.4 reference dataset runs. The supplemental Qwen case ran separately. The report `part15-final-backend.xml` has SHA-256 `ab99d15b357d17a84f199c6d3431efd68c15ff8dcbae7f501fe14f9bfb94c3b3`.

**Trained development follow-up.** Freeze seven new country groups before inference and combine their measurements with the four retained groups. The added groups produced 168 arm scores from the staged GPT-2 reference, reference repeat, and derivative. The resulting 11-group study satisfied the sample minimum. Reference repeat noise was zero and the boundary false-block rate was 1.56%. The no-loss pass rate was 2.34% against the required 80%. The ordinary decision rule failed qualification and the exact fixture rule qualified. The calibration digest is `sha256:a58da023fd2cedd6b7355bf74d52f8f35ea9ffcf180414359acc8bc021b26e54`. The freeze and measurement file SHA-256 digests are `9c2e07ab4c88218e1221ffcd28b6676bcd8f4b0dd2b9dee1572f9919343e30e2` and `42ba7842c203c169c0e5f637fcd946557cec2d487e2f7ed82d8daf7aad81ee9f`.

The signed contract can now approve `paired_activation_limit` independently of the single-reference source budget. The existing source plan permits 16,384 activation elements, and the ten-input paired run needs 92,160. The worker still enforces both operator caps. Tests cover the legacy fallback, the approved budget reaching the worker, and rejection when a stricter operator cap applies.

After the budget change, 83 focused backend tests passed across SQLite and PostgreSQL, including the Chromium reference workflow and pinned checkpoint cases. All 86 shared and frontend tests passed. The report `part15-qualification-tests.xml` has SHA-256 `8905881a6ca043dcbae5c704d47eac570c97043a1ac6b86879193f82ef0c2295`.

**Neutrino-8B is the selected Gate 3 reference.** On revision `83680bf550cb5e2b4c5a03b72697a882db859aa9`, Investigation run `db051117-40d2-4923-9325-32700748ae5b` retained two ablation prompt pairs. All 12 files matched their investigation export manifest. The export has no signature. The saved Investigation workspace contained no registered model versions, capability proofs, finding reviews, mechanistic contract versions, verification runs, or signed decisions at the read-only audit. [Neutrino capability review](capability-review.md)

The focused registry, compatibility, and reference workflow regression passed 29 tests using SQLite, PostgreSQL, and Chromium, with three trained GPT-2 or Qwen cases deselected. The report `part15-neutrino-gate-pg-tests.xml` has SHA-256 `0c99ee3c6e538210876dfa28d19c5be8f0d62e6196eddbecc0d1a9b366bbd2ae`.

Two fresh CUDA bfloat16 Neutrino processes measured the eight patch and control arms at a frozen layer 8 MLP site on five development groups. A separate numerical join matched 40 arm values with zero maximum difference. Both shams passed in every group. The reference and repeat records have SHA-256 `49f7c2158b45830f80bb94f1c69eb009fcccbb2df5e02880ba3ea34d32361a2f` and `feee7110d861d81bd0124e0ecc9d9d2e8384e10dcf18d54526ac12eb5180036e`. These runs used the local native loader. No changed checkpoint or held-out groups were scored.

The production registry then accepted the pinned native container and issued an eligible CUDA bfloat16 intervention proof after 12 fresh forwards. The production paired worker registered a separate unchanged alias and evaluated a development fixture with three distinct worker receipts and 12 forwards per branch. All eight arm scores agreed across the branches. The paired test ran with a 12,288 MiB host memory ceiling on the 8 GiB CUDA device. The test used disposable review credentials. Gate 3 still requires a changed candidate, qualifying Neutrino calibration, authenticated independent approval, and held-out results.

The final harness run passed four CUDA tests and 22 CPU regression tests, with five environment-dependent CPU skips. The SHA-256 digests are `c47b5362f3d225f9342bd753d10325ca032c5f67516914ecc3f1c4b98aeb7ab2` for `neutrino-runtime-final.xml` and `9d99404c5af1239725978b21b198a9ca5d4907f4a25f79ad878e3a4a1e6c8171` for `neutrino-harness-regression-final.xml`. [EVALS Codex harness queue](../../EVALS-Codex-Harness/EVALS_QUEUE.md)

The controlled Neutrino derivative halves 8,192 packed float32 scales in layer 8 `mlp.down_proj`. Its container digest is `sha256:b1569654ad9c7b85ae21aee3f618f10579cfa707b2a3ff100cd16fea42342a48`. The byte audit verified the declared edit, the remaining container bytes, and the pinned reference.

The Neutrino calibration measured ten frozen development groups. Mean effect loss was 3.5125 nats and mean absolute unpatched margin shift was 0.134375 nats. All 80 reference and repeat arm values matched exactly, and both shams passed in every group and branch. At the 0.25-nat allowance, the ordinary rule had a 0% no-loss pass rate against the required 80%. Its boundary false-block rate was 7.03%. The exact-fixture rule qualified. The calibration digest is `sha256:107fba0ecd30bf193dd3ae863ae70fc6be30a4610f123312d87ba40ce0dc4a83`.

The production registry accepted derivative revision `local-sha256-357a8f51de4e0f89a9022dd2def3b298059e0bc78b4d586735dc13406d9f3162` with `derived_from` lineage and returned an eligible intervention proof after 12 fresh forwards. The proof record SHA-256 is `97b0e0e53f99e82372994d735108f9716912d9df74e09a8f772cc6332aa21848`. The registry and capability regression passed 30 tests with 18 environment-dependent skips.

The development-only power follow-up evaluated 10, 15, and 20 planned groups at the same 0.25-nat allowance and 0.4-nat positive candidate effect. Each study had 0% no-loss power. The observed loss standard deviation was 5.17 nats. A marginal normal approximation gives 3,359 groups for the loss bound alone under that variance and margin. This estimate describes the power gap. The current protocol supports at most 20 groups and no change to the reviewed release policy was made. The diagnostic JSON SHA-256 is `6eb149dafb538bda7913ad4a9e2e7c421f57a7d6d0f75314379f06203921437b`.

## A16

**Drift dashboard.** Add timeline, heatmap, history and evidence links. Reopen after restart with keyboard only. Confirm expired and missing cells never render as zero.

Navigate from CI to a failed group, revoke raw access, then reload. Verify that aggregate navigation remains usable without protected bytes.

Six A16 cases passed. SQLite and Postgres both retained separate original and rerun decisions while counting repeated publications once. Chromium reopened the exact decision and group after an API restart. The suite also verified tenant isolation and unavailable values for pending and expired evidence. [Part 16 tests](../../backend/tests/test_v05_part16_drift.py)

The Chromium revocation exercise used a repository-bound CI trigger and the resulting signed `BLOCK` publication link from the local API. It opened a failed group by keyboard, displayed its three branches, removed the candidate's export right, and reloaded with the same operator credentials. The raw view, CI run details, progress, and bundle no longer returned protected measurements. The group's signed loss and decision history remained accessible.

The focused JUnit file `part16-verified.xml` has SHA-256 `874695974612a9336ae758bb2d91581e3fdd53ac80dc80b29f8bfa4718e4a077`. The combined backend regression passed 44 tests and skipped one optional trained GPT-2 test. Its JUnit file `part16-complete-final.xml` has SHA-256 `cbe4564ba4e8afff316006c1f73706d42a389ea10533e532c6e920c2193cddd6`. All 86 frontend and shared tests passed.

## A17

**AD1, BE3 and BE1.** Deliver three separate collector registrations and held-out live reports. Fail leakage, invalid confidence and missing intervention arms independently.

Retain separate negative reports for calibration leakage, an omitted confidence label and a missing paraphrase. None may be promoted by an unrelated scorer.

The local checkpoint worker ran all three protocols on Qwen3-0.6B at `c1899de289a04d12100db370d81485cdf75e47ca` in CPU float32. Each ran fresh reference, reference-repeat, and candidate forwards on the same pinned checkpoint. The registrations remain drafts pending independent review.

| Method | Held-out reference measurements | Retained reports |
|---|---|---|
| AD1 | Four clean calibration groups froze a maximum L2 norm threshold of 45.1771. Held-out sensitivity was 4/4 and false alarms were 2/4. | [Held-out and calibration](evidence/part17/ad1-held-out.json), [Calibration leakage refusal](evidence/part17/ad1-calibration-leakage.json) |
| BE3 | Brier score 0.4809 on six examples. All six confidences were in the top bin with mean confidence 0.9859 and accuracy 3/6. Four bins had no observations. | [Held-out](evidence/part17/be3-held-out.json), [Omitted confidence label refusal](evidence/part17/be3-omitted-confidence-label.json) |
| BE1 | Three groups with all nine arms retained. Paraphrases changed two answers and deliberate errors changed none. Exact final-answer accuracy was zero across the frozen one-token arms. | [Held-out](evidence/part17/be1-held-out.json), [Missing paraphrase refusal](evidence/part17/be1-missing-paraphrase.json) |

The negative reports retain the rejected registration and the separate attempt to promote a live report with another method's worker run. The registry refused each attempt. The test suite also exercises a linked synthetic reproduction through separately authenticated test actors. [Part 17 tests](../../backend/tests/test_v05_part17_collectors.py)

The focused live test passed. Its local JUnit file `part17-live.xml` has SHA-256 `419a98331bd0588a5d8e2ba4da117a317a1e16e18c306c58a791f6795a8e4679`. An archive check also reproduced AD1 counts, BE3 confidence and Brier metrics, and BE1 paired changes from the retained observations on all three worker branches.

The SQLite and PostgreSQL regression passed 75 tests. It skipped the opt-in live case, which passed in the separate run. The regression JUnit file `part17-regression.xml` has SHA-256 `88b1b7740fd2938eab48edde7e7df01c8d70d6a2bf300bc7b0864a74818f0790`.

## A18

**OB4 and DX2.** Measure streamed timing and usage, verify known pricing, then replay a local reference offline. Reject invented cost and unavailable replay inputs.

Deny outbound calls for replay. Remove one dependency and require an explicit prerequisite error. A separate priced run must retain the original tariff.

The OB4 profile used the pinned local Qwen3-0.6B checkpoint on CPU float32 with two PyTorch threads, six measured requests, and three warm-up requests excluded from the measured totals. The priced run recorded 50 input tokens, 24 output tokens, and zero cached tokens. Its frozen benchmark tariff calculated $0.000292 for measured requests. A second live run kept cost unknown. Re-checking the priced report after replacing the source tariff recovered the original rates and charge.

| Latency in the retained priced run | p50 | p95 |
|---|---:|---:|
| First token | 992.7 ms | 1013.1 ms |
| Inter-token gap | 965.4 ms | 1113.7 ms |
| Request duration | 3857.8 ms | 4197.2 ms |

[Priced stream report](evidence/part18/ob4-priced.json) · [Unpriced stream report](evidence/part18/ob4-unpriced.json)

DX2 reproduced exact input and output tokens and exact layer-12 residual activation digests at the last prompt token across three cases. The maximum activation error was 0 against the 0.000001 tolerance. Replay reproduced the reference model's `FAIL` under the frozen final-answer rule. The guarded replay completed with zero network attempts. Separate exercises refused a missing `safetensors` binary, a loopback connection attempt, and an edited input in the reference bundle. [Replay bundle](evidence/part18/dx2-reference.json) · [Replay result](evidence/part18/dx2-result.json) · [Refusals](evidence/part18/dx2-refusals.json) · [Local registry fixture](evidence/part18/checkpoint-registry-fixture.json)

The live suite passed three tests. Its local `part18-verified.xml` SHA-256 is `3485b7bffcc154691767e6a8edf2ac5fbacb1bd11d91b6fe34a8bd63759dc597`.

The regression run passed 94 tests on SQLite and PostgreSQL and skipped the separately run live case. The local `part18-regression.xml` SHA-256 is `176e5fcf3affe6f3e9076ab7cb3e85a180def0b7e9ca8f10e7fa40434a9c8cb7`. The final focused contract checks passed three tests, including changed dependency bytes at the same version. The `part18-contract-final.xml` SHA-256 is `82cd4789694417895db1241b992b2d63c2a0a29e6270016d17943b7421800e8d`.

## A19

**SDK, CLI and Actions.** Ship schemas, client, trusted Action and extension conformance kit. Verify four exit codes, stale SHA, wrong candidate, revoked key and denied plugin operations.

Simulate a changed PR head between submission and publication. Require a failed check and no auto-merge. Verify CLI behavior for a timed-out request.

The CLI returned 0, 1, and 2 for current signed `PASS`, `BLOCK`, and `INSUFFICIENT EVIDENCE` releases from the local API. Polling past the deadline returned 3 and preserved the original receipt and idempotency key. The tests rejected a signed decision for another candidate and a revoked trust key. They also verified offline bundle recomputation and typed SDK registration, dataset selection, and comparison submission.

The GitHub simulation used real EVALS trigger admission, worker fixtures, and publication. A stable pull request head received success. When the PR head changed after submission, the Action published failure on the tested SHA. The simulated API observed only pull request reads and status writes. Tests also verified that the CI role could not read another actor's event or the raw verification run, and that revoking its binding denied further event reads.

The conformance kit checked repeated observations, denied operations, budget exhaustion, unsupported profiles, invalid inputs, tampered reductions, digest mismatch, and timeouts. The built wheel supplied the SDK, three schema files, and the example extension. An offline installation ran the packaged example successfully. [Integration guide](sdk-and-ci.md) · [A19 tests](../../backend/tests/test_v05_part19_integration.py)

The focused suite passed 10 tests on SQLite and PostgreSQL. The local `part19-verified.xml` SHA-256 is `b0e138e6e78129d6639ddfed25e1cd122eb5ffd5b3ae7f9d55ee1c72c1d79136`. The regression passed 75 tests with one optional trained GPT-2 test skipped. The `part19-regression.xml` SHA-256 is `567d28ee782a587d0c85469cf7ab56d13062bffe97af7a373dad74235f735337`.

## A20

**Release rehearsal.** Run full suites, migration and rollback, isolation, resource and independent reference checks. Publish a profile matrix with omissions and a signed go/no-go record.

Disable the new producers, restore a populated backup and reopen old and new history. Require dated independent evidence, measured resource limits and a list of unsupported profiles.

The SQLite rehearsal upgraded a populated archive made by the pinned v0.4.1 reader, backed up the migrated database, and restored it to a fresh file. The restore preserved the legacy decision and finding history byte-for-byte, the frozen plan, and a synthetic signed v0.5 decision. The archived reader reopened the legacy decision from a separate restored copy. While paused, the current service retained a queued comparison and signed aggregate history, denied cross-tenant reads, blocked producers and fresh bundle signing, and prevented fresh reliance on the retained decision. A bundle exported before the pause still recomputed offline. [SQLite rollback](evidence/part20/sqlite-rollback.json)

The PostgreSQL rehearsal upgraded a database with a legacy project, created a populated backup and a separate restore with database templates, and reopened the legacy decision and modern signed report. The paused service denied new publication. The rehearsal used disposable databases and a fixture artifact store. [PostgreSQL rollback](evidence/part20/postgres-rollback.json) · [Recovery guide](release-rehearsal.md)

The monitored Qwen3 CPU run used 3,311 MiB peak sampled process-tree RSS and measured a 384.9 ms p50 first token. The five-test Neutrino CUDA run used 9,734 MiB peak sampled process-tree RSS and 4,675 MiB peak whole-device VRAM on the 8,188 MiB device. Its three development branches completed 36 fresh forwards. The archived Qwen3 DX2 reference replayed three exact matches with zero activation error. These observations cover the recorded local profiles. [Profile matrix](evidence/part20/profile-matrix.md) · [Archived reference replay](evidence/part20/archived-reference-replay.json)

The final full backend suite passed 1,018 tests with 18 documented skips. The separate full run with live Qwen3 collectors and replay enabled passed 1,017 tests with 16 skips. The focused A20 suite passed three tests, the Neutrino CUDA suite passed five, and the local OpenTelemetry collector test passed. The normal frontend command passed 62 tests and the shared suite passed 24. The wheel contained the release verifier, migrations, schemas, and extension example. [Run summaries and skip reasons](evidence/part20/test-results.json)

Gate 4 is **NO-GO**. Neutrino’s ordinary calibration still has 0% no-loss power at 10, 15, and 20 planned groups against the 80% requirement. The trained held-out outcomes need an authenticated independent reviewer and approval. Independent collector qualification and pilot evidence also remain open. A local rehearsal key signed the disposition and its evidence inventory. Offline verification checked the signature and all referenced artifact digests. [Signed disposition](evidence/part20/gate4-no-go.json) · [Rehearsal public key](evidence/part20/rehearsal-public-key.txt) · [Reference prerequisites](evidence/part20/reference-prerequisites.json)

## Reference experiment

1. **Reference A.** Stage openai-community/gpt2 at `607a30d783dfa663caf39e06633721c8d4cfcd7e` with its pinned tokenizer, eager CPU float32, evaluation mode and cache off. Use the France/Italy capital example and leading-space labels for discovery only. Use versioned, disjoint development and validation country groups with verified token mappings and predeclared matched donors. Record seeds, environment and file digests.
2. **Find a testable effect.** On development groups select one nonterminal MLP output at a mapped country position. Measure the candidate-vs-foil margin under matched patch and control interventions. Exclude direct readout replacement under v0.4.1. Freeze the hypothesis and sample before validation. Seek independent rerun, agreement and separate contract approval. If no eligible effect survives, record the null and stop qualification.
3. **Changed B.** Create a derived GPT-2 snapshot with a controlled attenuation of the selected MLP output projection weights and bias at the frozen site. Freeze layer, scaling factor, recipe, file hashes and predicted margin loss before held-out scoring. Keep architecture, tokenizer and inference settings fixed. Require a measured behavioral shift on preregistered examples and a reproducible matched effect loss beyond D. This is a sensitivity control for a known edit. It cannot establish natural fine-tune prevalence. If either outcome fails, report it and use new untouched validation groups for any redesigned experiment.
4. **Unchanged A′.** Register a distinct lineage record with identical bytes, force fresh execution and require PASS. Confirm no cached result supplied the control. Test a second independent job with a missing arm to ensure hash equality alone cannot pass.
5. **Incompatible C.** Explicitly challenge the contract with Qwen/Qwen2.5-0.5B at `060db6499f32faf8b98477b0a26969ef7d8b9987`. Expect INSUFFICIENT EVIDENCE before internal comparison with tokenizer and architecture reasons. Normal GPT-2 subscriptions must skip unrelated families.
6. **Independent check.** A second engineer opens the exact revision, verifies signatures offline, recomputes decisions and reruns A/B and A/A′ from authorized inputs. Preserve both results and disagreement. Require B BLOCK, A′ PASS and C INSUFFICIENT EVIDENCE as measured release evidence. Record actual outcomes separately from these expectations.

## Release record

Attach the exact candidate and control manifests, signed report IDs, independent comparison, measured profile matrix and outstanding exclusions. Use the [PRD release criteria](../../EVALS_PRD_v0.5.md) for the final decision.

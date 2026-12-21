# Execution guide · Continuous Model Verification

[Product requirements](../../EVALS_PRD_v0.5.md) · [Acceptance cases](acceptance-tests.md) · [Checklist](../../tasks/v0.5-todo.md)

The initial v0.5 branch point is `af7c8cc`. The continuous verification branch was merged into `integration/v0.5-governance-hardening` at `4179ddd`. Preserve the separate release and pilot records. The [architecture audit](architecture.md) identifies the original seams and ownership.

## Part 01 baseline and handoff

The integration branch contains the pinned v0.4.1 source `56225d316ab079a0664d3afcf99c6279cae5e25d`. The compatibility tests generate goldens in isolated copies of the original v0.4 and v0.4.1 source before opening the resulting SQLite history in the current build. They retain source SHA, byte lengths and SHA-256 digests. The tested working tree includes uncommitted governance changes and Part 01 changes.

| Interface | Format and verification |
|---|---|
| Frozen diagnostic plan | `diagnostic-v2` in `backend/core/diagnostic_experiments.py`. Validation binds discovery run, plan version, selected cell and artifact digest, dataset, layer, component and token roles. The schema carries ranked selection, planned groups, stopping rule, reverse control and strength settings. Eligibility checks require retained measurements for planned controls. |
| Legacy history | The existing Risk Contract, finding review, rerun receipt and campaign decision formats remain readable with their original IDs, revisions and serialized bytes. `FindingReview` omits unset expiry and empty rerun links on legacy records. Timed agreements are checked against the current clock for new reliance. |
| Legacy exports | Unsigned and HMAC `evals-bundle-v2` exports retain the manifest and member bytes. The default run and bundle views preserve v0.4 serialization. Use `include_epistemic_status=true` for the expanded view. An original ZIP is checked by SHA-256. A fresh ZIP can have different container timestamps. |
| Signed source eligibility | `capital-source.v1` binds the project, finding revision, current independent agreement, frozen plan and pinned checkpoint to the reference and linked rerun receipts. Verify the detached Ed25519 signature using tenant-scoped keys supplied separately. Both receipts must retain all eight arms, including the same-role unrelated donor, both shams, reverse and half strength. |
| Redaction and cost evidence | `backend/core/investigation_redaction.py` applies export redaction. `backend/core/forensics_budget.py` records pass counts, estimated memory and empirical duration and peak RSS when samples exist. Unmeasured timing stays unavailable. Redaction, archive integrity and measured resource use have separate checks. |

The focused Part 01, compiler, authenticated-reference and worker suites passed 83 tests on Windows, Python 3.10 and SQLite. The two opt-in trained GPT-2 worker tests passed in a separate run. The pinned GPT-2 and Qwen baseline references both passed offline on CPU. The tests cover direct replacement, missing measurements, wrong donor, expiry, changed signatures or trust roots, conflicting signed identities and missing source at compile and activation. See the [A01 evidence](acceptance-tests.md#a01) for commands and results.

The local GPT-2 reference archive verified 160 arm measurements across ten groups and two runs. Its review intake still awaits an authenticated independent agreement and an authoritative signed package. The successful authenticated API test uses isolated actors, a test signing key and stubbed inference. The compiler and activation path reject a missing package and a package labeled synthetic. Track v0.4.1 Gate 4 and the external pilot in the [upstream release record](../v0.4.1/release-evidence.md).

## Part 02 version store and handoff

The control-plane migration creates tenant- and project-scoped model families and backfills existing family IDs from preserved model version records. Older registrations retain their original bytes and receipts. Their histories show an empty parent list when no lineage was recorded.

`POST /v1/model-versions` accepts an optional ordered `parents` list with `version_id` and `relationship` on each entry. The supported relationships are `derived_from` and `alias_of`. Parents must already exist in the same tenant and project. An alias has its own version ID and can share the parent's artifact digest. The parent list is immutable after registration. Family, version, edges, outbox event and idempotency receipt commit together.

Read the ordered parents with `GET /v1/model-versions/{version_id}` and the family history with `GET /v1/projects/{project_id}/model-families/{family_id}`. Older registration requests and receipts keep their existing shape.

The [A02 suite](acceptance-tests.md#a02) ran against populated SQLite and PostgreSQL stores. It verifies two upgrades, byte preservation, ordered parents after reopening, duplicate delivery, concurrent registration, tenant and project isolation, and rejection of missing parents and cycles.

## Part 03 composition identity and handoff

The operator registry accepts explicit base, fine-tuned, quantized and ordered LoRA compositions. The version record retains the composition, file hashes and requested execution profile. Derived checkpoints use `local-sha256-<digest>` revisions. The lineage ID and requested profile remain separate from the artifact digest. A legacy or explicit base retains the canonical file-map digest.

Registration verifies the staged inventory and the declared base against the scoped lineage. A fully unmerged LoRA stack also verifies the base model weights against the recorded base inventory. Aliases preserve artifact identity. Adapter order and scaling, merge state, tokenizer assets, weights and recipe digests change content identity.

Registration retains compositions even when their execution profile is unavailable. See the [operator manifest](model-versioning.md#part-03-composition-manifest) and [A03 evidence](acceptance-tests.md#a03).

## Part 04 capability proofs and handoff

The registration dispatcher runs a bounded local probe on the approved CPU float32 profile. It measures behavioral scoring, activation capture and intervention separately. Proofs bind the registered artifact and operation to the runtime, worker implementation, hardware, hook locations and cache policy. The control plane persists the proof and registration event together. Read historical measurements at `GET /v1/model-versions/{version_id}/capability-proofs` and operation state at the sibling `capability-status` endpoint.

Paired verification requires an eligible intervention proof. The worker rechecks current operator rights, checkpoint bytes and profile before exposing holdout inputs. It observes direct model forwards with KV caching disabled and records fresh branch receipts. Missing provenance, cached measurements and reused receipts fail without publishing scores. Candidate rights and profile are checked again before publication.

Base checkpoints and local fine-tuned checkpoints with plain weights can qualify on CPU float32. Unqualified precision, CUDA, quantization kernels and LoRA stacks retain explicit unavailable reasons. Part 05 consumes the operation proof and its profile when planning metric compatibility. See the [probe protocol](model-versioning.md#part-04-operation-probes) and [A04 evidence](acceptance-tests.md#a04).

## Part 05 compatibility and handoff

The read-only comparison preflight checks two registered checkpoints in one project. It returns a decision and estimate for each requested metric. The report binds current operation proofs, the ordered sample, scoring events, UTF-8 token offsets, site maps and resource limits. Internal comparison requires a shared artifact basis and matching topology and normalization. Text compatibility can remain available when the internal mapping fails.

The resource estimate accounts for the reference, fresh reference repeat and candidate, including control arms, projections, attention and representation storage. The signed paired worker checks compatibility before model loading and retains the alignment digest and estimate with its measurements. See the [preflight API](checkpoint-comparison.md#part-05-preflight-api) and [A05 evidence](acceptance-tests.md#a05).

## Part 06 parent plans and child shards

Registration dispatch and `POST /v1/verifications` commit the parent, frozen plan, whole-group child manifests and holdout reservations together. A manual request pins the contract ID, version and digest and the candidate model version. Concurrent replay returns the original receipt. Reusing the manual key for a changed payload returns `409 idempotency_conflict`.

`GET /v1/verifications/{run_id}/plan` returns the ordered shard manifests and their statuses. The parent digest binds the signed source, dataset and template versions, approved checkpoint identities and runtimes, and the ordered cells. All three roles use the same groups, controls and scoring events. The worker checks the plan before holdout exposure and joins results by cell, group, input, repetition and seed before reducing. A dropped, duplicated or mismatched row prevents publication.

A manual `rerun_of` or `POST /v1/verifications/{run_id}/rerun` can link to a completed execution of the same plan. The rerun creates a new parent receipt, child IDs and execution receipts while keeping the original plan digest. The shared holdout remains scoped to fixture surveillance. Migration 0004 preserves earlier parent records. A queued record without a frozen plan is rejected at claim. See the [submission API](continuous-verification.md#part-06-submission-api) and [A06 evidence](acceptance-tests.md#a06).

All 14 A06 cases passed across SQLite and PostgreSQL. Three additional tests passed with the pinned offline GPT-2 and Qwen snapshots.

## Part 07 recovery and cancellation

Migration 0005 adds durable worker attempts and accepted cell measurements. The local paired worker renews its lease while it runs. Every cell starts with a committed marker before the first forward pass. It contributes exactly once after the worker verifies all arms, fresh forwards and hook cleanup and commits the complete cell. Accepted rows are ordered by the frozen child and cell manifests at reduction.

After lease expiry or transient delivery failure, a successor resumes the same execution only when every started cell has a committed result. It gets a fresh attempt token and skips accepted cells. Retries wait one and then two seconds, with up to three attempts in total. Loss during an unfinished cell interrupts the execution and keeps its accepted rows. A linked rerun starts a fresh execution for that holdout. An old running record without a lease is interrupted on recovery.

`POST /v1/verifications/{run_id}/cancel` fences the current attempt. The worker stops its inference subprocess, and the subprocess also guards against supervisor death. Completed child shards and accepted cells remain readable through `GET /v1/verifications/{run_id}/plan` and `/progress`. Cancelling before first exposure releases the unused holdout reservation. See the [recovery API](continuous-verification.md#part-07-recovery-api) and [A07 evidence](acceptance-tests.md#a07).

All 13 A07 cases passed across SQLite and PostgreSQL, including a local GPT-2 run that resumed from a committed group and reproduced the uninterrupted result.

## Part 08 behavioral comparisons

`POST /v1/checkpoint-comparisons` queues an idempotent exploratory run with the Part 05 preflight pinned. The local worker evaluates the reference, independent reference repeat and candidate with the same ordered examples and seeds. It checks the approved checkpoint bytes and proofs before execution and before publishing. Use the run URL for metric availability and `/results` for the ordered measurement rows and digests.

The worker measures greedy decoded text, exact-answer accuracy and both flip directions, target probabilities, candidate margin, teacher-forced sequence scores, full-distribution Jensen–Shannon divergence and aligned prediction trajectories. Exact target text and UTF-8 locators are retained with labeled scores. Trajectory points require final projections to agree with direct inference. Accuracy uses one eligible unit per labeled example across complete, consistent repetitions. See the [behavioral run API](checkpoint-comparison.md#part-08-behavioral-runs) and [A08 evidence](acceptance-tests.md#a08).

All 11 A08 cases passed across SQLite and PostgreSQL. The local GPT-2 case checked the queued measurements against independently computed logits, greedy tokens and multi-token conditionals.

## Part 09 representation comparisons

The checkpoint comparison worker now measures residual cosine and norm changes, centered linear CKA and per-head attention divergence. The same frozen site and sample map drives all three branches. Results retain aligned locators, activation digests and normalized attention rows. Zero vectors, constant CKA rows, unmatched samples, invalid masks and missing heads carry explicit reasons.

The CKA report includes nested sample counts, the independent reference repeat, a deterministic shuffled-row control and warnings for small or high-dimensional samples. Attention verifies shared unmasked key indices, padded positions and the causal mask before computing Jensen–Shannon divergence. Representation comparisons use the exploratory report and result endpoints. See the [representation run API](checkpoint-comparison.md#part-09-representation-runs) and [A09 evidence](acceptance-tests.md#a09).

All eight A09 cases passed across SQLite and PostgreSQL. The local GPT-2 pair checked cosine and masked attention against direct inference on a changed checkpoint and retained the existing release decision.

## Part 10 AD3 checkpoint drift

Register an AD3 version with `POST /benchmarks`. Use `id=AD3`, `collector=checkpoint-ad3.v1` and `scorer_version=drift-delta-v1`. Supply the comparison request, its preflight digest, the digest of the canonical examples, and the digest of `["held_out", ordered_distinct_group_ids]`. Pin the minimum candidate accuracy and absolute reproduction tolerance. The initial profile is local GPT-2 CPU float32 with observe, instrument and tensor export rights for both checkpoints. Each fixture requires labeled answers, target token events, explicit CKA sites and at least three held-out groups. Feature firing remains unavailable without verified feature correspondence.

Submit `{}` to `POST /benchmarks/AD3/versions/{version}/runs` to collect the reference, independent same-checkpoint repeat and candidate. Read the completed score at the sibling GET endpoint with `/{run_id}` appended. It recomputes exact accuracy and flips, the mean paired target-probability deltas, empirical scalar Wasserstein-1 and scoped CKA with repeat and shuffled controls. The score retains alignment warnings and the digest and locator for every run's ordered rows. The comparison results endpoint requires tensor export permission and current operator rights for AD3 rows.

A different authorized reviewer submits a new run with `reference_run_id` and promotes the version at `POST /benchmarks/AD3/versions/{version}/promote` with both run IDs. Promotion rechecks the frozen checkpoint scope and recomputes the metrics from both sets of retained measurements. Missing or reordered arms, missing activation vectors and supplied arrays prevent qualification. A measured model failure can qualify the collector when all three arms reproduce within tolerance. The qualification decision applies to the registered fixture, checkpoints and profile.

The combined A10 and recovery run passed 19 cases across SQLite and PostgreSQL. The locally trained reference and fine-tuned derivative produced measurable target-probability and CKA drift with equal task accuracy. The recovery check resumed a paired verification from a committed cell and reproduced the uninterrupted reduction. See the [A10 acceptance evidence](acceptance-tests.md#a10).

## Part 11 mechanistic contract compiler

`POST /v1/findings/{finding_id}/revisions/{revision}/mechanistic-contracts` compiles an immutable `mechanistic.v1` draft from the exact finding revision, current timed agreement and signed reproduction. The draft carries the finding and review digests, claim scope and retained cell citations. It freezes the ordered sample identities and token roles, split and template, intervention controls, required arms, resource caps, effect direction, and the group-level analysis rule. The input digests bind the signed prompts and donor inputs. The release thresholds and calibration digest remain in the policy submitted for approval.

An optional `reference_version_id` pins a registered checkpoint in the source project. The compiler verifies its artifact against the signed source and freezes its intervention capability proof, runtime profile and candidate family. A subscription or verification under that version must use the frozen family and reference. Artifact-only compile requests continue to bind the signed checkpoint digest and use the existing family-scoped reference resolver when queued.

Submit the contract digest to the version's `/review` endpoint. An independent approver signs the exact version and source review digest at `/approve`. The `/activate` transition rechecks both signatures, source eligibility and the pinned execution. A finding disagreement blocks fresh approval and activation. The earlier approval remains readable with its original signature. Workers recheck current eligibility before first access and before publishing the reduction. Later edits create a new draft, and historical signed versions retain their original bytes.

The focused compiler and lifecycle run passed 97 tests across SQLite and PostgreSQL. It covered the typed compiler, the preserved historical approval, refusal of stale activation and the publication check after an in-flight disagreement. See the [A11 acceptance evidence](acceptance-tests.md#a11).

## Part 12 paired intervention inference

The local CPU float32 worker runs the reference, fresh reference repeat and candidate on the same frozen input, seed and scoring locators. Each cell retains the clean and changed scores, both shams, the selected patch, the signed same-role unrelated donor control, the reverse patch and the half-strength patch. Both reference branches retain the registered reference capability proof when the contract pins one. The worker keeps measured arms in the existing journal and publication recomputes the reduction from those arms.

Read `paired_result` at `GET /v1/verifications/{run_id}`. The `paired-assessment.v1` record shows planned and eligible group counts, the measured clean gaps and near-zero flags, and the cells and control failures behind group exclusions. The reducer averages signed patch-minus-control differences over repetitions, then over inputs within each group. Reference and candidate effects use the same eligible groups. Valid zero and negative effects contribute to the mean loss, and groups with a near-zero clean gap can still contribute. Both sham checks and every reference-repeat arm use the signed inclusive tolerance. Empty eligible coverage has no mean estimate.

Duplicate seeds within an input, missing arms and missing planned cells fail the exact join. A forged aggregate fails publication even when it accompanies a complete set of arms. A completed measurement can retain excluded groups as evidence for the decision policy. All 44 focused tests passed across SQLite and PostgreSQL, including the trained GPT-2 derivative and pinned offline GPT-2 and Qwen cases. See the [A12 acceptance evidence](acceptance-tests.md#a12).

## Part 13 calibrated decision engine

`POST /v1/mechanistic-calibrations` previews the reproducible development study. Supply distinct development groups, their reference, reference-repeat and candidate effects, the development dataset digest, the planned validation group count and the product impact limit. The study uses 128 trials over paired development residuals and records interval coverage, no-loss power, boundary false blocks, reversed effects, missing-group behavior and repeat noise. The reviewed degradation allowance must fit between observed repeat noise and the impact limit. Put the study and its returned digest in the draft policy. Compilation checks disjoint group and dataset identity and binds the study to the signed metric, ten or more groups, fixed group count, 95% intervals and one look.

The engine rejoins the accepted measurements and uses 10,000 whole-group bootstrap draws with MT19937 seed 7. `BLOCK` requires the lower loss bound to exceed the allowance. `PASS` requires the upper loss bound to be at or below the allowance and the candidate lower bound to be strictly positive. Both rules require complete eligible groups, valid shams and repeat controls, and a reference effect above the approved floor. The preapproved exact fixture rule checks matching artifact digests and independently measured identical arms, and reports agreement for those groups without a population interval.

`POST /v1/release-decisions` takes the project, candidate version, artifact digest, runtime fingerprint and the required contract and run identities. Supply an idempotency key and use an actor with contract approval permission. The server signs the common manifest and decision with the tenant Ed25519 key in `EVALS_MECHANISTIC_DECISION_KEYS_FILE` and verifies it against `EVALS_MECHANISTIC_DECISION_TRUST_FILE`. It records publication and the report digest together. A verified required block takes precedence once the common identity is valid. Optional paired results and AD3 comparison locators are diagnostic.

`GET /v1/release-decisions/{id}` returns the original signed report and its current reliance status. The current check revalidates source agreement, signatures and retained evidence. Review withdrawal or trust revocation can end reliance while preserving history. The manifest covers a local release decision for the specified candidate and required contract set. All 58 focused tests passed across SQLite and PostgreSQL, including the pinned offline checkpoint cases. See the [A13 acceptance evidence](acceptance-tests.md#a13).

## Part 14 continuous verification triggers

Registration writes its outbox event in the model-version commit. The event freezes eligible subscription revisions for the registered project and family. Delivery can resume after a process restart. Dispatch uses a five-minute proof deadline and records a reason for each skipped subscription. A late probe can still supply proof for future triggers. Repeated deliveries return the original run IDs.

A subscription pins a contract version and digest, a family, and its enabled triggers. Use `PATCH /v1/subscriptions/{id}` with an idempotency key, `expected_revision`, and `status` set to `paused` or `active`. Use `replaces_subscription_id` on creation to move to an approved newer contract version in the same family. The `/history` endpoint retains the revisions.

A daily `schedule_utc` uses `HH:MM` in UTC. The scheduler advances a durable cursor and freezes the family membership for the latest due slot. Earlier elapsed slots are recorded as a range with first, last, count, and reason. Paused slots are recorded without dispatch. The subscription's `/slots` endpoint lists receipts, and `/schedule/dispatch` can deliver the latest slot. The application recovers pending events and schedules through its background polling loop.

Each eligible candidate and slot gets a fresh paired execution. Schedules can reuse the exact signed fixture for surveillance. Registration uses that same behavior when `reuse_fixture_for_surveillance` is set. Release publication checks the first look at the candidate artifact under that contract. Later measurements, including aliases of the same artifact, stay surveillance evidence.

`POST /v1/ci-verifications` requires an idempotency key and an operator grant from `EVALS_VERIFICATION_CI_BINDINGS_FILE`. A grant pins the tenant, project, actor, repository, head SHA, candidate version, artifact digest, and canonical required contract digest. The workflow run ID also participates in deduplication, so equivalent deliveries share one event even with different request keys. Read or redeliver the event through `/v1/verification-trigger-events/{id}` and its `/dispatch` endpoint. A release with `ci_trigger_id` rechecks the grant and requires the approved contract runs from that event. The signed report retains the repository, head, workflow, artifact, and required set. See the [A14 acceptance evidence](acceptance-tests.md#a14).

## Reading map

- [Architecture and persistence](architecture.md)
- [Model versions and eligibility](model-versioning.md)
- [Cross-checkpoint comparison](checkpoint-comparison.md)
- [Mechanistic regression contracts](regression-contracts.md)
- [Continuous verification](continuous-verification.md)
- [Drift dashboard and investigation](drift-analysis.md)
- [Benchmark collectors](benchmark-collectors.md)
- [Public API, SDK and CI](sdk-and-ci.md)

## Delivery sequence

Each row defines a deliverable and its acceptance test. Start with a failing fixture or recorded baseline. Save evidence by part, commit, environment and profile. Dependencies permit independent work within a phase.

| Part | Needs | Work and acceptance |
|---|---|---|
| 01 · Baseline | Plan approved | Compatibility and source eligibility checks implemented and tested. Authoritative GPT-2 review evidence remains pending. |
| 02 · Version store | 01 | Family and lineage migrations verified on SQLite and PostgreSQL. Both stores preserve legacy bytes and reject invalid parent links. |
| 03 · Compositions | 02 | Register typed compositions with content-addressed derived revisions, pinned files and scoped base lineage. |
| 04 · Capability proofs | 03 | Bind measured operation proofs to approved profiles. Require current rights, verified bytes and fresh forward receipts for paired execution. |
| 05 · Compatibility | 04 | Return per-metric compatibility, alignment digests and three-branch budgets. Keep eligible text work visible when an internal mapping fails. |
| 06 · Parent and children | 05 | Freeze three paired branches on identical group shards. Verify concurrent receipt replay, changed-payload conflicts, exact joins and linked reruns. |
| 07 · Recovery | 06 | Renew and fence worker attempts, retain accepted cells, recover safe delivery failures and cancel pending work. Verify stale writes and stable reduction after restart. |
| 08 · Behavioral comparisons | 06 | Run frozen behavioral comparisons with exact decoding, probabilities, margin, sequence scores and prediction trajectories. Verify token boundaries, eligibility, both flip counts and direct-logit parity. |
| 09 · Representation comparisons | 07, 08 | Measure verified residual cosine, layer-pair CKA and masked attention. Check exact sample joins, nested and shuffled controls, zero variance, padding and missing heads. |
| 10 · AD3 | 08, 09 | Qualify the scoped GPT-2 collector through independent reruns and retained-row recomputation. Require complete task, probability and CKA evidence for all three arms. |
| 11 · Contract compiler | 01, 05 | Freeze the reviewed source and release policy in a typed version. Bind registered references when selected, sign independent approvals and reject reliance on superseded evidence. |
| 12 · Paired inference | 07, 11 | Retain all within-checkpoint arms and recompute signed effects from exact joins over the common eligible groups. Report control failures and refuse incomplete or forged results. |
| 13 · Decision engine | 10, 12 | Freeze a development-only calibration study and apply the approved paired interval or exact fixture rule. Sign releases over verified common identity and the required set. |
| 14 · Continuous triggers | 13 | Durable registration, UTC scheduling, and repository-bound CI delivery implemented. Verified restart, concurrent dispatch, pause, skipped slots, and signed workflow identity. |
| 15 · Reference workflow | 14 | Build finding wizard, comparison view and signed bundle. In a browser complete A/B, A/A′ and C. Independent verifier reproduces decisions and rejects tampering. |
| 16 · Drift dashboard | 15 | Add timeline, heatmap, history and evidence links. Reopen after restart with keyboard only. Confirm expired and missing cells never render as zero. |
| 17 · AD1, BE3 and BE1 | 10, 13 | Deliver three separate collector registrations and held-out live reports. Fail leakage, invalid confidence and missing intervention arms independently. |
| 18 · OB4 and DX2 | 07, 15 | Measure streamed timing and usage, verify known pricing, then replay a local reference offline. Reject invented cost and unavailable replay inputs. |
| 19 · SDK, CLI and Actions | 13, 14, 15 | Ship schemas, client, trusted Action and extension conformance kit. Verify four exit codes, stale SHA, wrong candidate, revoked key and denied plugin operations. |
| 20 · Release rehearsal | 16–19 | Run full suites, migration and rollback, isolation, resource and independent reference checks. Publish a profile matrix with omissions and a signed go/no-go record. |

**Phase gates.** After 05, prove identity and explicit incompatibility. After 10, demonstrate measured paired drift with recovery. After 15, demonstrate the complete reviewed contract workflow. After 20, release only independently verified scopes.

## Evidence discipline

Record a failing fixture or observed baseline before each change. Keep the product usable between parts. For a changed scientific rule, version the protocol and preserve its predecessor. If a dependency fails, keep dependent activation disabled and continue independent work. Release only the measured scope.

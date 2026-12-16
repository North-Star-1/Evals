# Acceptance tests

[Execution sequence](context.md) · [Evidence checklist](../../tasks/v0.5-todo.md)

All cases are pending. Each case requires a positive path and a negative or boundary observation. Retain exact source commit, configuration, fixture, profile, logs and result digest. A missing prerequisite is an open case. A correctly returned inconclusive decision can satisfy a negative test.

## A01

**Baseline.** Pin integrated source, document v0.4.1 schemas and preserve legacy goldens. Read old plans, reviews, decisions and exports byte-for-byte.

Read a historical contract and rerun receipt with the new reader. Compare their serialized digests to pinned goldens. Keep production activation disabled if the source eligibility fixture is absent.

## A02

**Version store.** Add family and lineage migrations. Upgrade populated SQLite and PostgreSQL twice. Reject cycles and cross-tenant parents.

Attempt to attach a parent from another tenant and a descendant as its own ancestor. Both transactions must leave the original graph intact.

## A03

**Compositions.** Register base, fine-tune, quantized and LoRA fixtures. Changing adapter order, scaling or tokenizer changes identity. Wrong base fails.

Apply two adapters in opposite orders. Even if a particular numeric output agrees, the composition records must differ.

## A04

**Capability proofs.** Probe approved profiles. Tamper after queueing and confirm zero observations. Unsupported kernels and absent CUDA show reasons.

Change a staged file after submission. Confirm that the claim fails before the first scored cell and that no silent device fallback occurs.

## A05

**Compatibility.** Build metric preflight and budget estimates. Same-index unrelated layers fail. Text-only comparisons survive an unmapped site.

Use a tokenizer split at the scored position and an apparently matching layer index. Require a reason for each rejected metric and a cost estimate for each eligible one.

## A06

**Parent and children.** Freeze paired plans and submit group shards. Duplicate requests return one receipt. A conflicting payload returns 409.

Reuse the same event key concurrently and compare receipts. Confirm that a changed candidate under the same manual key cannot inherit the first result.

## A07

**Recovery.** Fence attempts, persist partial work and cancel children. Kill a worker between arms, restart and prove no duplicate contribution.

Terminate a worker after it commits one group. Deliver its final write after a successor owns the lease. The stale write must leave the group count unchanged.

## A08

**Behavioral comparisons.** Measure text, probabilities, margin and prediction trajectories. Check direct logits, whitespace, multibyte offsets and multi-token labels.

Score a leading-space target independently. Compare the multi-token sequence score to the sum of teacher-forced conditional log probabilities.

## A09

**Representation comparisons.** Add cosine, CKA and attention. Test known matrices, orthogonal transforms, shuffled samples, zero variance, padding and missing heads.

Require CKA near one for a nonconstant matrix and an orthogonal transform. Use a fixed asymmetric shuffled fixture with a known lower value. Constant rows must produce an unavailable result.

## A10

**AD3.** Run a trained pair and independent repeat. Rebuild each metric from retained rows. Reject supplied-array-only promotion.

Remove the repeat from a valid bundle. Require refusal of live AD3 qualification even when both task scores match.

## A11

**Contract compiler.** Generate typed versions from eligible revisions. Reject replacement, disagreement, stale evidence, self-approval and mutation after signing.

Attempt approval against an older review digest after disagreement. Preserve the old decision and refuse fresh activation.

## A12

**Paired inference.** Run complete within-checkpoint interventions. Test nulls, reversals, control failures, near-zero gaps, missing groups and duplicate seeds.

Duplicate a seed and remove a required control. The extra row must never restore group coverage. Keep valid negative effects in the estimate.

## A13

**Decision engine.** Freeze margins, power and calibration study. Verify boundary examples, exact repeats, invalid signatures, mixed outcomes and empty required sets.

Test loss intervals touching the threshold on either side. Missing common identity must prevent reliance even when one component claims a breach.

## A14

**Continuous triggers.** Implement subscriptions and outbox. Race two schedulers, redeliver registration, pause a subscription and check catch-up and CI deduplication.

Restart between registration commit and event delivery. Confirm one run per subscribed candidate, no unrelated family dispatch and visible skipped schedule slots.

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

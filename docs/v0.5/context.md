# Execution guide · Continuous Model Verification

[Product requirements](../../EVALS_PRD_v0.5.md) · [Acceptance cases](acceptance-tests.md) · [Checklist](../../tasks/v0.5-todo.md)

Work on `codex/v0.5-continuous-verification`. The initial branch point is af7c8cc. Coordinate with the v0.4.1 owner before binding the scientific and export interfaces. Preserve the separate release and pilot records. The [architecture audit](architecture.md) identifies current seams and ownership.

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
| 01 · Baseline | Plan approved | Pin integrated source, document v0.4.1 schemas and preserve legacy goldens. Read old plans, reviews, decisions and exports byte-for-byte. |
| 02 · Version store | 01 | Add family and lineage migrations. Upgrade populated SQLite and PostgreSQL twice. Reject cycles and cross-tenant parents. |
| 03 · Compositions | 02 | Register base, fine-tune, quantized and LoRA fixtures. Changing adapter order, scaling or tokenizer changes identity. Wrong base fails. |
| 04 · Capability proofs | 03 | Probe approved profiles. Tamper after queueing and confirm zero observations. Unsupported kernels and absent CUDA show reasons. |
| 05 · Compatibility | 04 | Build metric preflight and budget estimates. Same-index unrelated layers fail. Text-only comparisons survive an unmapped site. |
| 06 · Parent and children | 05 | Freeze paired plans and submit group shards. Duplicate requests return one receipt. A conflicting payload returns 409. |
| 07 · Recovery | 06 | Fence attempts, persist partial work and cancel children. Kill a worker between arms, restart and prove no duplicate contribution. |
| 08 · Behavioral comparisons | 06 | Measure text, probabilities, margin and prediction trajectories. Check direct logits, whitespace, multibyte offsets and multi-token labels. |
| 09 · Representation comparisons | 07, 08 | Add cosine, CKA and attention. Test known matrices, orthogonal transforms, shuffled samples, zero variance, padding and missing heads. |
| 10 · AD3 | 08, 09 | Run a trained pair and independent repeat. Rebuild each metric from retained rows. Reject supplied-array-only promotion. |
| 11 · Contract compiler | 01, 05 | Generate typed versions from eligible revisions. Reject replacement, disagreement, stale evidence, self-approval and mutation after signing. |
| 12 · Paired inference | 07, 11 | Run complete within-checkpoint interventions. Test nulls, reversals, control failures, near-zero gaps, missing groups and duplicate seeds. |
| 13 · Decision engine | 10, 12 | Freeze margins, power and calibration study. Verify boundary examples, exact repeats, invalid signatures, mixed outcomes and empty required sets. |
| 14 · Continuous triggers | 13 | Implement subscriptions and outbox. Race two schedulers, redeliver registration, pause a subscription and check catch-up and CI deduplication. |
| 15 · Reference workflow | 14 | Build finding wizard, comparison view and signed bundle. In a browser complete A/B, A/A′ and C. Independent verifier reproduces decisions and rejects tampering. |
| 16 · Drift dashboard | 15 | Add timeline, heatmap, history and evidence links. Reopen after restart with keyboard only. Confirm expired and missing cells never render as zero. |
| 17 · AD1, BE3 and BE1 | 10, 13 | Deliver three separate collector registrations and held-out live reports. Fail leakage, invalid confidence and missing intervention arms independently. |
| 18 · OB4 and DX2 | 07, 15 | Measure streamed timing and usage, verify known pricing, then replay a local reference offline. Reject invented cost and unavailable replay inputs. |
| 19 · SDK, CLI and Actions | 13, 14, 15 | Ship schemas, client, trusted Action and extension conformance kit. Verify four exit codes, stale SHA, wrong candidate, revoked key and denied plugin operations. |
| 20 · Release rehearsal | 16–19 | Run full suites, migration and rollback, isolation, resource and independent reference checks. Publish a profile matrix with omissions and a signed go/no-go record. |

**Phase gates.** After 05, prove identity and explicit incompatibility. After 10, demonstrate measured paired drift with recovery. After 15, demonstrate the complete reviewed contract workflow. After 20, release only independently verified scopes.

## Evidence discipline

Record a failing fixture or observed baseline before each change. Keep the product usable between parts. For a changed scientific rule, version the protocol and preserve its predecessor. If a dependency fails, keep dependent activation disabled and continue independent work. Release only the measured scope.

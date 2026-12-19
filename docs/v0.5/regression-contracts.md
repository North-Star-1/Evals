# Mechanistic regression contracts

## Approval and lineage

Extend Risk Contracts with a versioned `mechanistic.v1` payload. The server resolves an exact finding revision and its current independent agreement. Require intervention evidence, a successful linked reproduction, the original plan and unexpired source artifacts. Preserve claim scope. A reviewer must see the source experiment and the proposed release rule separately.

| Frozen section | Required values |
|---|---|
| Source | Project, finding revision, review and rerun IDs, hypothesis, plan and artifact digests |
| Execution | Reference version, profile, allowed candidate family, metric and collector versions, required capabilities |
| Sample | Dataset, group membership, selection, split, seeds, repetitions and stopping rule |
| Intervention | Site, token roles, donor and recipient, sham, matched control, reverse and strength specifications |
| Decision | Direction, effect floor, degradation allowance, eligible coverage, statistical procedure, per-arm tolerances and required evidence |

Draft versions are immutable snapshots. Submit an exact digest for review. A different authorized approver signs that digest. Activation enables subscriptions. A successor requires fresh review and explicit subscription migration. Retiring a version disables dispatch. Recheck source eligibility at activation, claim, reduction and CI publication. Superseded evidence remains accessible under retention rules.

## Scientific protocol

**Freeze before candidate access.** Record hypothesis, predicted direction s (+1 or −1), primary site, primary score, independent unit, eligibility, exclusions, minimum coverage, baseline floor, error rate, resampling algorithm, absolute degradation allowance D ≥ 0, reproduction tolerances and stopping rule. Select D from product impact and repeat noise on development data. Require an independent review of the choice. Do not optimize it against the challenged checkpoint.

For each checkpoint m and group g, score the same clean, changed, sham, selected patch and protocol-defined matched control intervention. Include reverse and strength checks from the accepted validation protocol. Compute E(m,g) as s × (patch score − matched-control score). Average repetitions within input, then inputs within group. Compare L(g) = E(reference,g) − E(candidate,g) on the identical eligible set. Positive loss means degradation. Show raw arm values, clean gap, shams, exclusions, nulls and reversals. Do not divide by unstable restoration gaps. Direct answer substitution cannot establish localization.

**Proposed first contract.** Require all planned groups, at least ten independent groups and a pre-run power study for the selected margin. Increase sample size before freeze if needed. Reproduce every reference arm within its inclusive tolerance and reconfirm the baseline effect above its floor. Resample whole paired groups, using the v0.4 convention of 10,000 draws and seed 7 with a pinned generator. Report two-sided 95% percentile intervals for one primary endpoint. Calibrate coverage on simulated null, boundary, reversed and missing cases before qualification. A small or degenerate sample needs an approved inference rule or an inconclusive result. Never count layers or seeds as independent groups.

| Condition, evaluated in order | Contract decision |
|---|---|
| Invalid identity, approval, alignment, evidence, controls, repeat, power, coverage or uncertainty estimate | INSUFFICIENT EVIDENCE with specific missing prerequisites |
| Lower confidence bound for mean loss exceeds D | BLOCK with the breached rule, effect, interval and contributing groups |
| Upper confidence bound for loss is at most D and the candidate effect interval lies strictly above zero | PASS within the tested scope |
| Remaining cases, including overlap with D or unclear candidate direction | INSUFFICIENT EVIDENCE |

For example, with D = 0.50 nats and valid direction, loss intervals [0.04, 0.50], [0.51, 0.80] and [0.40, 0.70] produce PASS, BLOCK and INSUFFICIENT EVIDENCE. Values illustrate decision boundaries only. For exact unchanged repeats with zero dispersion, preapprove a separate finite-fixture equality rule requiring independently executed, identical per-arm scores, positive validated baseline and complete groups. Report exact fixture agreement without a population interval. Never short-circuit on matching file hashes.

A release requires a valid common manifest and nonempty required set. Any valid required BLOCK stops release. Otherwise any unresolved required result prevents PASS. Optional diagnostics cannot rescue or veto the primary decision. Keep old campaign logic separate. Version the new policy and sign the combined report. For multiple confirmatory endpoints freeze the family and correction before running. Repeated checks on the same holdout are surveillance of that fixture. For population claims use reserved fresh groups and a prespecified sequential error budget or fixed evaluation horizon. Log exposure and require a successor contract for dataset rotation.

## Source protocol compatibility

The v0.4.1 capital replication design uses a same-role unrelated donor, both shams, reverse and half-strength arms. Preserve those exact definitions when importing that protocol. A random donor may only be used if the reviewed design specifies one. Preserve its original multiple-testing correction and sign test for source eligibility. The new paired loss tests a separate hypothesis. The ten previously inspected country pairs remain replication fixtures. Require unused groups for fresh confirmatory claims.

See [acceptance cases](acceptance-tests.md) for the trained challenge and [continuous verification](continuous-verification.md) for dispatch.

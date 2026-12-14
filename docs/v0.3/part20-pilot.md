# Part 20 · Pilot acceptance cases

Use [context.md](../../context.md#9-v03-investigation-architecture--pilot-log-merged-from-docsv03contextmd) and the
[pilot decision](../../EVALS_PRD_v0.3.md#pilot-decision). The
[automated handoff](../../backend/tests/test_investigation_pilot.py) uses two
synthetic accounts. Record the engineer, date, evidence links, actual result
and any limitation for each live case below.

## Recording a cohort

Set `pilot_cohort` when creating the investigation. The workspace records the first scored pair that enters the creator's viewport. Elapsed time starts at server-side investigation creation. A client can submit that view with `POST /investigations/{id}/pilot` and a `run_id`. Submit a nonblank `limitation` instead to record an inconclusive closure. The creator owns both events. The first view and the closure each persist once.

Use `GET /pilot/{cohort}` to retrieve the tenant's current counts and individual records. Save the first report with the pilot evidence. Retention can change the availability of earlier traces and scores.

- The trace denominator includes distinct runs claimed by a worker. A complete trace must still be available and pass the span integrity checks. Queued runs have no attempt yet.
- Count each finding once at its latest reviewed revision. For each cited run, require at least one independently submitted, source-linked rerun on the same plan with verifiable score artifacts. Ordinary behavioral comparisons require exact agreement on arm scores. Benchmarks use the frozen aggregate tolerance and interventions use the saved control and reproduction checks. An unreviewed edit cannot erase an earlier review.
- Model charges are counted per recorded arm. Set `EVALS_WORKER_COST_PER_SECOND` in matching cost units to estimate each worker attempt from recorded runtime. The rate is frozen at creation. Missing charges remain unknown. Coverage counts known charges over recorded arms and worker attempts. Use a common cost unit across the cohort.
- A closure records the stated evidence limitation once. The report has no automatic release or support threshold.

## P20-01 · Check entry evidence

Open the saved behavioral comparison on the approved target. Verify both arms,
the restart and tenant-isolation records, the [independent trained-model
reproduction](part16-reproduction.md) and the reviewed regression. Follow the
release decision to its approved contract, original finding revision, changed
case and control. Expect one supported trained model and one behavioral target
with M1–M4 evidenced. Repeat with the independent reproduction record withheld.
Keep entry pending and identify the missing record. M5 availability has no
bearing on either decision.

## P20-02 · Observe an unaided investigation

Give an ML engineer outside the implementation team a supplied behavior change
and workspace access. Keep the known explanation with the observer. Record
start time and the first time the engineer views both completed arms. Have the
engineer share a finding with a second engineer. From a fresh session, follow
each claim to its paired outputs, scores, plan, revision and digests. Rerun
where available and record a review on that revision. Compare the explanation
with the supplied change and record any uncertainty. If evidence cannot resolve
the question, expect an inconclusive interpretation with the specific limitation.
Record any assistance needed. A passing release decision alone cannot establish
that the engineer diagnosed the change.

## P20-03 · Reconcile the cohort worksheet

Use these synthetic records to check the calculation before entering live data.
Use a common clock and currency. Keep counts alongside fractions.

| Measure | Test records | Expected result |
| --- | --- | --- |
| First comparison | Start at 10:00:00, first arm at 10:00:12, pair completes at 10:00:22, pair viewed at 10:00:35 | 35 seconds. If never viewed, record missing. |
| Complete traces | Four attempted runs including a rerun. Two connected trees have all expected spans, one has an orphan and one lacks an attempted inference span. Replay the rerun submission with the same key. | 2/4 complete. The replay adds no run. |
| Reproducible findings | Three reviewed findings with tolerance 0.001. Independent maximum differences are 0.001 and 0.002. The third has expired evidence. An extra draft is unreviewed. | 1/3 reproducible, one outside tolerance and one unavailable. Exclude the draft. |
| Inconclusive results | Close one investigation with two inconclusive revisions citing missing provider metadata. Leave a second investigation open. | One closure with its stated metadata limitation. |
| Compute cost | One investigation has model and worker charges of 0.12 and 0.03 initially, then 0.08 and unknown on rerun. | Known subtotal 0.23, coverage 3/4 components. Flag missing rerun worker cost and leave the total incomplete. |

Repeat with no attempts and no reviews. Show zero denominators and unavailable
fractions. Retain the first cohort's raw measurements before setting targets.

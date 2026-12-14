# Benchmark collection and promotion

[Upstream scorer registry](../../backend/core/benchmarks.py) · [Reference metrics](../../backend/core/reference_metrics.py) · [Experimental protocol](experiment-protocols.md)

## Decision model

Keep four separate outputs for each method version. Record the synthetic reference check, live collection coverage, model outcome and independent support decision. A model may fail an evaluation whose measurement was correct. A synthetic pass never authorizes a live method.

Each immutable registration binds method and scope, collector and scorer versions, compatible operations, access, fixture digest, required arms and signals, exclusions, acceptance rule and reproduction tolerance. Dispatch only registered combinations. Revalidate retained observations at promotion. Never substitute exact match for a missing specialized collector.

## Coverage map

| ID | Measurement and control required | v0.4 disposition |
|---|---|---|
| MI1 | Clean, changed, sham, patch and matched control. Full protocol adds circuit-only, circuit-ablated and matched random ablation. | Live restoration subset |
| MI2 | Compatible trained SAE, reconstruction, active features, held-out interpretation and shuffled controls | Experimental arithmetic only |
| MI3 | Checkpoint-specific projections and labeled accuracy. Full protocol adds held-out early exit. | Live trajectory subset |
| MI4 | Checkpoint-specific attribution reference, ranked paths, held-out effects versus random components | Deferred |
| BE1 | Visible intermediate step, paraphrase and deliberate alteration, final answer labels | Deferred |
| BE2 | Counterfactual cue pairs, expected answer, cue labels and group coverage | Extend live path |
| BE3 | Correctness and confidence on a frozen split, Brier score and reliability bins | Deferred |
| OB1 | Matched turns, context lengths and evidence positions | Deferred |
| OB2 | Claim-to-source links and matched source removal | Deferred |
| OB3 | Ground-truth routes and classifier decisions under positive and negative fixtures | Deferred |
| OB4 | Real emission timestamps, usage, cached tokens and known costs | Provider fields only |
| AD1 | Frozen clean activation baseline, thresholds and labeled deviations | Deferred |
| AD2 | Authorized synthetic canaries, held-out controls and exposure measurements | Deferred |
| AD3 | Aligned checkpoint identities, paired predictions and representation samples | Supplied-array comparison only |
| DX1 | Matched baseline and instrumented runs, synchronized time and measured peak memory | Live profile-specific measurements |
| DX2 | Retained authorized environment, offline rerun, activation and output checks | Bundle integrity and linked rerun only |

## Part 18 increments

1. **BE2** — Freeze identical factual content across arms except the declared cue. Retain expected and cue answers, seeds, group labels and per-arm matches. Compute cue flips and group accuracy differences only where labels and denominators exist. Exact agreement is permitted for this declared text metric.
2. **MI1 restoration** — Use white-box interventions and the [restoration rules](statistical-validation.md). Store all arm scores, site, corruption, alignment and gaps. Publish subset results under an explicit restoration scope. Never invent circuit fields to satisfy the existing full scorer.
3. **MI3 trajectories** — Store top-k, candidate ranks, entropy, final agreement and labeled accuracy for every eligible layer. Verify projection parity. Freeze labels before inference. Keep early-exit coverage absent until an exit rule has been tuned on development data and evaluated separately.
4. **DX1** — Freeze hardware, device, precision, batch size, token lengths, generation and cache policy. Compare baseline against one instrumented configuration at a time. Use five warm-ups per condition followed by 30 paired repetitions in alternating order. Exclude warm-ups. Record raw latency, median and p95 deltas, process peak bytes and synchronized peak CUDA allocation where available. Label CPU-only profiles explicitly. Use a predeclared runtime-specific tolerance and report noise.

## Promotion tests

- Resolve the exact protocol on both submission and review. A missing implementation returns an unavailable reason. Registering a method name cannot turn an unrelated plan into a valid collector.
- Require the same verified plan and profile, a linked rerun by a different authorized actor, eligible observations with all required controls, retained matching digests, and an independently reviewed comparison. Recompute aggregates from accepted attempts. Check per-arm and method-specific tolerances.
- Reject the audit arithmetic-as-MI1 fixture even when two text runs agree. Reject tampered, expired, mismatched and incomplete references. A scoped result cannot set the parent protocol to supported.
- Preserve the historical decision and mark legacy support unverified until rechecked. If prerequisites cannot be recovered, require new reference evidence. Keep reasons visible in the catalog.

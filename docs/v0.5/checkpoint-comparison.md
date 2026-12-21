# Cross-checkpoint comparison

## Freeze the pair

Resolve [model versions](model-versioning.md) and record reference, reference repeat and candidate roles. Pin a common ordered dataset, scoring events, controls and metric-specific mappings. Separate the immutable common protocol from each child plan's target identity. Only declared identity differences are permitted between children. Reference reproduction uses the original target and profile.

Join accepted observations by semantic group, example, template, seed, repetition, logical site, token role and arm. Verify the declared per-model locator before joining. Detect duplicate keys, missing arms and mismatched labels before computing any aggregate. Keep unmatched rows visible with reasons. A preflight budget must include alignment, attention and both sides of every intervention.

## Metrics

| Output | Measurement and falsification check |
|---|---|
| Behavior and token drift | Retain fixed decoding settings, paired exact answers, accuracy changes, flips both ways, target probability delta and Jensen–Shannon divergence on aligned full distributions. No reconstruction from top-k alone. |
| Candidate margin and trajectory | Compare target minus foil logits in nats for validated single tokens. Plot rank, margin and probability by supported projection. Check final projection against direct inference. Use explicit sequence scoring for longer labels. |
| Activation similarity | Compare matched residual vectors by cosine only in a justified shared basis. Report norm changes and zero-vector exclusions. |
| Layer-wise CKA | Use [linear centered kernel alignment](https://proceedings.mlr.press/v97/kornblith19a.html) between centered Gram matrices of identically ordered sample rows. Divide their Frobenius inner product by both norms. Flag zero norms, low sample counts and high-dimensional bias. Compare independent repeat and shuffled-row controls. Show layer pairs without claiming neuron, function or causal equivalence. |
| Attention | Compare masked normalized rows over verified common key positions per matched head using Jensen–Shannon divergence. Test row sums, padding and causal masks. Unmapped heads remain unavailable. |
| Intervention dependency | Compare within-model matched effects across checkpoints. Never transplant a tensor between models by default. A heatmap shift is exploratory until independently validated. |

## Alignment example

For “The capital of France is”, store the source text hash, byte offsets of the country and scored position, their token IDs and the exact leading spaces in candidate labels. If one tokenizer splits a country into two pieces, a single-token patch has no unique recipient unless the approved role mapping defines one. Disable that patch. Retain comparable decoded answers. Do not select a convenient token after observing the score.

For CKA, align rows by sample identity before centering. Compute K = XXᵀ and L = YYᵀ, then center each by subtracting row and column means and adding the grand mean. Use the Frobenius inner product of centered matrices divided by the product of their Frobenius norms. Feature widths may differ for this calculation. That property cannot authorize an intervention mapping. Budget quadratic sample storage or use verified blockwise accumulation.

## Interpretation

Render signed candidate minus reference differences for descriptive metrics. The [contract loss](regression-contracts.md) reverses this subtraction for direction-adjusted effects so positive loss consistently denotes degradation. Label units and direction on every export.

## Part 05 preflight API

Call `POST /v1/checkpoint-comparisons/preflight` with the project ID, registered reference and candidate version IDs, ordered examples and seeds, requested metrics, and optional resource limits. Each example supplies a group ID and a rendered prompt. Supply the exact target and foil strings for labeled scoring. Internal metrics require an explicit layer, component and token role on each site pair. Attach UTF-8 byte spans for those roles to the prompt and any donor or matched-control inputs. Attention additionally requires an explicit head list.

| Metric request | Compatibility requirement |
|---|---|
| `decoded_text` | Independently approved behavioral profiles and a common decoding budget that fits both contexts. |
| `next_token_probability`, `token_distribution`, `candidate_margin` | The same pinned tokenizer vocabulary and conditioned position. Labeled next-token events must each encode as a single token at the continuation boundary. |
| `sequence_log_probability`, `sequence_contrast` | Independently verified token boundaries for the exact continuation strings. The token spans may differ in length. |
| `prediction_trajectory`, `activation_cosine`, `linear_cka`, `attention`, `intervention_dependency` | Current operation proofs, a trusted shared artifact basis, consistent topology and normalization, and unambiguous token roles. The supported scope uses position-preserving layer and head maps. |

The report binds the ordered sample, scoring events, UTF-8 locators, artifact and proof identities, and resource limits with SHA-256 digests. It reports availability and reasons by metric. A failed required mapping yields `INSUFFICIENT EVIDENCE` at preflight. Eligible text work remains visible.

Estimates include reference, fresh reference repeat and candidate forwards, all intervention arms, projection and attention costs, retained activations and CKA matrix storage. Memory accounts for serial model residency and retained data. Limits apply to each selected metric and the aggregate. An over-budget aggregate has no runnable metric list. Preflight stream-checks the pinned files and reads tokenizer and weight metadata without loading a model. Runtime resource supervision still applies.

## Part 08 behavioral runs

| Endpoint | Contract |
|---|---|
| `POST /v1/checkpoint-comparisons` | Requires `campaign:write` and `Idempotency-Key`. Accepts the preflight payload and freezes the plan, proofs and resource estimate. Returns `202` with `run_id`, `preflight_digest` and `status_url`. |
| `GET /v1/checkpoint-comparisons/{run_id}` | Requires `project:read`. Shows the frozen preflight, execution status and descriptive report. |
| `GET /v1/checkpoint-comparisons/{run_id}/results` | Requires `project:read`. Pages the row records in plan order. Pass the returned `next_after` as `after`. `limit` accepts 1 to 200 rows. |

The local worker loads the reference, an independent reference repeat and the candidate serially on CPU. It verifies current checkpoint bytes and operation proofs before scoring and again before publication. Results retain the frozen input and alignment digests, the seed and repetition, per-branch measurements, and candidate-minus-reference and repeat-minus-reference deltas. Missing required measurements produce `INSUFFICIENT EVIDENCE` while independent eligible rows remain available. The worker supervises the process against the frozen memory bound and a 240-second execution lease.

- Decoded text uses greedy selection, the lowest token ID on ties, the configured end-of-sequence IDs and the frozen maximum token count. The worker retains generated token IDs and exact decoded text. Supply `expected_answer` to retain per-row exact-match evidence, accuracy and both correctness flip directions. The denominator counts each labeled example once when all three branches have complete, consistent greedy repetitions.
- Labeled next-token events preserve the supplied whitespace. Rows retain token IDs, UTF-8 byte spans, logits, rank and target probability. Candidate margin is target minus foil logit in nats.
- Sequence scoring retains per-token teacher-forced conditional log probabilities and their sum and mean. Sequence contrast subtracts the foil score from the target score using the frozen reduction.
- Distribution comparisons use all vocabulary logits on a verified shared token map. The result retains the full distribution digest, vocabulary size and Jensen–Shannon divergence in nats for the candidate and repeat. Top-k-only inputs cannot produce divergence.
- Prediction trajectories retain target and foil rank, probability and margin at each requested residual layer and logical token position. Each point checks final projection parity with the direct inference logits and probabilities before it can contribute.

## Part 09 representation runs

Submit `activation_cosine`, `linear_cka` or `attention` to the same comparison endpoint with the preflight site mappings. Representation reports use `checkpoint-comparison.v2` and share the paged row endpoint with behavioral runs. Each observation retains the frozen layer, component, token locator and alignment digest. Comparisons use the same sample order for the reference, independent reference repeat and candidate.

| Metric | Retained evidence |
|---|---|
| `activation_cosine` | Signed cosine against the reference for the repeat and candidate, branch L2 norms, signed norm differences and vector digests. The shared residual basis must pass preflight. A zero vector leaves cosine unavailable. |
| `linear_cka` | Per-sample capture digests and a layer-pair report in `report.cka_sites`. The report includes sample order, feature widths, nested sample counts, candidate CKA, independent repeat CKA and a deterministic shuffled-candidate control. Constant rows leave the affected score unavailable. |
| `attention` | Per-head key indices, token IDs, normalized weights and Jensen–Shannon divergence against the reference in nats. Invalid mappings, missing heads and invalid rows have explicit reasons. |

CKA uses biased centered linear Gram alignment. Each layer pair reduces the exact ordered sample join across group, example, repetition and seed. Nested points use the first two, four, eight and subsequent powers of two independent groups in frozen order, with an additional point for the full scope. Each point records the seed-7 shuffled row order. The usable group range covers successful points with at least three groups. Flags identify two-sample degeneracy, fewer than four groups and high-dimensional bias when feature width reaches the number of independent groups.

Give attention examples optional `padding_positions` as zero-based token indices in the unpadded encoding. Preflight verifies that each position uses the pinned padding token and excludes the query. The worker masks those keys and the causal future. It checks the observed masked mass and row sum before normalizing the common keys and measuring divergence. Raw activation vectors stay in the measurement process. The comparison report is exploratory evidence and leaves release decisions unchanged.

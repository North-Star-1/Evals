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

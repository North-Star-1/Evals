# Statistical validation and interpretation

[Experiment setup](experiment-protocols.md) · [Evidence policy](evidence-and-replay.md)

## Effect definitions

Let S be the declared score for an arm. Store raw values before rounding. Use natural logarithms throughout. Positive differences favor the target unless the frozen metric explicitly reverses the direction.

| Quantity | Definition | Guard |
|---|---|---|
| Next-token probability | Softmax probability at the last prompt position | Require a single continuation token |
| Candidate margin | Target logit minus foil logit at the same position | Require distinct single-token candidates. Equivalent to their log-probability difference. |
| Sequence log probability | Sum of conditional token log probabilities under teacher forcing | Use log-softmax for numerical stability. Retain each contribution and length. |
| Sequence contrast | Target sequence log probability minus foil sequence log probability | Declare sum or mean in advance. Never mix the two. |
| Patch effect | S(patched) − S(changed) | Report the raw sign even if decrease was predicted |
| Sham effect | S(sham) − S(changed) | Absolute value must be within frozen sham tolerance |
| Matched effect | S(patched) − S(random control) | Require the prespecified matched control |
| Restoration | [S(patched) − S(changed)] / [S(clean) − S(changed)] | Undefined when the absolute denominator is at most the frozen epsilon |

For the CPU reference use epsilon 0.001 in the declared score unit. Keep raw deltas when the ratio is undefined. Do not clip restoration below zero or above one. A result above one can reflect overshoot. Report the clean-to-changed gap and whether its sign matches the hypothesis.

For auxiliary distribution summaries compute KL from baseline to intervention, symmetric Jensen–Shannon divergence, entropy and candidate rank change over the same vocabulary. Specify rank 1 as best and report the sign convention. These measures cannot be compared directly across tokenizers.

## Discovery versus validation

Rank locations on discovery inputs only. A 24-cell sweep on one prompt has 24 locations and one independent group. It cannot establish a population interval. Store the ranked list and predeclare one primary site and one metric for validation. Label other site comparisons exploratory. If confirmatory families are introduced later, freeze the family and multiplicity correction before testing.

1. Join arms by independent group, example, seed, repetition and site. Check identity, completeness, artifact integrity and hook cleanup. Exclude failed shams and missing required controls with reasons. Never exclude a valid null or reversal.
2. For each input average paired effects over its valid repetitions. Average inputs within each factual group, then average those group means with equal weight. Keep planned and eligible counts for all levels. Repeated seeds quantify repeatability.
3. For the reference protocol target at least ten independent validation groups. Below ten publish individual effects and descriptive means only. This is a reporting convention, not a statistical power guarantee. Report unavailable when there are zero eligible groups.
4. At ten or more eligible groups draw 10,000 resamples of group means with replacement using a recorded generator and seed 7. Report the 2.5th and 97.5th percentiles with the method and group count. A degenerate sample gets a dispersion warning. Never divide by zero for a standardized effect.
5. Report incomplete coverage and counterexamples. For the reference directional claim require complete planned validation groups, passing controls, and the 95% interval for the matched effect entirely on the predicted side of zero. Otherwise mark the generalization claim inconclusive or contradicted where warranted. Preserve valid per-incident observations.

## Reproduction

Match every required score with the source by its locator. Require identical frozen plan, input digests, checkpoint, tokenizer, adapter, metric, device profile and control mapping. Check each absolute difference against its own tolerance inclusively. An aggregate match cannot hide an arm mismatch. Distinguish missing evidence, changed runtime, failed controls, disagreement and a repeatable null effect. A numerical match does not imply agreement with the hypothesis.

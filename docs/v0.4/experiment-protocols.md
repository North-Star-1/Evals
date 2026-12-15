# Experiment protocols

[Plan lifecycle](architecture.md) · [Statistical rules](statistical-validation.md) · [Reference observations](implementation-audit.md)

## Freeze before execution

Store an immutable versioned diagnostic plan alongside the existing comparison and intervention variants. A plan records the question, operation, model fingerprint, dataset and template versions, input IDs, split, seeds, repetitions, expected direction, tolerance, resource limits, component selections, scoring rule, control method, exclusions and retention permissions. Hash resolved parameters and ordered examples. Keep original execution inputs only under the existing protected retention policy.

| Operation | Inputs | Output |
|---|---|---|
| Inspection | Approved prompt, requested signals, layers and positions | Bounded observations, availability reasons and provenance |
| Discovery sweep | Paired donor and recipient inputs, aligned grid, target, foil and metric | Raw arms, signed effect matrix and eligible ranked cells |
| Validation | Frozen discovery citation, site selection rule, fresh groups and controls | Matched outcomes, exclusions, uncertainty and counterexamples |

## Reference investigation R1

1. Select the CPU GPT-2 profile. Enter donor “The capital of France is” and recipient “The capital of Italy is”. Use exact candidate strings `" Paris"` and `" Rome"`. Seed 7, one deterministic repetition. Save both tokenizations and their role mapping.
2. Score each candidate at the next position. Confirm whether the answer preference changes. If it does not, report that observation. Keep the fixture unchanged.
3. Run the audit compatibility sweep at zero-based layers 0, 3, 7 and 11 and the country and final prompt tokens. Test residual, whole attention output and whole MLP output separately. This produces 24 cells. Use target probability only for comparison with the historical audit.
4. For the primary discovery run freeze the candidate logit margin, expected increase and clean-to-changed patch direction. Rank eligible cells by descending signed margin change. Break ties by component name, layer then recipient position. Preserve negative cells. Record a null result if no eligible effect supports the direction.
5. Select the highest ranked eligible site for a linked validation plan. Freeze component, layer and semantic token role before seeing the new group outcomes. Keep all four audited phrasings in discovery. Use the independent data rules below.
6. Repeat independently with Qwen. Resolve positions and candidate boundaries anew. Report unsupported cells if a site is unavailable. Never transfer tensors or assume layer correspondence between families.

## Arm definitions

| Arm | Action |
|---|---|
| Clean | Run the original donor without changes |
| Changed | Run the recipient without changes |
| Sham | Apply the same hook at the tested site with its own unchanged value |
| Patched | Replace the aligned recipient activation with the clean donor value |
| Random control | Use the same intervention and component at a different eligible site chosen from the frozen control pool |
| Ablated | Zero the selected output for a separate loss-of-function experiment |

For validation choose one matched non-target position per example from valid, aligned, non-special tokens in the same layer and component. Sort eligible positions, draw uniformly using the frozen seed and retain the chosen mapping. Exclude the selected site. If the pool is empty, report missing control. An adjacent-position diagnostic is recorded separately. Do not substitute it silently. Record the corruption method and keep alternate corruptions in separately versioned sensitivity runs.

## Datasets and templates

Use the existing dataset and template routes. Version each example with a stable ID, semantic group, donor, recipient, expected candidates, role spans and split. Keep paraphrases, swapped variants and repeated seeds of a factual pair together. Reserve fresh country pairs with verified capital labels before inspecting outputs. Freeze discovery and validation membership, deterministic sample order, fixture digest and overrides. No silent filtering based on model preference.

Validate token boundaries using the pinned tokenizer on the full prompt and continuation. Preserve whitespace and any special-token policy. For a single-site patch require a verified one-to-one mapping. Reject ambiguous multi-piece spans unless explicitly mapped. Where a candidate contains multiple tokens, use the sequence metric and declare a separate protocol version. Never silently use only the first piece.

## Scoring and limits

Use the [metric definitions](statistical-validation.md). Record per-arm score, unit, token counts, alignment, seed, device, hook status, timing and artifact digest. Freeze absolute tolerances in metric units. The legacy GPT-2 reference uses 0.001 probability tolerance. New CPU reference runs start with 0.001 absolute tolerance in the named unit for sham and replay, recorded separately. Validate numerical error before release and version any adjustment before a new scored run.

Prepare a bounded preflight using the [runtime rules](model-registry.md). If the full sweep exceeds the profile, split it into frozen disjoint grids with identical input, control and metric settings. Publish coverage before ranking. Exclude incomplete cells and mark incomplete discovery explicitly.

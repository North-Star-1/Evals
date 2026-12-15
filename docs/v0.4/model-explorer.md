# Model Explorer interaction specification

[Parts 11–15](context.md#part-11) · [Protocol](experiment-protocols.md)

## Investigator flow

Open the Explorer from a saved investigation, select the trained target and compare the two prompts. Keep the question, run status, checkpoint, metric, units and current evidence scope visible. Show the source run, component and selected token while moving between inspection and patching. Returning from a finding restores the cited run and cell.

| View | Measurement | Interaction and empty state |
|---|---|---|
| Architecture | Resolved family, layers, hidden width, heads, dtype, device and available sites | Expand a layer. Unknown fields show the reason. Never substitute zero memory or assumed compatibility. |
| Tokens | Token ID, decoded text including whitespace, position and alignment | Select donor and recipient positions independently. Preserve special tokens. Show unavailable or redacted text without reconstructing it from token IDs. |
| Residual and layer | Count, mean, min, max and selected-token norm where measured | Compare a layer across conditions. Missing values have a separate marker. Aggregate-only capture cannot populate individual neuron values. |
| Prediction evolution | Candidate probability, rank, top-k, entropy and final agreement | Follow a candidate across layers. Label raw lens projections as observations. Show full-precision numbers on focus. |
| Attention | Selected layer, query, head and permitted key weights | Inspect a bounded row, masked positions and normalization. Distinguish a displayed head from a whole-attention-output patch. |
| MLP | Selected output summary and optional approved activation values | Identify pre- or post-projection site. Offer whole-output intervention only. |
| Causal sweep | Signed effect, units, control status, component, missing counts and rank | Select a valid cell to examine all arms and draft a controlled follow-up. Preserve failures and excluded cells. |

## Data and rendering rules

- Adapt the legacy summaries dictionary keyed by layer into rows. Map element_count to count and preserve zero, signed values and the original key. Accept explicit row arrays with position and component metadata. Test both shapes at the API-to-view boundary.
- Derive displayed identity from the run snapshot. Changing the target, plan or run clears stale values. Ignore delayed responses for earlier selections. Restore the view from the authenticated run URL after refresh.
- Request only authorized, bounded summaries. Store large details by digest. Treat missing, denied, redacted, expired, failed and unsupported as distinct states with recovery guidance. A failed view must not erase other available evidence.
- Use a zero-centered diverging scale with numeric cell values and an accessible table. Include keyboard navigation, visible focus, text alternatives to color, sortable rankings and an exact-value details panel. Keep small screens usable via a scrollable grid with anchored headers.
- Show progress as completed versus planned cells. Cancel through the run API. A retry links to the previous run. Clicking a cell never starts compute automatically.

## Projection check

For each selected residual block output at the scored position apply the checkpoint-specific final normalization and vocabulary projection exactly once. Account for output scaling and tied weights. Compute softmax and entropy in float32. Compare the final layer with direct inference on the same input and device. If parity fails, display the discrepancy and withhold the prediction claim. A tuned lens or a measured early exit requires separate qualification.

## Follow-up handoff

The draft retains the source cell ID, run, digest, component, layer, token role, alignment rule, metric and direction. Show planned controls, new input split and budget before submission. Disable the action when prerequisites fail. A reviewer sees the discovery result and held-out result separately, including any reversal or disagreement.

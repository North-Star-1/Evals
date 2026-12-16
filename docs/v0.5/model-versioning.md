# Model versions and eligibility

## Registration

1. An operator stages a local snapshot. A registrar selects its opaque approved ID, family, parent(s) and derivation. Store base, fine-tune, quantized and ordered adapter/LoRA compositions. For local derivatives use a content-addressed revision namespace distinct from upstream commits. Record training or edit recipe digest, base hash, adapter weights, rank, alpha, targets, scaling and merge state, quantizer, bit width, grouping, calibration digest and kernel versions as applicable. Reject cycles, missing parents, wrong bases and undeclared file substitutions.
2. Separate artifact identity (canonical file hashes, config, tokenizer including special tokens and template, composition) from lineage record and execution fingerprint (loader, libraries, hook map, hardware, precision, attention backend, cache policy and deterministic settings). An alias may share artifact bytes. Changing a label must never invalidate the original evidence. Changing files requires a new version.
3. A bounded worker probe verifies shapes, vocabulary, positions, projection parity, sham and teardown per operation and profile. Show registered, probing, eligible, unavailable or revoked with reasons. Allow metadata registration for unsupported quantizers and adapters. Require measured parity before enabling inference for any specific combination. Recheck current rights and fingerprints at claim and publication.
4. Resolve compatibility per metric and store the mapping digest before execution. Text metrics may use identical rendered input and independently decoded labels. Token probabilities need identical conditioning, token events and vocabulary mapping. Multi-token sequence log probability is a separate metric. Internal tests require validated module semantics, pre/post normalization, topology, donor and recipient roles, exact token offsets, positional policy and head mappings where relevant. Matching layer numbers or width proves nothing about equivalence. Unknown mappings disable affected metrics. A mandatory unavailable comparison yields INSUFFICIENT EVIDENCE. Preserve independent text results.

## Identity examples

| Change | New identity | Required action |
|---|---|---|
| Alias for identical approved bytes | Lineage record | Preserve the shared content digest and run a fresh control when requested. |
| Fine-tuned weights | Artifact and version | Pin parent and recipe, rerun capability probes and compare against the contract reference. |
| Reordered LoRA modules or merged weights | Composition | Recompute effective identity and check module compatibility. |
| New tokenizer or special-token configuration | Artifact | Re-evaluate every token mapping and scoring event. |
| Different runtime, hardware or precision | Execution profile | Qualify the profile and its tolerances independently. |

A version may have multiple profile proofs. Key each proof by artifact, profile, operation and probe implementation digest. The available operations are the intersection of verified capabilities, operator policy and current actor rights. A cached probe cannot grant permission.

## Registration lifecycle

Record an immutable registration and pending probe together. Record probe completion against the original registration event without duplicating the trigger. Unsupported operations carry stable reasons such as `unverified_hook`, `unknown_quantizer` or `tokenizer_mismatch`. For a subscribed version with no eligible required operation, record an inconclusive assessment and retain the reason. Revocation prevents new execution and leaves authorized historical metadata available.

Use the [comparison rules](checkpoint-comparison.md) for pair eligibility and [execution policy](continuous-verification.md) for event handling.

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

The native Neutrino-8B profile uses the `neutrino-trtc-v4` adapter on CUDA with bfloat16. Pin the TRTC container as `neutrino-8b_v4.bin`, its config, and the tokenizer inventory in the local snapshot. Install the Fermion loader in the CUDA worker environment. The profile binds the loader files, CUDA version, and GPU details. Registration still requires a fresh measured proof for every approved operation. The paired worker checks both registrations and gives each branch its own model load within the worker memory limits.

## Registration lifecycle

Record an immutable registration and pending probe together. Record probe completion against the original registration event without duplicating the trigger. Unsupported operations carry stable reasons such as `unverified_hook`, `unknown_quantizer` or `tokenizer_mismatch`. For a subscribed version with no eligible required operation, record an inconclusive assessment and retain the reason. Revocation prevents new execution and leaves authorized historical metadata available.

Use the [comparison rules](checkpoint-comparison.md) for pair eligibility and [execution policy](continuous-verification.md) for event handling.

## Part 03 composition manifest

Add a typed `composition` to an operator entry in `EVALS_MODEL_REGISTRY_PATH`. Registrars submit the approved target ID and ordered parent IDs through the existing model version endpoint. The server retains the composition, file hashes and requested profile with the version.

| Kind | Composition fields |
|---|---|
| `base` | The upstream revision and pinned files establish content identity. |
| `fine_tune` | `base_artifact_digest` and `recipe_digest` pin the source and training or edit recipe. |
| `quantized` | Base and recipe digests, `quantizer`, `bits`, optional `group_size` and `calibration_digest`, and `kernel_versions`. |
| `lora` | Base digest and an ordered `adapters` list. Each adapter pins its base digest, `weights_file`, `rank`, `alpha`, `targets`, `scale` and `merge_state`. The file inventory pins each adapter's weight bytes. |

For derived compositions the first `derived_from` parent must match the declared base digest. An existing composition can also be registered as an `alias_of` an identical artifact. A fully unmerged LoRA stack requires a recorded base file inventory and the same base model weights. Stage each declared file in the exact snapshot directory. The file map covers model and config files, tokenizer assets, special tokens, an optional `chat_template.jinja`, and declared adapter weights.

For a derived entry, compute the content identity from the validated metadata and the file hashes. Use the resulting revision in both the manifest and the snapshot directory.

```python
from pydantic import TypeAdapter
from backend.core.model_composition import ModelComposition, composition_artifact_digest

composition = TypeAdapter(ModelComposition).validate_python(entry["composition"])
digest = composition_artifact_digest(entry["files"], composition)
entry["revision"] = "local-sha256-" + digest.removeprefix("sha256:")
```

The requested device, precision and loader remain separate from the artifact digest. Registration events report the reason an unqualified profile or composition has no available inference. Part 04 owns execution proofs.

## Part 04 operation probes

The registration event dispatches an isolated worker with the checkpoint's forward-pass and memory caps and a 60-second wall-time limit. The worker uses a fixed public fixture and never reads a contract's holdout. Behavioral scoring checks token and logit dimensions and direct probability parity. Capture checks residual, attention and MLP output shapes. Intervention checks final projection parity, same-token sham behavior, patch execution, hook cleanup and a subsequent uncached forward.

The persisted proof includes the operation, artifact digest, runtime fingerprint, worker and hardware digests, hardware and precision request, hook map and cache policy. The capability-status endpoint reports registered, probing, eligible, unavailable or revoked per operation. The proof endpoint preserves the historical measurement. Dispatch retains its original pending and completed receipt states.

A paired run pins the intervention proof ID. The claim and publication checks verify current rights and runtime identity. Each branch records its execution ID, distinct worker receipt, observed forward count and zero response, activation, score and KV cache reuse. Only the pinned local weight inventory may be reused across executions. The worker releases no measurements when provenance is invalid.

The qualified loader path covers CPU float32 base and plain-weight fine-tuned models that pass their measured checks. Quantized recipes, LoRA stacks, unqualified precision and CUDA profiles remain visible with their unavailable reasons. A request for CUDA never executes on CPU.

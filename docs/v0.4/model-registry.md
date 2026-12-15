# Approved models and execution profiles

[Parts 06–08](context.md#part-06) · [Worker contract](architecture.md)

## Reference profiles

| Target | Checkpoint and tokenizer revision | Qualification |
|---|---|---|
| gpt2 | openai-community/gpt2 at 607a30d783dfa663caf39e06633721c8d4cfcd7e | Trained CPU path observed. Requalify after integration. |
| qwen-small | [Qwen/Qwen2.5-0.5B](https://huggingface.co/Qwen/Qwen2.5-0.5B/tree/060db6499f32faf8b98477b0a26969ef7d8b9987) at 060db6499f32faf8b98477b0a26969ef7d8b9987 | Proposed second trained reference. Local weights and numerical results pending. |

Use base-model plain completion, CPU float32, evaluation mode, eager attention and disabled KV cache for the reference experiments. No chat template or unrecorded generation settings. Tokenization must be checked independently on each checkpoint. The existing laptop GPU is optional. Do not infer CUDA availability from its presence.

## Registration sequence

1. Extend [model registry](../../backend/core/model_registry.py) with an operator-controlled manifest selected by proposed EVALS_MODEL_REGISTRY_PATH. Each entry names a unique target ID, tenant, model and pinned revisions, allowed operations, rights, device profile and caps. Keep provider secrets outside the manifest.
2. Import current EVALS_FORENSICS_* and EVALS_GRAY_BOX_* settings as compatibility entries. Reject duplicate IDs or conflicting metadata at startup. Do not let browser input select model paths, hooks or executable code.
3. Stage approved snapshots before a run. Verify config, tokenizer, weights and manifest digests. Use local-only loading with remote code disabled. An absent file yields a specific unavailable reason without a network fallback.
4. Resolve actual module paths and shapes. Verify vocabulary bounds, maximum sequence length, hidden width, layer count, attention topology and final projection. Family names alone cannot prove compatibility. An unknown site disables that capability.
5. Run a bounded smoke inference, capture, sham, cleanup and direct final-logit comparison. Advertise only verified operations allowed by the tenant and user. Persist a fingerprint of checkpoint, tokenizer, model config, adapter, runtime, dtype, device and inference settings. Compare it again at claim time.

`EVALS_MODEL_REGISTRY_PATH` points to a JSON array of operator registrations. Each registration has `target_id`, `tenant_id`, `model_id`, `revision`, `tokenizer_revision`, `operations`, `rights`, and `files`. The `files` object maps every recognized cached checkpoint file to its `sha256:` digest. The registry requires `config.json`, `tokenizer.json`, and `model.safetensors`. Include other recognized files present in the snapshot, such as `tokenizer_config.json`, `generation_config.json`, `merges.txt`, and `vocab.json`.

Use `device: "cpu"` with `adapter: "transformer"`. Both fields have these defaults. Optional `caps` fields are `max_forward_passes`, `max_activation_elements`, and `max_memory_mb`. Configure the API and external worker with the same manifest and Hugging Face cache. Keep the existing GPT-2 and gray-box environment entries for compatibility. A manifest cannot reuse their target IDs when those entries are active.

## Operations

| Operation | Minimum condition |
|---|---|
| Observe text | Approved callable and observe right |
| Provider metadata | Passed signal check for this exact provider configuration |
| Inspect activations | Observe and instrument rights with supported hook |
| Patch or ablate | Inspection prerequisites plus intervene and validated component |
| Retain or export raw tensors | Explicit export_tensors right, current scope and unexpired evidence |

## Budget and device checks

Compute grid size as inputs × seeds × layers × aligned positions × components. Count all baseline, donor, control and scored passes, including sequence continuations. Estimate selected elements using actual activation shapes and include attention matrix cost. Present estimates separately from measured peaks. Reject empty selections, invalid positions, context overflow and estimates over the configured caps before loading large tensors.

Enforce the existing runtime, CPU, memory and activation limits in the worker. Record measured resource use even for failed attempts. Keep one resident model per inference job. If CUDA is requested, verify the installed PyTorch build, device, available memory, supported precision and cleanup. Require an explicit new plan to change device or precision. Test CUDA with its own tolerance and disclose cross-device differences. A CPU-only release must identify CUDA as unqualified.

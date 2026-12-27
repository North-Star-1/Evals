"""Run the local OB4 and DX2 reference workflows without network access."""

import argparse
import json
from pathlib import Path
from time import perf_counter_ns

from pydantic import ValidationError

from backend.core.comparison_budget import ResourceShape
from backend.core.checkpoint_replay import (
    OfflineBoundary, ReferenceError, ReplayBundle, ReplayPlan, TimingPlan, build_bundle,
    compare_replay, observe_reference, replay_environment, verify_environment,
)
from backend.core.forensics_adapter import TransformerForensicsAdapter
from backend.core.fresh_inference import observe_fresh_forwards
from backend.core.model_registry import configured_checkpoint_cache, resolve_approved_checkpoint
from backend.core.registration_dispatch import RegistrationError, operator_checkpoint_registry
from backend.core.stream_timing import StreamReport, Tariff, measure_stream


MAX_RECORD_BYTES = 32 * 1024 * 1024


def read_record(path, model):
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_RECORD_BYTES + 1)
    except FileNotFoundError as exc:
        raise ReferenceError("prerequisite_missing", f"file:{path.name}") from exc
    if len(raw) > MAX_RECORD_BYTES:
        raise ReferenceError("invalid_evidence", f"file:{path.name}")
    try:
        return model.model_validate_json(raw)
    except ValidationError as exc:
        raise ReferenceError("invalid_evidence", f"file:{path.name}") from exc


def checkpoint(target_id, *, replay):
    try:
        entry = next((entry for entry in operator_checkpoint_registry() if entry.target_id == target_id), None)
    except RegistrationError as exc:
        raise ReferenceError("prerequisite_missing", "operator_checkpoint_registry") from exc
    if entry is None:
        raise ReferenceError("prerequisite_missing", "operator_checkpoint")
    rights = {"observe", "instrument", "export_tensors"} if replay else {"observe"}
    operations = {"behavioral", "capture"} if replay else {"behavioral"}
    if not rights <= entry.rights or not operations <= entry.operations:
        raise ReferenceError("checkpoint_rights_unavailable", "operator_checkpoint")
    if entry.device != "cpu" or entry.adapter != "transformer" or entry.dtype not in (None, "float32"):
        raise ReferenceError("unsupported_reference_profile", "operator_checkpoint")
    return entry


def stream_tokens(adapter, limit):
    """Yield every next token as it is generated, before the next forward."""
    tokens = adapter.tokens
    if tokens.shape[1] + limit > adapter._max_context():
        raise ReferenceError("reference_context_limit", "generation")
    eos = adapter.model.generation_config.eos_token_id
    stop = {eos} if isinstance(eos, int) else set(eos or [])
    with observe_fresh_forwards(adapter.model) as forwards, adapter.torch.inference_mode():
        emitted = 0
        for _ in range(limit):
            logits = adapter.model(tokens, use_cache=False).logits[0, -1]
            if logits.shape != (adapter.model.config.vocab_size,) or not logits.isfinite().all().item():
                raise ReferenceError("full_logit_vector_unavailable", "generation")
            token = int(logits.argmax())
            emitted += 1
            yield token
            if token in stop:
                break
            tokens = adapter.torch.cat((tokens, tokens.new_tensor([[token]])), dim=1)
        if forwards.count != emitted:
            raise ReferenceError("fresh_forward_count_mismatch", "generation")


def prepare_checkpoint(entry, plan, bundle):
    if bundle and (entry.model_id, entry.revision, entry.artifact_digest) != (
        bundle.model_id, bundle.revision, bundle.checkpoint_digest,
    ):
        raise ReferenceError("prerequisite_changed", "checkpoint:identity")
    cache = configured_checkpoint_cache()
    try:
        snapshot, profile = resolve_approved_checkpoint(entry, cache, TransformerForensicsAdapter.adapter_version)
    except (OSError, ValueError) as exc:
        detail = str(exc)
        reason = "prerequisite_changed" if "digest differs" in detail or "manifest does not match" in detail else "prerequisite_missing"
        raise ReferenceError(reason, "checkpoint:inventory") from exc
    if bundle and profile["fingerprint"] != bundle.runtime_fingerprint:
        raise ReferenceError("prerequisite_changed", "checkpoint:runtime_fingerprint")
    if isinstance(plan, TimingPlan):
        passes = len(plan.cases) * (plan.repetitions + plan.warmup_repetitions) * plan.max_new_tokens
    else:
        passes = len(plan.cases) * (1 + plan.max_new_tokens)
        if len(plan.cases) * profile["architecture"]["hidden_size"] > entry.caps.max_activation_elements:
            raise ReferenceError("reference_activation_budget", "capture")
    if passes > entry.caps.max_forward_passes:
        raise ReferenceError("reference_forward_budget", "generation")
    shape = ResourceShape.read(snapshot, profile)
    estimate = shape.estimate("decoded_text", lengths=[min(512, profile["architecture"]["context_length"])],
                              repeats=1, sites=0, heads=0, generation_tokens=plan.max_new_tokens, score_passes=0)
    retained = 4 * len(plan.cases) * shape.hidden if isinstance(plan, ReplayPlan) else 0
    if estimate.working_bytes + retained > entry.caps.max_memory_mb * 1024 ** 2:
        raise ReferenceError("reference_memory_budget", "checkpoint:estimate")
    return cache, profile


def open_adapter(entry, plan, cache, profile):
    import torch

    torch.set_num_threads(plan.threads)
    torch.use_deterministic_algorithms(True)
    return TransformerForensicsAdapter(
        model_id=entry.model_id, revision=entry.revision, prompt=plan.cases[0].prompt,
        checkpoint=entry, cache=cache, runtime_fingerprint=profile["fingerprint"],
    )


def execute(args):
    if args.command == "verify-ob4":
        return read_record(args.report, StreamReport).model_dump(mode="json")
    boundary = OfflineBoundary()
    try:
        bundle = read_record(args.bundle, ReplayBundle) if args.command == "dx2" else None
        replay = args.command != "ob4"
        plan = bundle.plan if bundle else read_record(args.plan, ReplayPlan if replay else TimingPlan)
        entry = checkpoint(plan.target_id, replay=replay)
        environment = replay_environment() if replay else None
        if bundle:
            verify_environment(bundle.environment, environment)
        cache, profile = prepare_checkpoint(entry, plan, bundle)
        tariff = read_record(args.tariff, Tariff) if not replay and args.tariff else None
        start = perf_counter_ns()
        adapter = open_adapter(entry, plan, cache, profile)
        if not replay:
            return measure_stream(adapter, entry, plan, tariff, perf_counter_ns() - start, stream_tokens).model_dump(mode="json")
        rows = observe_reference(adapter, plan, stream_tokens)
        if bundle:
            result = compare_replay(bundle, rows)
            return {**result, "network_boundary": "python_socket_and_child_process_audit", "network_attempts": 0}
        return build_bundle(entry, adapter, plan, environment, rows).model_dump(mode="json")
    finally:
        boundary.check()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    measure = commands.add_parser("ob4", help="Measure actual local token emission timing and usage")
    measure.add_argument("plan", type=Path)
    measure.add_argument("--tariff", type=Path)
    commands.add_parser("verify-ob4", help="Verify retained timing, usage and tariff arithmetic").add_argument("report", type=Path)
    commands.add_parser("record", help="Record a local checkpoint replay bundle").add_argument("plan", type=Path)
    commands.add_parser("dx2", help="Repeat a frozen local reference with network access denied").add_argument("bundle", type=Path)
    args = parser.parse_args(argv)
    try:
        result = execute(args)
    except ReferenceError as exc:
        print(json.dumps({"status": "rejected", "reason": exc.reason, "locator": exc.locator}, sort_keys=True))
        return 2
    except (OSError, ImportError, ValueError, RuntimeError) as exc:
        print(json.dumps({"status": "rejected", "reason": "reference_execution_failed", "error_type": type(exc).__name__}, sort_keys=True))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 1 if result.get("status") == "diverged" else 0


if __name__ == "__main__":
    raise SystemExit(main())

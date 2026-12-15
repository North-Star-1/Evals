"""Standalone capture jobs. Only the child loads the configured checkpoint."""
import json
from multiprocessing import get_context
from time import monotonic

from backend.core.forensics import capture_activations, run_internal_intervention
from backend.core.forensics_adapter import TransformerForensicsAdapter


def execute_job(*, factory, plan, capabilities, kind, prompt, patch_prompt, target_token, seeds, intervention):
    adapter = factory(prompt=prompt, patch_prompt=patch_prompt)
    try:
        if (adapter.model_id, adapter.revision) != (plan.model_id, plan.model_revision):
            raise ValueError("Worker adapter identity mismatch")
        if kind == "capture":
            result = capture_activations(
                plan=plan, tenant_id=plan.tenant_id, capabilities=capabilities, adapter=adapter,
            )
        else:
            layer, token = intervention["layer"], intervention["token_index"]
            if layer not in plan.layers or token not in plan.token_indices:
                raise ValueError("Intervention lies outside the approved capture scope")
            if hasattr(adapter, "validate_selection"):
                adapter.validate_selection([layer], [token], plan.max_elements)
            result = run_internal_intervention(
                capabilities=capabilities, approved=plan.approved, model_revision=plan.model_revision,
                seeds=seeds, intervention=intervention, execute=adapter.executor(target_token=target_token),
            )
    finally:
        adapter.clear_hooks()

    update = {kind: result.model_dump(mode="json"), "status": "completed"}
    if isinstance(adapter, TransformerForensicsAdapter):
        update["execution"] = {
            "model_id": adapter.model_id, "model_revision": adapter.revision,
            "device": adapter.device, "dtype": adapter.dtype, "adapter_version": adapter.adapter_version,
            "tokenizer_version": adapter.tokenizer_version, "model_config_version": adapter.model_config_version,
            "inference_settings": {**adapter.inference_settings, "seeds": seeds},
            "hook_cleanup": adapter.verify_cleanup(),
            **({"runtime_fingerprint": adapter.runtime_fingerprint} if adapter.runtime_fingerprint else {}),
        }
    return update


def _child(send, job):
    with send:
        try:
            data = json.dumps(execute_job(**job), allow_nan=False).encode()
        except Exception:
            # Never send prompts, paths or model-loader exceptions to the parent.
            return
        send.send_bytes(data)


def run_isolated(**job):
    """Use a fresh interpreter per job and reap it on timeout, error or success."""
    context = get_context("spawn")
    deadline = monotonic() + job["plan"].max_runtime_seconds
    receive, send = context.Pipe(duplex=False)
    with receive, send:
        child = context.Process(target=_child, args=(send, job))
        child.start()
        send.close()
        try:
            if not receive.poll(max(0, deadline - monotonic())):
                raise TimeoutError
            # A plan can retain up to one million floating-point elements.
            data = receive.recv_bytes(maxlength=32 * 1024 * 1024)
            child.join(timeout=max(0, deadline - monotonic()))
            if child.is_alive():
                raise TimeoutError
            if child.exitcode:
                raise RuntimeError("Forensics worker failed")
            update = json.loads(data)
            update.setdefault("execution", {})["isolation"] = "spawn"
            return update
        finally:
            if child.is_alive():
                child.kill()
            child.join()
            child.close()

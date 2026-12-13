"""Part 14. Exercise the real GPT-2 hook paths, including failures mid-forward."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from multiprocessing import active_children, get_context
import os
from time import sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.api.app import configured_forensics
from backend.core.forensics import CapturePlan, capture_activations, resolve_capabilities
from backend.core.forensics_adapter import Gpt2ForensicsAdapter
from backend.core.investigation_worker import supervise_inference
from backend.tests.test_investigation_interventions import RIGHTS, TRAINED_REVISION


@pytest.mark.parametrize("revision", ["main", "latest", TRAINED_REVISION[:12]])
def test_refuse_unpinned_checkpoint_before_loading(revision):
    with pytest.raises(ValueError, match="pinned model commit"):
        Gpt2ForensicsAdapter(revision=revision, prompt="Test")


@pytest.fixture
def adapter(monkeypatch):
    """Use tiny deterministic blocks while exercising both pretrained loader calls."""
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    loads = []

    class Model(torch.nn.Module):
        dtype = torch.float32
        config = SimpleNamespace(n_embd=4, n_positions=8)

        def __init__(self):
            super().__init__()
            self.transformer = SimpleNamespace(h=[torch.nn.Identity(), torch.nn.Identity()])

        def forward(self, tokens, *, use_cache):
            hidden = torch.nn.functional.one_hot(tokens, num_classes=4).float()
            for block in self.transformer.h:
                hidden = block(hidden)
            return SimpleNamespace(logits=hidden)

    class Tokenizer:
        def __call__(self, prompt, *, return_tensors):
            return {"input_ids": torch.tensor([[1, 2, 3] if prompt == "recipient" else [2, 1]])}

        def decode(self, ids):
            return f"token-{ids[0]}"

        def encode(self, text, *, add_special_tokens):
            return [2]

    def loader(factory):
        def load(model_id, **options):
            loads.append(factory)
            assert model_id == "openai-community/gpt2"
            assert options["revision"] == TRAINED_REVISION
            assert options["local_files_only"] is True
            assert options["trust_remote_code"] is False
            return factory()
        return load

    monkeypatch.setattr(transformers.AutoTokenizer, "from_pretrained", loader(Tokenizer))
    monkeypatch.setattr(transformers.GPT2LMHeadModel, "from_pretrained", loader(Model))
    instance = Gpt2ForensicsAdapter(revision=TRAINED_REVISION, prompt="recipient", patch_prompt="donor")
    assert loads.count(Tokenizer) == loads.count(Model) == 1
    return instance


def test_scoped_capture_summary_and_preflight_denials(adapter):
    tenant = uuid4()
    scope = resolve_capabilities(mode="white_box", rights=list(RIGHTS), available_signals=["activations"])
    plan = CapturePlan(
        tenant_id=tenant, approved=True, model_id=adapter.model_id, model_revision=TRAINED_REVISION,
        layers=[1], token_indices=[0, 2], max_elements=8, retention_seconds=60,
    )
    calls = []
    with adapter.model.register_forward_pre_hook(lambda *_: calls.append(True)):
        def capture(**changes):
            return capture_activations(plan=plan.model_copy(update=changes), tenant_id=tenant,
                                       capabilities=scope, adapter=adapter)

        with pytest.raises(PermissionError, match="Raw tensor export"):
            capture(retain_raw_tensors=True)
        with pytest.raises(ValueError, match="element budget"):
            capture(max_elements=7)
        with pytest.raises(ValueError, match="outside the model input"):
            capture(token_indices=[3])
        assert not calls
        result = capture()
        assert calls == [True]
    assert result.raw_tensors is None
    assert result.summaries == {"layer.1": {"element_count": 8, "mean": 0.25, "min": 0, "max": 1}}
    assert adapter.capture(layers=[1], token_indices=[2, 0]) == {
        "layer.1": [[0, 0, 0, 1], [0, 1, 0, 0]],
    }


def test_selection_inspection_respects_redaction_and_invalid_indices(adapter):
    adapter.set_inputs(prompt="password=private", patch_prompt="Authorization: Bearer private")
    hidden = adapter.describe_selection(1, 0)
    for role in ("recipient", "donor"):
        assert set(hidden[role]) == {"omission_reason"}
        assert "redaction" in hidden[role]["omission_reason"]
    adapter.set_inputs(prompt="recipient", patch_prompt="donor")
    selected = adapter.describe_selection(1, 400)
    assert selected["recipient"] == {"id": 2, "text": "token-2"}
    assert "alignment" in selected["donor"]["omission_reason"]
    assert set(adapter.describe_selection(0, None)) == {"recipient"}


def check_cleanup(adapter, failure):
    blocks = adapter.model.transformer.h
    initial = [tuple(block._forward_hooks) for block in blocks]

    def clean():
        assert not adapter.handles
        assert [tuple(block._forward_hooks) for block in blocks] == initial

    def capture():
        return adapter.capture(layers=[0], token_indices=[1])

    expected = capture()
    clean()
    assert capture() == expected
    clean()
    execute = adapter.executor(target_token=" Paris")
    baseline = execute(seed=7, intervention=None)
    calls = 0

    def fail_after_hook(*_):
        nonlocal calls
        calls += 1
        assert len(blocks[0]._forward_hooks) == len(initial[0]) + 1
        if calls == (2 if failure == "recipient" else 1):
            raise RuntimeError("injected forward failure")

    # Block 0 has already fired. Fail inside block 1, before inference returns.
    with blocks[1].register_forward_pre_hook(fail_after_hook):
        with pytest.raises(RuntimeError, match="injected forward failure"):
            if failure == "capture":
                capture()
            else:
                execute(seed=7, intervention={"kind": "patch", "layer": 0,
                                              "token_index": 1, "donor_token_index": 0})
    clean()
    assert execute(seed=7, intervention=None) == baseline
    assert capture() == expected
    clean()


@pytest.mark.parametrize("failure", ["capture", "donor", "recipient"])
def test_forward_failure_leaves_next_job_clean(adapter, failure):
    check_cleanup(adapter, failure)


def trained_child(ready, stop):
    model = Gpt2ForensicsAdapter(revision=TRAINED_REVISION, prompt="The capital of France is",
                                 patch_prompt="They moved to Paris last year", device="cpu")
    check_cleanup(model, "recipient")
    ready.set()
    stop.wait()  # Simulate a stalled job with the trained model resident.


@pytest.mark.skipif(os.getenv("EVALS_TEST_TRAINED_GPT2") != "1", reason="Requires cached trained GPT-2")
def test_trained_hook_recovery_then_supervisor_kills_stalled_process(monkeypatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    context = get_context("spawn")
    ready, stop = context.Event(), context.Event()
    child = context.Process(target=trained_child, args=(ready, stop))
    child.start()
    try:
        for _ in range(120):
            if ready.wait(timeout=1):
                break
            assert child.is_alive(), f"Trained hook check failed with exit code {child.exitcode}"
        assert ready.is_set(), "Trained worker did not finish the hook checks within 120 seconds"
        reason, usage = supervise_inference(child, datetime.now(timezone.utc) + timedelta(seconds=1), {})
        assert reason == "runtime_budget_exhausted"
        assert usage["measurement"] == "sampled_process_tree"
        assert usage["peak_memory_bytes"] > 0
        assert not child.is_alive() and child.exitcode not in (0, None)
    finally:
        if child.is_alive():
            child.kill()
        child.join(timeout=5)
        child.close()


def test_reuse_weights_only_with_clean_hooks_and_new_tokens(adapter):
    original = adapter.model
    adapter.set_inputs(prompt="donor")
    assert adapter.model is original
    assert adapter.tokens.tolist() == [[2, 1]]
    assert adapter.patch_prompt is None
    with adapter.model.transformer.h[0].register_forward_hook(lambda *_: None):
        with pytest.raises(RuntimeError, match="forward hooks"):
            adapter.set_inputs(prompt="recipient")
    adapter.set_inputs(prompt="recipient")
    assert adapter.verify_cleanup()["forward_hooks_restored"]


def configure_checkpoint(monkeypatch, tenant):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("EVALS_FORENSICS_TENANT_ID", str(tenant))
    monkeypatch.setenv("EVALS_FORENSICS_MODEL_REVISION", TRAINED_REVISION)
    monkeypatch.setenv("EVALS_FORENSICS_DEVICE", "cpu")
    monkeypatch.setenv("EVALS_FORENSICS_RIGHTS", ",".join(RIGHTS))
    return configured_forensics()


def submit_capture(service, tenant, seconds):
    plan = CapturePlan(
        tenant_id=tenant, approved=False, model_id=Gpt2ForensicsAdapter.model_id,
        model_revision=TRAINED_REVISION, layers=[3], token_indices=[1], max_elements=768,
        max_runtime_seconds=seconds, retention_seconds=60,
    )
    job = service.submit(tenant_id=tenant, target_id="gpt2", mode="white_box", kind="capture",
                         plan=plan, prompt="The capital of France is")
    service._pool.submit(lambda: None).result(timeout=seconds + 10)
    return service.get(tenant, job)


@pytest.mark.skipif(os.getenv("EVALS_TEST_TRAINED_GPT2") != "1", reason="Requires cached trained GPT-2")
def test_configured_capture_returns_only_summary_from_fresh_child(monkeypatch):
    tenant = uuid4()
    service = configure_checkpoint(monkeypatch, tenant)
    try:
        result = submit_capture(service, tenant, 120)
        assert result["status"] == "completed", result
        assert result["capture"]["raw_tensors"] is None
        assert result["capture"]["summaries"]["layer.3"]["element_count"] == 768
        execution = result["execution"]
        assert execution["isolation"] == "spawn"
        assert execution["model_revision"] == execution["tokenizer_version"] == TRAINED_REVISION
        assert execution["hook_cleanup"]["forward_hooks_restored"]
    finally:
        service.close()


def stalled_loader(**kwargs):
    sleep(60)


def test_standalone_timeout_reaps_child_and_releases_pool(monkeypatch):
    tenant = uuid4()
    service = configure_checkpoint(monkeypatch, tenant)
    existing = {child.pid for child in active_children()}
    try:
        service.targets["gpt2"] = replace(service.targets["gpt2"], adapter_factory=stalled_loader)
        result = submit_capture(service, tenant, 1)
        assert result["status"] == "failed"
        assert result["stop_reason"] == "runtime_budget_exhausted"
        assert result["capture"] is None
        assert not {child.pid for child in active_children()} - existing
    finally:
        service.close()

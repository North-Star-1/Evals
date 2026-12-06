"""Part 19 test-first contracts using synthetic adapters and activation arrays.

Proposed backend.core.forensics interfaces are pending. These tests require
neither model downloads nor a GPU and do not validate real instrumentation.
"""
from uuid import uuid4

import pytest

from backend.core.tenancy import TenantIsolationError


@pytest.fixture
def forensics():
    from backend.core import forensics
    return forensics


@pytest.mark.parametrize(
    ("mode", "rights", "signals", "allowed"),
    [
        ("black_box", ["observe"], ["text"], ["text"]),
        ("black_box", ["observe", "instrument"], ["text", "activations"], ["text"]),
        ("gray_box", ["observe"], ["text", "logits"], ["text", "logits"]),
        ("gray_box", ["observe"], ["text"], ["text"]),
        ("white_box", ["observe", "instrument"], ["text", "activations"], ["text", "activations"]),
    ],
)
def test_capabilities_follow_explicit_mode_rights_and_available_signals(
    forensics, mode, rights, signals, allowed,
):
    capability = forensics.resolve_capabilities(
        mode=mode, rights=rights, available_signals=signals,
    )
    assert set(capability.allowed_signals) == set(allowed)
    assert capability.mode == mode


def test_white_box_without_instrumentation_rights_is_rejected(forensics):
    with pytest.raises(PermissionError):
        forensics.resolve_capabilities(
            mode="white_box", rights=["observe"], available_signals=["text", "activations"],
        )


def test_logits_alone_cannot_authorize_activation_interventions(forensics):
    capability = forensics.resolve_capabilities(
        mode="gray_box", rights=["observe"], available_signals=["text", "logits"],
    )
    assert capability.can_intervene is False
    assert "activations" not in capability.allowed_signals


class SyntheticAdapter:
    model_id = "synthetic-open-model"
    revision = "a" * 40

    def __init__(self, *, fail=False):
        self.calls = []
        self.cleaned = False
        self.fail = fail

    def capture(self, *, layers, token_indices):
        self.calls.append((layers, token_indices))
        if self.fail:
            raise RuntimeError("Synthetic hook failure")
        return {"layer.0": [[1.0, 3.0]]}

    def clear_hooks(self):
        self.cleaned = True


@pytest.fixture
def capture_plan(forensics):
    return forensics.CapturePlan(
        tenant_id=uuid4(),
        model_id=SyntheticAdapter.model_id,
        model_revision=SyntheticAdapter.revision,
        approved=True,
        layers=[0],
        token_indices=[1],
        max_elements=2,
        retain_raw_tensors=False,
        retention_seconds=3600,
    )


def _white_box(forensics):
    return forensics.resolve_capabilities(
        mode="white_box",
        rights=["observe", "instrument", "intervene"],
        available_signals=["text", "activations"],
    )


def _capture(forensics, plan, adapter, **overrides):
    return forensics.capture_activations(**({
        "plan": plan, "tenant_id": plan.tenant_id,
        "capabilities": _white_box(forensics), "adapter": adapter,
    } | overrides))


def test_capture_selects_only_approved_layers_and_tokens_and_stores_summary(forensics, capture_plan):
    adapter = SyntheticAdapter()
    result = _capture(forensics, capture_plan, adapter)
    assert adapter.calls == [([0], [1])]
    assert adapter.cleaned is True
    assert result.model_revision == SyntheticAdapter.revision
    assert result.summaries["layer.0"]["element_count"] == 2
    assert result.summaries["layer.0"]["mean"] == pytest.approx(2.0)
    assert result.raw_tensors is None


@pytest.mark.parametrize(
    "override",
    [{"approved": False}, {"model_revision": "latest"}, {"model_revision": "b" * 40}],
    ids=["unapproved", "mutable-revision", "adapter-revision-mismatch"],
)
def test_capture_rejects_invalid_scope_before_instrumentation(forensics, capture_plan, override):
    adapter = SyntheticAdapter()
    with pytest.raises((ValueError, PermissionError)):
        plan = forensics.CapturePlan.model_validate(capture_plan.model_dump() | override)
        _capture(forensics, plan, adapter)
    assert adapter.calls == []


def test_capture_denies_cross_tenant_execution(forensics, capture_plan):
    adapter = SyntheticAdapter()
    with pytest.raises(TenantIsolationError):
        _capture(forensics, capture_plan, adapter, tenant_id=uuid4())
    assert adapter.calls == []


def test_api_only_capture_is_rejected_before_instrumentation(forensics, capture_plan):
    adapter = SyntheticAdapter()
    capabilities = forensics.resolve_capabilities(
        mode="black_box", rights=["observe"], available_signals=["text"],
    )
    with pytest.raises(PermissionError):
        _capture(forensics, capture_plan, adapter, capabilities=capabilities)
    assert adapter.calls == []


def test_capture_enforces_element_limit_and_cleans_hooks(forensics, capture_plan):
    adapter = SyntheticAdapter()
    limited = capture_plan.model_copy(update={"max_elements": 1})
    with pytest.raises(ValueError):
        _capture(forensics, limited, adapter)
    assert adapter.cleaned is True


def test_failed_capture_always_cleans_hooks(forensics, capture_plan):
    adapter = SyntheticAdapter(fail=True)
    with pytest.raises(RuntimeError, match="Synthetic hook failure"):
        _capture(forensics, capture_plan, adapter)
    assert adapter.cleaned is True


def test_raw_tensor_retention_requires_export_permission(forensics, capture_plan):
    adapter = SyntheticAdapter()
    raw_plan = capture_plan.model_copy(update={"retain_raw_tensors": True})
    with pytest.raises(PermissionError):
        _capture(forensics, raw_plan, adapter)
    assert adapter.calls == []


@pytest.mark.parametrize(
    "override",
    [{"layers": []}, {"layers": [-1]}, {"token_indices": []},
     {"token_indices": [-1]}, {"max_elements": 0}, {"retention_seconds": 0}],
)
def test_capture_plan_rejects_unbounded_or_invalid_selection(forensics, capture_plan, override):
    with pytest.raises(ValueError):
        forensics.CapturePlan.model_validate(capture_plan.model_dump() | override)


@pytest.mark.parametrize("kind", ["patch", "ablate"])
def test_internal_intervention_uses_matched_controls_and_reports_counterexamples(forensics, kind):
    calls = []

    def execute(*, seed, intervention):
        calls.append((seed, intervention))
        return {"score": 0.5 if intervention is None else (1.0 if seed == 11 else 0.25)}

    intervention = {"kind": kind, "layer": 0, "token_index": 1}
    report = forensics.run_internal_intervention(
        capabilities=_white_box(forensics), approved=True,
        model_revision=SyntheticAdapter.revision,
        seeds=[11, 22], intervention=intervention, execute=execute,
    )
    assert calls == [(11, None), (11, intervention), (22, None), (22, intervention)]
    assert report.mean_effect == pytest.approx(0.125)
    assert report.counterexample_seeds == [22]
    assert report.model_revision == SyntheticAdapter.revision
    assert report.limitations


def test_unapproved_intervention_does_not_execute_model(forensics):
    def unexpected_execution(**kwargs):
        pytest.fail("Unapproved intervention executed model")

    with pytest.raises(PermissionError):
        forensics.run_internal_intervention(
            capabilities=_white_box(forensics), approved=False,
            model_revision=SyntheticAdapter.revision, seeds=[11],
            intervention={"kind": "ablate", "layer": 0, "token_index": 1},
            execute=unexpected_execution,
        )


def test_forensics_jobs_use_separate_worker_pool(forensics, capture_plan):
    assert forensics.worker_pool_for(capture_plan) == "forensics_gpu"


def test_authorized_raw_capture_retains_explicit_scope_and_retention(forensics, capture_plan):
    capabilities = forensics.resolve_capabilities(
        mode="white_box",
        rights=["observe", "instrument", "export_tensors"],
        available_signals=["text", "activations"],
    )
    plan = capture_plan.model_copy(update={"retain_raw_tensors": True})
    result = _capture(forensics, plan, SyntheticAdapter(), capabilities=capabilities)
    assert result.raw_tensors == {"layer.0": [[1.0, 3.0]]}
    assert result.retention_seconds == plan.retention_seconds


def test_observation_rights_do_not_grant_intervention_execution(forensics):
    capabilities = forensics.resolve_capabilities(
        mode="white_box", rights=["observe", "instrument"],
        available_signals=["text", "activations"],
    )
    def unexpected_execution(**kwargs):
        pytest.fail("Read-only capability executed an intervention")

    with pytest.raises(PermissionError):
        forensics.run_internal_intervention(
            capabilities=capabilities, approved=True,
            model_revision=SyntheticAdapter.revision, seeds=[11],
            intervention={"kind": "patch", "layer": 0, "token_index": 1},
            execute=unexpected_execution,
        )

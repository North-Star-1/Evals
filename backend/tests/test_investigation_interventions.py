"""v0.3 M3 contracts on the durable investigation path.

The intervention plan and result fields are provisional. The default suite uses
a deterministic adapter. Set EVALS_TEST_TRAINED_GPT2=1 to run the separate-worker
check against the locally cached trained checkpoint documented in DEMO.md.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.api.app import configured_forensics, create_app
from backend.core.auth import Role, TokenService
from backend.core.forensics import TokenAlignmentError
from backend.core.forensics_adapter import Gpt2ForensicsAdapter, TransformerForensicsAdapter
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.model_registry import file_digest
from backend.tests.test_investigations_api import save_plan, submit_run


REVISION = "a" * 40
TRAINED_REVISION = "607a30d783dfa663caf39e06633721c8d4cfcd7e"
MODEL_ID = "synthetic-interventions"
TOLERANCE = 0.001
RIGHTS = ("observe", "instrument", "intervene")


class ControlledAdapter:
    model_id = MODEL_ID
    revision = REVISION
    device = "cpu"
    dtype = "float32"
    score_offset = 0
    sham_offset = 0

    def __init__(self, *, prompt, patch_prompt=None):
        self.prompt = prompt
        self.patch_prompt = patch_prompt

    def generate(self, *, seed):
        pytest.fail("An internal intervention must score the declared token")

    def validate_selection(self, layers, token_indices, max_elements):
        if max_elements < 4:
            raise ValueError("Activation element budget exceeded")

    def executor(self, *, target_token):
        assert target_token == " Paris"

        def execute(*, seed, intervention):
            kind = intervention["kind"] if intervention else "baseline"
            if kind == "patch" and self.patch_prompt == "Invalid donor alignment":
                raise ValueError("Donor token alignment is unavailable")
            patch_score = 0.625 if self.prompt == "The capital of France is" else 0.25
            scores = {"baseline": 0.25, "sham": 0.25 + self.sham_offset, "patch": patch_score, "ablate": 0.125}
            return {"score": scores[kind] + self.score_offset}

        return execute

    def clear_hooks(self):
        pass


@pytest.fixture
def internal_plan():
    return {
        "operation": "intervention",
        "input_set_version": "capital-prompts-v1",
        "inputs": [
            {
                "id": "repeat",
                "group": "repeatability",
                "prompt": "The capital of France is",
                "donor_prompt": "They moved to Paris last year",
                "token_alignment": {
                    "rule": "explicit_token_indices",
                    "donor_token_index": 3,
                    "recipient_token_index": 4,
                },
            },
            {
                "id": "held-out",
                "group": "held_out",
                "prompt": "France has a capital city called",
                "donor_prompt": "Yesterday we visited Paris together",
                "token_alignment": {
                    "rule": "explicit_token_indices",
                    "donor_token_index": 3,
                    "recipient_token_index": 5,
                },
            },
        ],
        "metric": {"name": "next_token_probability", "units": "probability", "target_token": " Paris"},
        "expected_direction": "increase",
        "absolute_tolerance": TOLERANCE,
        "intervention": {"kind": "patch", "layer": 3},
        "repetitions": 2,
        "seeds": [7, 17],
        "resource_limit": {"max_runtime_seconds": 5, "max_activation_elements": 1024},
    }


@pytest.fixture
def open_workspace(tmp_path):
    tenant = uuid4()
    tokens = TokenService(signing_secret="m3-test-only-signing-secret")

    @contextmanager
    def open_api(adapter=ControlledAdapter, *, rights=RIGHTS, role=Role.DEVELOPER, artifacts=None):
        target = ForensicsTarget(
            tenant_id=tenant, model_id=MODEL_ID, revision=REVISION, rights=rights,
            available_signals=("text", "activations"), adapter_factory=adapter,
        )
        actor = uuid4()
        token = tokens.issue_actor_token(tenant, actor, role)
        app = create_app(
            token_service=tokens, db_path=tmp_path / "internal.db",
            artifact_store=artifacts,
            forensics_service=ForensicsService({"internal": target}),
        )
        with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
            yield client, str(actor)

    return open_api


def new_investigation(client, *, target_id="internal"):
    response = client.post(
        "/investigations",
        json={"target_id": target_id, "question": "Does the selected activation affect this next token?"},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def terminal_run(client, url, *, timeout=5):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        response = client.get(url)
        assert response.status_code == 200, response.text
        run = response.json()
        if run["status"] not in {"queued", "running"}:
            return run
        sleep(0.15 if timeout == 5 else 2)
    pytest.fail("Intervention run did not reach a terminal state")


def execute(client, investigation, version, *, key="m3-run", **lineage):
    accepted = submit_run(client, investigation, version, key=key, **lineage)
    assert accepted.status_code == 202, accepted.text
    return terminal_run(client, accepted.json()["status_url"])


def arm_scores(run):
    return {
        (row["input_id"], row["repetition"], row["seed"], row["condition"]): row["score"]
        for row in run["observations"]
    }


def test_report_preserves_sham_controls_alignment_and_held_out_counterexamples(open_workspace, internal_plan):
    with open_workspace() as (client, _):
        investigation = new_investigation(client)
        saved = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, saved["version"])

    assert run["status"] == "succeeded", run
    assert run["operation"] == "intervention"
    assert run["target"]["requested_revision"] == REVISION
    assert run["target"]["access_mode"] == "white_box"
    assert run["execution"]["device"] == "cpu"
    assert run["execution"]["dtype"] == "float32"
    assert run["plan"]["metric"] == internal_plan["metric"]
    assert run["plan"]["inputs"] == internal_plan["inputs"]
    assert run["plan"]["intervention"]["layer"] == 3
    assert run["plan"]["absolute_tolerance"] == TOLERANCE
    assert len(run["observations"]) == 12
    assert {arm["observed_revision"] for arm in run["observations"]} == {REVISION}
    scores = arm_scores(run)
    assert len(scores) == 12
    assert len(run["pairs"]) == 4
    for pair in run["pairs"]:
        key = (pair["input_id"], pair["repetition"], pair["seed"])
        baseline, sham, changed = (scores[(*key, condition)] for condition in ("baseline", "sham", "intervention"))
        assert baseline == sham == 0.25
        assert pair["effect"] == pytest.approx(changed - baseline)
        assert pair["sham_effect"] == pytest.approx(sham - baseline)
        if pair["input_id"] == "held-out":
            assert pair["group"] == "held_out"
            assert pair["effect"] == 0
            assert pair["counterexample"] is None
            assert pair["hypothesis_status"] == "inconclusive"
        else:
            assert pair["group"] == "repeatability"
            assert pair["effect"] == pytest.approx(0.375)
            assert pair["counterexample"] is False


def test_unusable_donor_alignment_retains_controls_and_excludes_the_pair(open_workspace, internal_plan):
    adapters = []

    class AlignmentFailureAdapter(ControlledAdapter):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.hooks = []
            adapters.append(self)

        def executor(self, *, target_token):
            execute_arm = super().executor(target_token=target_token)

            def execute(*, seed, intervention):
                if intervention and intervention["kind"] == "patch":
                    self.hooks.append("temporary intervention hook")
                return execute_arm(seed=seed, intervention=intervention)

            return execute

        def clear_hooks(self):
            self.hooks.clear()

    example = {**internal_plan["inputs"][0], "donor_prompt": "Invalid donor alignment"}
    internal_plan.update(inputs=[example], seeds=[7], repetitions=1)
    with open_workspace(AlignmentFailureAdapter) as (client, _):
        investigation = new_investigation(client)
        saved = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, saved["version"])

    assert run["outcome"] == "inconclusive"
    arms = {arm["condition"]: arm for arm in run["observations"]}
    assert arms["baseline"]["score"] == arms["sham"]["score"] == 0.25
    assert arms["intervention"]["score"] is None
    assert "align" in arms["intervention"]["missing_reason"].lower()
    assert run["scored_pairs"] == 0
    assert run["pairs"][0]["effect"] is None
    assert adapters and all(not adapter.hooks for adapter in adapters)


def test_activation_budget_rejects_out_of_scope_measurement(open_workspace, internal_plan):
    class BudgetAdapter(ControlledAdapter):
        def executor(self, *, target_token):
            pytest.fail("Over-budget selection reached the model")

    with open_workspace(BudgetAdapter) as (client, _):
        investigation = new_investigation(client)
        save_plan(client, investigation, internal_plan)
        limited = save_plan(client, investigation, {
            **internal_plan, "resource_limit": {"max_runtime_seconds": 5, "max_activation_elements": 1},
        })
        run = execute(client, investigation, limited["version"])

    assert run["status"] == "failed", run
    assert run["scored_pairs"] == 0
    assert run.get("error") or any(arm.get("missing_reason") for arm in run["observations"])
    assert all(arm["score"] is None for arm in run["observations"])


def test_null_effect_remains_a_reportable_outcome(open_workspace, internal_plan):
    internal_plan.update(inputs=internal_plan["inputs"][1:], seeds=[7], repetitions=1)
    with open_workspace() as (client, _):
        investigation = new_investigation(client)
        saved = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, saved["version"])

    assert run["status"] == "succeeded", run
    assert run["outcome"] == "null_effect"
    assert run["planned_pairs"] == run["scored_pairs"] == 1
    assert run["mean_effect"] == 0


def test_failed_sham_retains_measurements_and_limits_interpretation(open_workspace, internal_plan):
    class ShamDriftAdapter(ControlledAdapter):
        sham_offset = 0.05

    internal_plan.update(inputs=internal_plan["inputs"][:1], seeds=[7], repetitions=1)
    with open_workspace(ShamDriftAdapter) as (client, _):
        investigation = new_investigation(client)
        saved = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, saved["version"])

    assert run["outcome"] == "inconclusive"
    assert len(arm_scores(run)) == 3
    assert run["pairs"][0]["sham_effect"] == pytest.approx(0.05)
    assert any("sham" in limitation.lower() for limitation in run["limitations"])


@pytest.mark.parametrize(("offset", "within_tolerance"), [(0.0005, True), (0.01, False)])
def test_second_engineer_reopens_and_reruns_the_frozen_plan(
    open_workspace, internal_plan, offset, within_tolerance,
):
    class ReproductionAdapter(ControlledAdapter):
        score_offset = offset

    with open_workspace() as (client, author):
        investigation = new_investigation(client)
        saved = save_plan(client, investigation, internal_plan)
        original = execute(client, investigation, saved["version"])
        updated = save_plan(client, investigation, {**internal_plan, "absolute_tolerance": 0.1})
        assert updated["version"] != saved["version"]

    with open_workspace(ReproductionAdapter) as (client, engineer):
        assert engineer != author
        reopened = client.get(original["status_url"])
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["plan"]["absolute_tolerance"] == TOLERANCE
        rerun = execute(
            client, investigation, saved["version"], key="independent-m3-rerun",
            source_run_id=original["run_id"],
        )
        assert client.get(original["status_url"]).json()["observations"] == original["observations"]

    assert rerun["run_id"] != original["run_id"]
    assert rerun["plan_version"] == original["plan_version"]
    assert rerun["source_run_id"] == original["run_id"]
    original_scores, repeated_scores = arm_scores(original), arm_scores(rerun)
    assert original_scores.keys() == repeated_scores.keys()
    assert max(abs(original_scores[key] - repeated_scores[key]) for key in original_scores) == pytest.approx(offset)
    reproduction = rerun["reproduction"]
    assert reproduction["absolute_tolerance"] == TOLERANCE
    assert reproduction["within_tolerance"] is within_tolerance
    if not within_tolerance:
        assert reproduction["limitations"]


def test_intervention_raw_export_requires_its_own_permission(open_workspace, internal_plan):
    with open_workspace() as (client, _):
        investigation = new_investigation(client)
        save_plan(client, investigation, internal_plan)
        denied = client.post(
            f"/investigations/{investigation}/plans",
            json={**internal_plan, "retain_raw_tensors": True},
            headers={"Idempotency-Key": "request-raw-tensors"},
        )
        if denied.status_code == 201:
            denied = submit_run(
                client, investigation, denied.json()["version"], key="execute-raw-tensor-plan",
            )
        assert denied.status_code == 403, denied.text
        assert client.get(f"/investigations/{investigation}").json()["runs"] == []


def test_raw_activation_evidence_requires_current_export_rights(open_workspace, internal_plan):
    class CaptureAdapter(ControlledAdapter):
        def capture(self, *, layers, token_indices):
            return {f"layer.{layers[0]}": [[1.0, 2.0, 3.0, 4.0]]}

    rights = (*RIGHTS, "export_tensors")
    internal_plan.update(inputs=internal_plan["inputs"][:1], seeds=[7], repetitions=1, retain_raw_tensors=True)
    with open_workspace(CaptureAdapter, rights=rights) as (client, _):
        investigation = new_investigation(client)
        saved = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, saved["version"])
        assert run["status"] == "succeeded", run
        baseline = next(arm for arm in run["observations"] if arm["condition"] == "baseline")
        assert baseline["activation_summaries"] == {
            "layer.3": {"element_count": 4, "mean": 2.5, "min": 1.0, "max": 4.0}
        }
        assert "raw_tensors" not in baseline
        raw = next(item for item in run["artifacts"] if item["redaction_class"] == "raw_tensors")
        response = client.get(raw["export_url"])
        assert response.status_code == 200, response.text
        assert response.json()["tensors"] == {"layer.3": [[1.0, 2.0, 3.0, 4.0]]}

    for actor_rights, role in [(RIGHTS, Role.DEVELOPER), (rights, Role.REVIEWER)]:
        with open_workspace(CaptureAdapter, rights=actor_rights, role=role) as (client, _):
            restricted = client.get(run["status_url"]).json()
            assert "denied" in restricted["unavailable_signals"]["raw_tensors"]
            assert all(item["id"] != raw["id"] for item in restricted["artifacts"])
            assert client.get(raw["url"]).status_code == 403
            assert client.get(raw["export_url"]).status_code == 403


def test_torch_adapter_preserves_sham_and_uses_the_explicit_donor_index():
    torch = pytest.importorskip("torch")

    class Model(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.layer = torch.nn.Identity()
            self.transformer = SimpleNamespace(h=[self.layer])
            self.config = SimpleNamespace(n_embd=4, n_positions=8)

        def forward(self, tokens, *, use_cache):
            logits = self.layer(torch.nn.functional.one_hot(tokens, num_classes=4).float()) * 2
            return SimpleNamespace(logits=logits)

    class Tokenizer:
        def encode(self, text, *, add_special_tokens):
            return [2]

        def __call__(self, prompt, *, return_tensors):
            return {"input_ids": torch.tensor([[2, 3]])}

    adapter = Gpt2ForensicsAdapter.__new__(Gpt2ForensicsAdapter)
    adapter.torch, adapter.model, adapter.tokenizer = torch, Model(), Tokenizer()
    adapter.device, adapter.handles = "cpu", []
    adapter.tokens, adapter.patch_prompt = torch.tensor([[1, 1]]), "donor"
    execute = adapter.executor(target_token=" Paris")
    selection = {"layer": 0, "token_index": 1}

    baseline = execute(seed=7, intervention=None)["score"]
    sham = execute(seed=7, intervention={**selection, "kind": "sham"})["score"]
    patched = execute(seed=7, intervention={**selection, "kind": "patch", "donor_token_index": 0})["score"]
    wrong_donor = execute(seed=7, intervention={**selection, "kind": "patch", "donor_token_index": 1})["score"]
    ablated = execute(seed=7, intervention={**selection, "kind": "ablate"})["score"]
    assert [sham, wrong_donor] == pytest.approx([baseline, baseline], rel=0, abs=1e-7)
    assert patched > baseline
    assert ablated == pytest.approx(0.25)
    with pytest.raises(TokenAlignmentError):
        execute(seed=7, intervention={**selection, "kind": "patch", "donor_token_index": 5})
    assert execute(seed=7, intervention=None)["score"] == baseline
    assert adapter.capture(layers=[0], token_indices=[1]) == {"layer.0": [[0.0, 1.0, 0.0, 0.0]]}
    assert not adapter.handles and not adapter.model.layer._forward_hooks


@pytest.mark.parametrize("model,revision,width,enable", [
    ("openai-community/gpt2", TRAINED_REVISION, 768, "EVALS_TEST_TRAINED_GPT2"),
    ("Qwen/Qwen2.5-0.5B", "060db6499f32faf8b98477b0a26969ef7d8b9987", 896, "EVALS_TEST_TRAINED_QWEN"),
], ids=["gpt2", "qwen"])
def test_pinned_trained_reproduction_in_separate_worker(tmp_path, monkeypatch, internal_plan, model, revision, width, enable):
    if os.getenv(enable) != "1":
        pytest.skip(f"Enable with {enable}=1 and a cached trained checkpoint")
    hub = pytest.importorskip("huggingface_hub")
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    for filename in ("config.json", "model.safetensors", "tokenizer.json"):
        path = hub.try_to_load_from_cache(model, filename, revision=revision, cache_dir=os.environ.get("HF_HUB_CACHE"))
        if not isinstance(path, str) or not Path(path).is_file():
            pytest.fail(f"Pinned trained checkpoint file is missing from the local cache: {filename}")

    tenant = uuid4()
    database = tmp_path / "trained.db"
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("EVALS_DB_PATH", str(database))
    monkeypatch.setenv("EVALS_INVESTIGATION_ARTIFACT_STORE", "sqlite")
    target_id = "gpt2" if model == "openai-community/gpt2" else "qwen-small"
    adapter_type = Gpt2ForensicsAdapter if target_id == "gpt2" else TransformerForensicsAdapter
    if target_id == "gpt2":
        monkeypatch.setenv("EVALS_FORENSICS_MODEL_REVISION", revision)
        monkeypatch.setenv("EVALS_FORENSICS_TENANT_ID", str(tenant))
        monkeypatch.setenv("EVALS_FORENSICS_RIGHTS", ",".join(RIGHTS))
        monkeypatch.setenv("EVALS_FORENSICS_DEVICE", "cpu")
    else:
        config = Path(hub.try_to_load_from_cache(model, "config.json", revision=revision,
                                                 cache_dir=os.environ.get("HF_HUB_CACHE")))
        names = ("config.json", "generation_config.json", "merges.txt", "model.safetensors",
                 "tokenizer_config.json", "tokenizer.json", "vocab.json")
        manifest = tmp_path / "qwen-registry.json"
        manifest.write_text(json.dumps([{
            "target_id": target_id, "tenant_id": str(tenant), "model_id": model, "revision": revision,
            "tokenizer_revision": revision, "operations": ["behavioral", "capture", "intervention"], "rights": RIGHTS,
            "files": {name: file_digest(config.with_name(name)) for name in names},
        }]), encoding="utf-8")
        monkeypatch.setenv("EVALS_MODEL_REGISTRY_PATH", str(manifest))
    tokens = TokenService(signing_secret="trained-m3-test-only-secret")
    internal_plan.update(seeds=[7], repetitions=1, resource_limit={
        "max_runtime_seconds": 120, "max_activation_elements": 8192,
    })

    @contextmanager
    def engineer():
        token = tokens.issue_actor_token(tenant, uuid4(), Role.DEVELOPER)
        app = create_app(
            token_service=tokens, db_path=database, forensics_service=configured_forensics(),
            inline_investigation_worker=False,
        )
        with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
            yield client

    with subprocess.Popen([sys.executable, "-m", "backend.core.investigation_worker"]) as worker:
        try:
            with engineer() as client:
                investigation = new_investigation(client, target_id=target_id)
                saved = save_plan(client, investigation, internal_plan)
                accepted = submit_run(client, investigation, saved["version"], key="trained-original")
                assert accepted.status_code == 202, accepted.text
                original = terminal_run(client, accepted.json()["status_url"], timeout=130)
                assert original["status"] == "succeeded", original
                captured = [arm for arm in original["observations"] if arm.get("activation_summaries")]
                assert len(captured) == len(internal_plan["inputs"])
                assert all("raw_tensors" not in arm for arm in captured)

                raw = save_plan(client, investigation, {**internal_plan, "retain_raw_tensors": True})
                denied = submit_run(client, investigation, raw["version"], key="trained-deny-raw")
                assert denied.status_code == 403, denied.text

                example = internal_plan["inputs"][0]
                invalid = save_plan(client, investigation, {
                    **internal_plan, "inputs": [{
                        **example, "token_alignment": {**example["token_alignment"], "donor_token_index": 4095},
                    }],
                })
                accepted = submit_run(client, investigation, invalid["version"], key="trained-unusable-alignment")
                if target_id == "gpt2":
                    assert accepted.status_code == 202, accepted.text
                    unusable = terminal_run(client, accepted.json()["status_url"], timeout=130)
                    assert unusable["outcome"] == "inconclusive"
                    assert unusable["scored_pairs"] == 0
                    assert any("align" in (arm["missing_reason"] or "").lower() for arm in unusable["observations"])
                else:
                    assert accepted.status_code == 409 and "Donor token is outside" in accepted.text

                limited = save_plan(client, investigation, {
                    **internal_plan, "inputs": [example],
                    "resource_limit": {**internal_plan["resource_limit"], "max_activation_elements": 1},
                })
                accepted = submit_run(client, investigation, limited["version"], key="trained-max-elements")
                if target_id == "gpt2":
                    assert accepted.status_code == 202, accepted.text
                    over_budget = terminal_run(client, accepted.json()["status_url"], timeout=130)
                    assert over_budget["status"] == "failed"
                    assert over_budget["scored_pairs"] == 0
                else:
                    assert accepted.status_code == 409 and "activation elements" in accepted.text

            with engineer() as client:
                accepted = submit_run(
                    client, investigation, saved["version"], key="trained-independently-repeated",
                    source_run_id=original["run_id"],
                )
                assert accepted.status_code == 202, accepted.text
                repeated = terminal_run(client, accepted.json()["status_url"], timeout=130)
                assert repeated["status"] == "succeeded", repeated
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)

    assert original["target"]["model_id"] == model
    assert original["target"]["requested_revision"] == revision
    assert {row["observed_revision"] for row in repeated["observations"]} == {revision}
    expected, actual = arm_scores(original), arm_scores(repeated)
    assert len(expected) == 6 and expected.keys() == actual.keys()
    assert all(0 <= score <= 1 for score in expected.values())
    assert actual == pytest.approx(expected, rel=0, abs=TOLERANCE)
    for run in (original, repeated):
        execution = run["execution"]
        assert execution["model_id"] == model
        assert execution["model_revision"] == revision
        assert execution["inference_settings"] == {
            "score": internal_plan["metric"]["name"], "seeds": [7],
            "attention": "eager", "use_cache": False, "training": False,
        }
        assert all(arm["hook_cleanup"]["forward_hooks_restored"] for arm in run["observations"])
        assert set(execution["inputs"]) == {example["id"] for example in internal_plan["inputs"]}
        assert all(item["redaction_class"] != "raw_tensors" for item in run["artifacts"])
        for example in internal_plan["inputs"]:
            metadata = execution["inputs"][example["id"]]
            assert metadata["device"] == "cpu"
            assert metadata["dtype"] == "float32"
            assert metadata["adapter_version"] == adapter_type.adapter_version
            assert metadata["tokenizer_version"] == metadata["model_config_version"] == revision
            baseline, = [arm for arm in run["observations"]
                         if arm["input_id"] == example["id"] and arm["condition"] == "baseline"]
            assert baseline["layer"] == internal_plan["intervention"]["layer"]
            assert baseline["token_alignment"] == example["token_alignment"]
            assert baseline["capture"]["status"] == "collected"
            assert baseline["device"] == "cpu"
            tokens = baseline["output"]["selected_tokens"]
            assert set(tokens) == {"recipient", "donor"}
            assert all(isinstance(token["id"], int) and token["text"] for token in tokens.values())
            assert tokens["donor"]["text"] == " Paris"
            summaries = baseline["activation_summaries"]
            assert set(summaries) == {"layer.3"}
            summary = summaries["layer.3"]
            assert set(summary) == {"element_count", "mean", "min", "max"}
            assert summary["element_count"] == width
            assert summary["min"] <= summary["mean"] <= summary["max"]
        assert all(abs(pair["sham_effect"]) <= TOLERANCE for pair in run["pairs"])
    assert repeated["reproduction"]["within_tolerance"] is True
    assert repeated["reproduction"]["independent_actor"] is True
    assert repeated["reproduction"]["independent_reproduction"] is True
    assert repeated["reproduction"]["planned_measurements"] == 6
    assert repeated["reproduction"]["missing_measurements"] == []

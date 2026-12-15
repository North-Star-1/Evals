"""API tests for Phase 1/2 forensics routes: causal-sweep, drift, logit-lens, and bundle export."""
from __future__ import annotations

import io
import zipfile
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.storage import ControlPlaneStore


class _SweepStubAdapter:
    model_id = "stub-gpt2"
    adapter_version = "stub-2"
    generation_settings = {"strategy": "greedy"}

    def __init__(self, *, revision: str, prompt: str, patch_prompt: str | None = None):
        self.revision = revision
        self.prompt = prompt
        self.patch_prompt = patch_prompt

    def generate(self, *, seed: int):
        return {"text": "ok"}

    def executor(self, *, target_token: str, foil_token: str | None = None):
        def execute(*, seed: int, intervention: dict | None):
            return {"score": 0.8 if intervention else 0.3}
        return execute

    def run_causal_sweep(
        self,
        *,
        target_token: str,
        layers: list[int],
        token_indices: list[int],
        kind: str = "ablate",
        components: tuple[str, ...] = ("residual",),
        seed: int = 0,
        foil_token: str | None = None,
    ) -> dict:
        heatmap = {
            comp: [[0.5 for _ in token_indices] for _ in layers]
            for comp in components
        }
        return {
            "model_id": self.model_id,
            "family": "gpt2",
            "kind": kind,
            "baseline_score": 0.3,
            "sham_score": 0.31,
            "layers": list(layers),
            "token_indices": list(token_indices),
            "heatmap": heatmap,
            "ranked_effects": [
                {
                    "component": components[0],
                    "layer": layers[0],
                    "token_index": token_indices[0],
                    "score": 0.8,
                    "delta": 0.5,
                }
            ],
            "statistics": {"mean_delta": 0.5},
        }


def _make_client(tmp_path):
    tenant_id = uuid4()
    other_tenant = uuid4()
    revision = "a" * 40
    target = ForensicsTarget(
        tenant_id=tenant_id,
        model_id="stub-gpt2",
        revision=revision,
        rights=("observe", "instrument", "intervene"),
        available_signals=("text", "activations"),
        adapter_type=_SweepStubAdapter,
        adapter_factory=lambda *, prompt, patch_prompt=None: _SweepStubAdapter(
            revision=revision, prompt=prompt, patch_prompt=patch_prompt
        ),
    )
    forensics = ForensicsService({"stub": target})
    token_svc = TokenService(signing_secret="test-secret-key-32-bytes-minimum!!")
    app = create_app(db_path=tmp_path / "api.db", token_service=token_svc, forensics_service=forensics)
    client = TestClient(app)

    tok_a = token_svc.issue_actor_token(tenant_id=tenant_id, actor_id=uuid4(), role=Role.DEVELOPER)
    tok_b = token_svc.issue_actor_token(tenant_id=other_tenant, actor_id=uuid4(), role=Role.DEVELOPER)
    return client, tok_a, tok_b, tenant_id


def test_causal_sweep_route_and_tenant_isolation(tmp_path):
    client, tok_a, tok_b, _ = _make_client(tmp_path)
    headers_a = {"Authorization": f"Bearer {tok_a}", "Idempotency-Key": "sweep-1"}
    payload = {
        "target_id": "stub",
        "mode": "white_box",
        "prompt": "The capital of France is",
        "target_token": " Paris",
        "layers": [0, 1],
        "token_indices": [0, 1],
        "kind": "ablate",
        "components": ["residual", "attn"],
        "seed": 7,
    }
    resp = client.post("/forensics/causal-sweep", json=payload, headers=headers_a)
    assert resp.status_code == 200
    body = resp.json()
    assert body["model_id"] == "stub-gpt2"
    assert set(body["heatmap"].keys()) == {"residual", "attn"}
    assert len(body["heatmap"]["residual"]) == 2

    # Idempotent replay returns identical body
    resp_replay = client.post("/forensics/causal-sweep", json=payload, headers=headers_a)
    assert resp_replay.status_code == 200
    assert resp_replay.json() == body

    # Cross-tenant denied
    resp_b = client.post(
        "/forensics/causal-sweep",
        json=payload,
        headers={"Authorization": f"Bearer {tok_b}", "Idempotency-Key": "sweep-2"},
    )
    assert resp_b.status_code == 403


def test_drift_and_logit_lens_routes(tmp_path):
    client, tok_a, _, _ = _make_client(tmp_path)
    headers = {"Authorization": f"Bearer {tok_a}"}

    drift_resp = client.post(
        "/forensics/drift",
        json={
            "baseline_outputs": ["Paris", "Lyon"],
            "candidate_outputs": ["Paris", "Marseille"],
            "baseline_probs": [0.9, 0.7],
            "candidate_probs": [0.85, 0.4],
            "baseline_activations": [[1.0, 0.0], [0.0, 1.0]],
            "candidate_activations": [[0.9, 0.1], [0.1, 0.9]],
            "baseline_tokenizer_version": "tok-v1",
            "candidate_tokenizer_version": "tok-v2",
        },
        headers=headers,
    )
    assert drift_resp.status_code == 200
    drift = drift_resp.json()
    assert drift["output_flip_count"] == 1
    assert drift["cka_similarity"] is not None
    assert len(drift["alignment_warnings"]) == 1

    # Mismatched length returns 400
    bad_drift = client.post(
        "/forensics/drift",
        json={"baseline_outputs": ["a"], "candidate_outputs": ["a", "b"]},
        headers=headers,
    )
    assert bad_drift.status_code == 400

    lens_resp = client.post(
        "/forensics/logit-lens",
        json={
            "layer_logits": {"0": [0.1, 2.0, 0.5], "1": [0.1, 0.2, 3.5]},
            "top_k": 2,
            "target_token_id": 2,
            "vocab": {"0": "foo", "1": "bar", "2": "Paris"},
        },
        headers=headers,
    )
    assert lens_resp.status_code == 200
    lens = lens_resp.json()
    assert lens["stabilization_layer"] == 1
    assert lens["trajectory"][1]["top_token"] == "Paris"
    assert lens["trajectory"][1]["target_probability"] > 0.5


def test_investigation_bundle_export_json_and_zip(tmp_path):
    client, tok_a, tok_b, _ = _make_client(tmp_path)
    create_resp = client.post(
        "/investigations",
        json={
            "target_id": "stub",
            "question": "Why did layer 1 flip?",
        },
        headers={"Authorization": f"Bearer {tok_a}", "Idempotency-Key": "inv-1"},
    )
    assert create_resp.status_code == 201
    inv_id = create_resp.json()["id"]

    json_bundle = client.get(
        f"/investigations/{inv_id}/bundle",
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert json_bundle.status_code == 200
    bundle_meta = json_bundle.json()
    assert bundle_meta["investigation_id"] == inv_id
    assert "model_identity.json" in bundle_meta["bundle_files"]
    assert bundle_meta["manifest"]["status"] == "incomplete"
    assert bundle_meta["manifest"]["replay"]["eligible"] is False

    zip_bundle = client.get(
        f"/investigations/{inv_id}/bundle?format=zip",
        headers={"Authorization": f"Bearer {tok_a}"},
    )
    assert zip_bundle.status_code == 200
    assert zip_bundle.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as zf:
        names = set(zf.namelist())
        assert names == {"manifest.json", "model_identity.json", "investigation.json"}

    # Cross-tenant returns 404
    cross = client.get(
        f"/investigations/{inv_id}/bundle",
        headers={"Authorization": f"Bearer {tok_b}"},
    )
    assert cross.status_code == 404

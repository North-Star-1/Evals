"""Bootstrap persistent EVALS review environment (Phase 2 & 3/4 prep).

Creates persistent SQLite DB, artifact storage, model registry manifest,
separate author/reviewer identities, and a seeded reference investigation
without fabricating any human sign-off or pilot participant decisions.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from fastapi.testclient import TestClient

from backend.api.app import configured_forensics, create_app
from backend.core.auth import Role, TokenService
from backend.core.model_registry import file_digest
from backend.core.rate_limit import RateLimitConfig


REVIEW_TENANT = uuid5(NAMESPACE_URL, "evals-review-tenant-v0.4.1")
AUTHOR_ACTOR = uuid5(NAMESPACE_URL, "evals-review-author-v0.4.1")
REVIEWER_ACTOR = uuid5(NAMESPACE_URL, "evals-review-reviewer-v0.4.1")

CHECKPOINTS = (
    ("gpt2-reference", "openai-community/gpt2", "607a30d783dfa663caf39e06633721c8d4cfcd7e"),
    ("qwen-reference", "Qwen/Qwen2.5-0.5B", "060db6499f32faf8b98477b0a26969ef7d8b9987"),
)

CAPITAL_PAIRS = (
    (("Germany", "Berlin"), ("Spain", "Madrid")),
    (("Canada", "Ottawa"), ("Japan", "Tokyo")),
    (("Austria", "Vienna"), ("Belgium", "Brussels")),
    (("Portugal", "Lisbon"), ("Norway", "Oslo")),
    (("Greece", "Athens"), ("Egypt", "Cairo")),
    (("Sweden", "Stockholm"), ("Finland", "Helsinki")),
    (("Poland", "Warsaw"), ("Russia", "Moscow")),
    (("China", "Beijing"), ("Ireland", "Dublin")),
    (("Peru", "Lima"), ("Chile", "Santiago")),
    (("Cuba", "Havana"), ("Thailand", "Bangkok")),
)


def bootstrap_review_env(root: Path | None = None, hf_cache: Path | None = None) -> dict:
    env_dir = (root or Path("data/review-env")).resolve()
    env_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir = env_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    db_path = env_dir / "evals_review.db"
    registry_path = env_dir / "model_registry.json"
    cache = hf_cache or Path(os.environ.get("HF_HUB_CACHE") or (Path.home() / ".cache/huggingface/hub"))

    entries = []
    checkpoint_status = {}
    for target_id, model_id, revision in CHECKPOINTS:
        snapshot = cache / ("models--" + model_id.replace("/", "--")) / "snapshots" / revision
        if snapshot.is_dir():
            files = {item.name: file_digest(item) for item in snapshot.iterdir() if item.is_file()}
            entries.append({
                "target_id": target_id,
                "tenant_id": str(REVIEW_TENANT),
                "model_id": model_id,
                "revision": revision,
                "tokenizer_revision": revision,
                "rights": ["observe", "instrument", "intervene"],
                "operations": ["behavioral", "capture", "intervention"],
                "files": files,
            })
            checkpoint_status[target_id] = {"model_id": model_id, "revision": revision, "status": "registered"}
        else:
            checkpoint_status[target_id] = {
                "model_id": model_id,
                "revision": revision,
                "status": "pending_cache_staging",
                "expected_snapshot": str(snapshot),
            }

    registry_path.write_text(json.dumps(entries, indent=2), encoding="utf-8")

    os.environ["EVALS_MODEL_REGISTRY_PATH"] = str(registry_path)
    os.environ["EVALS_DB_PATH"] = str(db_path)
    os.environ["EVALS_INVESTIGATION_ARTIFACT_STORE"] = "sqlite"
    os.environ["EVALS_TOKEN_SIGNING_SECRET"] = os.environ.get(
        "EVALS_TOKEN_SIGNING_SECRET", "evals-review-env-local-signing-secret-v041"
    )

    tokens = TokenService(signing_secret=os.environ["EVALS_TOKEN_SIGNING_SECRET"])
    author_token = tokens.issue_actor_token(REVIEW_TENANT, AUTHOR_ACTOR, Role.DEVELOPER)
    reviewer_token = tokens.issue_actor_token(REVIEW_TENANT, REVIEWER_ACTOR, Role.REVIEWER)

    app = create_app(
        token_service=tokens,
        db_path=db_path,
        forensics_service=configured_forensics(),
        inline_investigation_worker=False,
        rate_limit_config=RateLimitConfig(ip_limit=2000, user_limit=2000),
    )

    seeded = {}
    with TestClient(app, headers={"Authorization": f"Bearer {author_token}"}) as client:
        # Register held-out validation dataset (country role, non-final token)
        items = []
        for (donor, correct), (recipient, foil) in CAPITAL_PAIRS:
            group = f"{donor.lower()}-{recipient.lower()}"
            items.append({
                "item_id": group,
                "group_id": group,
                "split": "validation",
                "token_role": "country",
                "prompt": f"The capital of {recipient} is",
                "patch_prompt": f"The capital of {donor} is",
                "target_token": " " + correct,
                "foil_token": " " + foil,
                "expected_output": correct,
                "recipient_token_index": 3,
                "donor_token_index": 3,
            })
        ds_resp = client.post(
            "/datasets",
            json={
                "dataset_id": "review-capitals",
                "version": 1,
                "name": "Untouched capital pairs (country token)",
                "items": items,
            },
            headers={"Idempotency-Key": "review-dataset-capitals-v1"},
        )
        if ds_resp.status_code in {200, 201}:
            seeded["dataset"] = ds_resp.json()

        for target_id, _, _ in CHECKPOINTS:
            if checkpoint_status[target_id]["status"] != "registered":
                continue
            inv_resp = client.post(
                "/investigations",
                json={
                    "target_id": target_id,
                    "question": f"Reference review investigation ({target_id}): Which site changes the capital margin?",
                },
                headers={"Idempotency-Key": f"review-inv-{target_id}"},
            )
            if inv_resp.status_code in {200, 201}:
                inv = inv_resp.json()
                plan = {
                    "operation": "diagnostic",
                    "protocol_version": "diagnostic-v2",
                    "mode": "sweep",
                    "input_set_version": "review-development-v1",
                    "expected_direction": "increase",
                    "inputs": [{
                        "id": "france-italy",
                        "group_id": "france-italy",
                        "prompt": "The capital of Italy is",
                        "donor_prompt": "The capital of France is",
                    }],
                    "selection": {
                        "kind": "patch",
                        "components": ["residual", "attn", "mlp"],
                        "layers": [0, 3, 7, 11],
                        "positions": [3, 4],
                        "donor_positions": {"3": 3, "4": 4},
                    },
                    "metric": {
                        "name": "candidate_margin",
                        "units": "nats",
                        "target_token": " Paris",
                        "foil_token": " Rome",
                    },
                    "seeds": [7],
                    "repetitions": 1,
                    "resource_limit": {"max_runtime_seconds": 260, "max_activation_elements": 100000},
                }
                plan_resp = client.post(
                    f"/investigations/{inv['id']}/plans",
                    json=plan,
                    headers={"Idempotency-Key": f"review-plan-{target_id}-v1"},
                )
                seeded[target_id] = {
                    "investigation_id": inv["id"],
                    "plan_version": plan_resp.json().get("version") if plan_resp.status_code in {200, 201} else None,
                }

    summary = {
        "db_path": str(db_path),
        "artifacts_dir": str(artifacts_dir),
        "registry_path": str(registry_path),
        "tenant_id": str(REVIEW_TENANT),
        "identities": {
            "author": {"actor_id": str(AUTHOR_ACTOR), "role": "developer"},
            "reviewer": {"actor_id": str(REVIEWER_ACTOR), "role": "reviewer"},
        },
        "checkpoints": checkpoint_status,
        "seeded_investigations": seeded,
        "human_gate_4_status": "pending_independent_human_review",
        "external_pilot_status": "pending_real_participant",
    }
    (env_dir / "review_status.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (env_dir / "review_tokens.json").write_text(
        json.dumps({"author_token": author_token, "reviewer_token": reviewer_token}, indent=2),
        encoding="utf-8",
    )
    return summary


if __name__ == "__main__":
    result = bootstrap_review_env()
    print(json.dumps(result, indent=2))

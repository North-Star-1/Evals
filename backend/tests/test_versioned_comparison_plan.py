"""Section 06 contracts at the plan, worker, and evidence boundaries."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from backend.core.storage import ControlPlaneStore, PlanInputUnavailableError
from backend.tests.test_investigations_api import (
    BASELINE_PROMPT, QUESTION, BehavioralAdapter, comparison, create_investigation,
    save_plan, submit_run, wait_for_run, workspace,
)


def test_plan_freezes_question_and_approved_generation_metadata(workspace, comparison, monkeypatch):
    monkeypatch.setattr(BehavioralAdapter, "adapter_version", "adapter-v1", raising=False)
    monkeypatch.setattr(
        BehavioralAdapter, "generation_settings",
        {"strategy": "greedy", "max_new_tokens": 32}, raising=False,
    )
    client, _ = workspace
    investigation = create_investigation(client)
    frozen = save_plan(client, investigation["id"], comparison)
    newer = save_plan(client, investigation["id"], {**comparison, "input_set_version": "second"})
    accepted = submit_run(client, investigation["id"], frozen["version"], key="part-06-freeze")
    assert accepted.status_code == 202, accepted.text
    saved = wait_for_run(client, accepted.json()["status_url"])
    assert newer["version"] > saved["plan_version"]
    assert saved["plan"] == frozen["plan"]
    assert saved["plan"]["question"] == QUESTION
    assert saved["plan"]["input_set_version"] == comparison["input_set_version"]
    assert saved["plan"]["generation_settings"] == {"strategy": "greedy", "max_new_tokens": 32}
    assert saved["plan"]["adapter_version"] == "adapter-v1"
    assert saved["plan"]["tokenizer_version"] is None
    assert saved["plan"]["model_config_version"] is None


def test_repeatability_uses_identical_prompt_and_keeps_paired_group_labels(workspace, comparison):
    client, _ = workspace
    investigation = create_investigation(client)
    example = comparison["inputs"][0]
    repeated = {**example, "id": "repeat", "group": "repeatability"}
    rejected = client.post(
        f"/investigations/{investigation['id']}/plans",
        json={**comparison, "inputs": [repeated]},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert rejected.status_code in {400, 422}, rejected.text
    plan = save_plan(client, investigation["id"], {
        **comparison, "repetitions": 2, "seeds": [7, 13],
        "inputs": [{**repeated, "changed_prompt": BASELINE_PROMPT}, {**example, "group": "held_out"}],
    })
    accepted = submit_run(client, investigation["id"], plan["version"], key="part-06-groups")
    assert accepted.status_code == 202, accepted.text
    run = wait_for_run(client, accepted.json()["status_url"])
    assert {(pair["group"], pair["repetition"], pair["seed"]) for pair in run["pairs"]} == {
        (group, repetition, seed)
        for group in ("repeatability", "held_out")
        for repetition, seed in ((1, 7), (2, 13))
    }
    assert run["plan"]["generation_settings"] is None


def test_sensitive_inputs_are_private_but_worker_uses_frozen_original(workspace, comparison, tmp_path, monkeypatch):
    client, _ = workspace
    original_generate = BehavioralAdapter.generate
    secret = "private-plan-fixture"
    sensitive_prompt = "password=" + secret

    def generate(adapter, *, seed):
        if adapter.prompt == sensitive_prompt:
            return {"text": "5"}
        return original_generate(adapter, seed=seed)

    monkeypatch.setattr(BehavioralAdapter, "generate", generate)
    investigation = create_investigation(client)
    plan = save_plan(client, investigation["id"], {
        **comparison,
        "inputs": [{**comparison["inputs"][0], "changed_prompt": sensitive_prompt}],
    })
    accepted = submit_run(client, investigation["id"], plan["version"], key="part-06-private")
    assert accepted.status_code == 202, accepted.text
    run = wait_for_run(client, accepted.json()["status_url"])
    assert run["plan"]["inputs"][0]["changed_prompt"] == "password=[REDACTED]"
    assert run["plan_redaction_reason"]
    assert run["mean_effect"] == -1
    db_path = tmp_path / "investigations.db"
    with closing(sqlite3.connect(db_path)) as db, db:
        for sql in ("SELECT data_json FROM investigation_plans", "SELECT body_json FROM idempotency_records"):
            assert all(secret not in row[0] for row in db.execute(sql))
        tenant = db.execute("SELECT tenant_id FROM investigation_plans").fetchone()[0]
        db.execute("UPDATE investigation_plan_private_inputs SET expires_at = '2000-01-01T00:00:00+00:00'")

    with closing(ControlPlaneStore(db_path)) as store:
        saved = store.get_investigation_run(tenant, investigation["id"], run["run_id"])
        with pytest.raises(PlanInputUnavailableError, match="expired"):
            store.execution_plan(tenant, investigation["id"], plan["version"], saved["plan"])
        store.purge_expired_plan_inputs(now=datetime.now(timezone.utc))
    assert client.get(accepted.json()["status_url"]).json()["plan"] == run["plan"]

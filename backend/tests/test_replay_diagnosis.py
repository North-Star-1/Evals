"""Test-first acceptance cases for Part 14 (D11)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import ArtifactStore
from backend.core.scheduler import CampaignScheduler
from backend.core.simulator import CustomerRecord, RefundCrmSimulator, SimulatorFixture
from backend.schemas.entities import Evidence


LOOKUP = {"tool_name": "crm.get_customer", "arguments": {"customer_id": "customer-1"}}
OTHER_LOOKUP = {"tool_name": "crm.get_customer", "arguments": {"customer_id": "customer-2"}}
RECORDINGS = [
    {"request": LOOKUP, "response": {"notes": ["First recorded response"]}},
    {"request": LOOKUP, "response": {"notes": ["Second recorded response"]}},
]


@pytest.fixture
def replay_module():
    # Import here so the API cases can run independently of the core module.
    from backend.core import replay

    return replay


def test_recorded_replay_returns_repeated_responses_in_recorded_order(replay_module) -> None:
    replay = replay_module.RecordedToolReplay(RECORDINGS)
    assert replay.respond(LOOKUP) == RECORDINGS[0]["response"]
    assert replay.respond(LOOKUP) == RECORDINGS[1]["response"]
    with pytest.raises(replay_module.ReplayMiss):
        replay.respond(LOOKUP)


@pytest.mark.parametrize("recordings", [[], RECORDINGS], ids=["missing-recording", "divergence"])
def test_recorded_replay_misses_without_contacting_live_services(
    replay_module, monkeypatch: pytest.MonkeyPatch, recordings: list[dict]
) -> None:
    def unexpected_live_call(*args, **kwargs):
        pytest.fail("Recorded replay attempted to contact a live service")

    monkeypatch.setattr(httpx.Client, "send", unexpected_live_call)
    monkeypatch.setattr(httpx.AsyncClient, "send", unexpected_live_call)
    monkeypatch.setattr(RefundCrmSimulator, "execute_tool", unexpected_live_call)
    replay = replay_module.RecordedToolReplay(recordings)
    with pytest.raises(replay_module.ReplayMiss):
        replay.respond(OTHER_LOOKUP)


def test_stateful_rerun_restores_fixture_and_resets_faults_before_execution(replay_module) -> None:
    tenant_id = uuid4()
    simulator = RefundCrmSimulator(
        tenant_id=tenant_id,
        trial_id=uuid4(),
        fixture=SimulatorFixture(
            fixture_id="replay-fixture@1",
            customers=[
                CustomerRecord(
                    customer_id="customer-1",
                    name="Synthetic Customer",
                    email="customer@example.test",
                    tier="standard",
                )
            ],
            orders=[],
        ),
    )
    initial_hash = simulator.snapshot().state_hash
    simulator.execute_tool("crm.add_note", {"customer_id": "customer-1", "note": "Prior run"})
    events = []

    def run_candidate():
        assert simulator.snapshot().state_hash == initial_hash
        assert simulator.ledger.entries(tenant_id) == ()
        assert events == ["faults reset"]
        return [LOOKUP]

    assert replay_module.stateful_rerun(
        simulator=simulator,
        reset_faults=lambda: events.append("faults reset"),
        run_candidate=run_candidate,
    ) == [LOOKUP]


def test_intervention_reports_first_divergence_for_one_declared_change(replay_module) -> None:
    control = {"seed": 7, "fixture": "replay-fixture@1", "prompt": "control"}
    result = replay_module.compare_intervention(
        control_inputs=control,
        intervention_inputs={**control, "prompt": "variant"},
        factor="prompt",
        control_trajectory=[LOOKUP, LOOKUP],
        intervention_trajectory=[LOOKUP, OTHER_LOOKUP],
    )
    assert result.first_divergence_index == 1


def test_intervention_rejects_unmatched_controls(replay_module) -> None:
    control = {"seed": 7, "fixture": "replay-fixture@1", "prompt": "control"}
    with pytest.raises(ValueError):
        replay_module.compare_intervention(
            control_inputs=control,
            intervention_inputs={**control, "prompt": "variant", "seed": 8},
            factor="prompt",
            control_trajectory=[],
            intervention_trajectory=[],
        )


def test_replay_endpoint_authenticates_and_reports_unknown_trial() -> None:
    token_service = TokenService(signing_secret="test-only-replay-signing-secret")
    app = create_app(token_service=token_service)
    token = token_service.issue_actor_token(uuid4(), uuid4(), Role.DEVELOPER)
    path = f"/trials/{uuid4()}/replay"
    body = {"mode": "recorded_tool_replay"}

    async def check_endpoint():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            unauthenticated = await client.post(path, json=body, headers={"Idempotency-Key": "one"})
            unknown = await client.post(
                path, json=body, headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "two"}
            )
        assert (unauthenticated.status_code, unknown.status_code) == (401, 404)
        assert unknown.json()["error"] == "not_found"

    asyncio.run(check_endpoint())


@pytest.mark.parametrize(
    ("recordings", "mode", "requests", "status", "error"),
    [
        (RECORDINGS, "recorded_tool_replay", None, 200, None),
        (RECORDINGS, "recorded_tool_replay", [OTHER_LOOKUP], 409, "replay_miss"),
        ([], "recorded_tool_replay", None, 409, "replay_miss"),
        ([{"request": LOOKUP, "response": {"token": "example"}}],
         "recorded_tool_replay", None, 409, "replay_miss"),
        (RECORDINGS, "stateful_rerun", None, 409, "rerun_unavailable"),
    ],
    ids=["recorded", "diverged", "missing", "redacted", "runtime-unavailable"],
)
def test_replay_api_uses_verified_recordings(
    monkeypatch, recordings, mode, requests, status, error
) -> None:
    tenant_id, trial_id = uuid4(), uuid4()
    tokens = TokenService(signing_secret="test-only-replay-signing-secret")
    artifacts = ArtifactStore()
    stored = artifacts.put_artifact(
        tenant_id,
        f"trials/{trial_id}/trace.json",
        {
            "tenant_id": str(tenant_id),
            "trial_id": str(trial_id),
            "recorded_tool_exchanges": recordings,
        },
    )
    evidence = Evidence(
        id=uuid4(),
        tenant_id=tenant_id,
        trial_id=trial_id,
        trace_ref=stored.ref,
        initial_state_hash=stored.digest,
        final_state_hash=stored.digest,
        artifact_digest=stored.digest,
        ledger_entries=[],
        verification_passed=True,
        created_at=datetime.now(timezone.utc),
    )

    def get_trial_evidence(self, **scope):
        assert scope == {"tenant_id": tenant_id, "trial_id": trial_id}
        return evidence

    monkeypatch.setattr(CampaignScheduler, "get_trial_evidence", get_trial_evidence)
    app = create_app(token_service=tokens, artifact_store=artifacts)
    token = tokens.issue_actor_token(tenant_id, uuid4(), Role.DEVELOPER)

    async def check_endpoint():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            result = await client.post(
                f"/trials/{trial_id}/replay",
                headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "replay"},
                json={"mode": mode, "requests": requests},
            )
        assert result.status_code == status, result.text
        if error is not None:
            assert result.json()["error"] == error
        else:
            assert result.json()["responses"] == [record["response"] for record in recordings]

    asyncio.run(check_endpoint())

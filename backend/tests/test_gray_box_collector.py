"""M5 gray-box collection contracts with a synthetic HTTP provider.

The HTTP transport is replaced so tests exercise collection without contacting
a provider or supplying any real credential.
"""

from contextlib import contextmanager
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.api.app import configured_forensics, create_app
from backend.core.auth import Role, TokenService
from backend.core.benchmarks import score_paired_run
from backend.tests.test_investigations_api import (
    BASELINE_PROMPT, CHANGED_PROMPT, comparison, save_plan, submit_run, wait_for_run,
)


TARGET = "gray-box"
SIGNAL = "response_metadata"
PROVIDER_MODEL = "synthetic-provider-model"
OBSERVED_REVISION = "synthetic-provider-model-r1"
REFERENCE_PROMPT = "What is 3 + 3?"
API_KEY = "m5-synthetic-api-key"
UNAPPROVED_METADATA = "m5-unapproved-debug-metadata"


@pytest.fixture
def provider(tmp_path, monkeypatch):
    tenant = uuid4()
    monkeypatch.setenv("EVALS_GRAY_BOX_BASE_URL", "https://provider.test/v1")
    monkeypatch.setenv("EVALS_GRAY_BOX_MODEL", PROVIDER_MODEL)
    monkeypatch.setenv("EVALS_GRAY_BOX_API_KEY", API_KEY)
    monkeypatch.setenv("EVALS_GRAY_BOX_TENANT_ID", str(tenant))
    tokens = TokenService(signing_secret="m5-provider-test-only-secret")
    admin = tokens.issue_actor_token(tenant, uuid4(), Role.ADMIN)
    foreign = tokens.issue_actor_token(uuid4(), uuid4(), Role.ADMIN)
    state = SimpleNamespace(calls=[], faults={})

    def provider_response(request):
        assert request.method == "POST"
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {API_KEY}"
        payload = json.loads(request.content)
        assert payload["model"] == PROVIDER_MODEL
        prompt = payload["messages"][-1]["content"]
        state.calls.append(prompt)
        fault = state.faults.get(prompt)
        if fault == "http-error":
            return httpx.Response(503, json={"error": {"message": UNAPPROVED_METADATA}})

        text = {REFERENCE_PROMPT: "6", BASELINE_PROMPT: "4", CHANGED_PROMPT: "5"}[prompt]
        choice = {"index": 0, "message": {"role": "assistant", "content": text}}
        if fault != "omitted":
            finish_reason = "length" if prompt == CHANGED_PROMPT else "stop"
            choice["finish_reason"] = {"unexpected": True} if fault == "malformed" else finish_reason
        return httpx.Response(200, json={
            "id": f"reference-{len(state.calls)}", "model": OBSERVED_REVISION,
            "choices": [choice], "debug": UNAPPROVED_METADATA,
        })

    transport = httpx.MockTransport(provider_response)
    sync_send, async_send = httpx.Client.send, httpx.AsyncClient.send

    def send(client, request, *args, **kwargs):
        if request.url.host == "testserver":
            return sync_send(client, request, *args, **kwargs)
        assert request.url.host == "provider.test", "Unexpected outbound request"
        return transport.handle_request(request)

    async def send_async(client, request, *args, **kwargs):
        if request.url.host == "testserver":
            return await async_send(client, request, *args, **kwargs)
        assert request.url.host == "provider.test", "Unexpected outbound request"
        return await transport.handle_async_request(request)

    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setattr(httpx.AsyncClient, "send", send_async)

    @contextmanager
    def open_api():
        app = create_app(
            token_service=tokens, db_path=tmp_path / "gray-collector.db",
            forensics_service=configured_forensics(),
        )
        with TestClient(app, headers={"Authorization": "Bearer " + admin}) as client:
            yield client, {"Authorization": "Bearer " + foreign}

    state.open_api = open_api
    return state


def body(response, status):
    assert response.status_code == status, response.text
    return response.json()


def capabilities(client, mode="gray_box"):
    return body(client.post("/forensics/capabilities", json={"target_id": TARGET, "mode": mode}), 200)


def check_signal(client, *, headers=None):
    return client.post(
        f"/forensics/targets/{TARGET}/signal-checks",
        json={"signal": SIGNAL, "prompt": REFERENCE_PROMPT, "seed": 7},
        headers={**(headers or {}), "Idempotency-Key": str(uuid4())},
    )


def start_comparison(client, comparison):
    record = body(client.post(
        "/investigations",
        json={"target_id": TARGET, "question": "Does the cue change the answer?"},
        headers={"Idempotency-Key": str(uuid4())},
    ), 201)
    plan = save_plan(client, record["id"], {
        **comparison, "access_mode": "gray_box", "requested_signals": [SIGNAL],
    })
    started = body(submit_run(client, record["id"], plan["version"], key=str(uuid4())), 202)
    return wait_for_run(client, started["status_url"])


def test_capability_requires_verified_reference_signal_and_tenant_scope(provider):
    with provider.open_api() as (client, foreign):
        before = capabilities(client)
        assert SIGNAL not in before["allowed_signals"]
        assert before["unavailable_signals"][SIGNAL]
        assert provider.calls == []

        denied = check_signal(client, headers=foreign)
        assert denied.status_code in {403, 404}, denied.text
        assert provider.calls == []
        check = body(check_signal(client), 201)
        assert provider.calls == [REFERENCE_PROMPT]
        assert check["signal"] == SIGNAL and check["status"] == "available"
        assert check["value"] == {"finish_reason": "stop"}
        assert check["provenance"]["source"] == "provider_response"
        assert check["provenance"]["provider_response_id"] == "reference-1"
        assert check["provenance"]["observed_revision"] == OBSERVED_REVISION
        assert SIGNAL in capabilities(client)["allowed_signals"]
        assert SIGNAL not in capabilities(client, "black_box")["allowed_signals"]
        assert capabilities(client)["can_intervene"] is False


@pytest.mark.parametrize(("fault", "reason"), [
    ("omitted", "missing"), ("malformed", "invalid"), ("http-error", "provider"),
])
def test_failed_reference_check_cannot_advertise_the_signal(provider, fault, reason):
    provider.faults[REFERENCE_PROMPT] = fault
    with provider.open_api() as (client, _):
        assert SIGNAL not in capabilities(client)["allowed_signals"]
        response = check_signal(client)
        checked = body(response, 201)
        assert provider.calls == [REFERENCE_PROMPT]
        assert checked["status"] == "unavailable"
        assert reason in checked["reason"].lower()
        assert SIGNAL not in capabilities(client)["allowed_signals"]
        assert UNAPPROVED_METADATA not in response.text


def test_gray_box_run_retains_signal_provenance_without_raw_payload_after_restart(provider, comparison):
    with provider.open_api() as (client, _):
        body(check_signal(client), 201)
        run = start_comparison(client, comparison)
    assert BASELINE_PROMPT in provider.calls and CHANGED_PROMPT in provider.calls
    previous_calls = list(provider.calls)

    with provider.open_api() as (client, foreign):
        assert SIGNAL in capabilities(client)["allowed_signals"]
        response = client.get(run["status_url"])
        saved = body(response, 200)
        assert saved["target"]["access_mode"] == "gray_box"
        assert UNAPPROVED_METADATA not in response.text and API_KEY not in response.text
        manifests = {item["id"]: item for item in saved["artifacts"]}
        trace = body(client.get(saved["trace_url"]), 200)
        span_ids = {span["span_id"] for span in trace["spans"] if span["operation"] == "inference"}
        for row in saved["observations"]:
            signal = row["signals"][SIGNAL]
            assert signal["status"] == "available"
            assert signal["value"] == {"finish_reason": "length" if row["condition"] == "changed" else "stop"}
            assert signal["provenance"]["observed_revision"] == OBSERVED_REVISION
            assert signal["provenance"]["provider_response_id"]
            assert row["span_id"] in span_ids
            artifact = client.get(manifests[row["artifact_id"]]["export_url"])
            retained = body(artifact, 200)
            assert retained["signals"][SIGNAL] == signal
            assert UNAPPROVED_METADATA not in artifact.text and API_KEY not in artifact.text
        assert client.get(run["status_url"], headers=foreign).status_code in {403, 404}
    assert provider.calls == previous_calls


def test_provider_can_omit_a_previously_verified_signal_on_one_arm(provider, comparison):
    provider.faults[CHANGED_PROMPT] = "omitted"
    with provider.open_api() as (client, _):
        body(check_signal(client), 201)
        run = start_comparison(client, comparison)
        arms = {row["condition"]: row for row in run["observations"]}
        assert arms["baseline"]["signals"][SIGNAL]["status"] == "available"
        changed = arms["changed"]
        assert changed["output"] == {"text": "5"}
        assert changed["signals"][SIGNAL]["status"] == "unavailable"
        assert changed["signals"][SIGNAL].get("value") is None
        assert changed["signals"][SIGNAL]["reason"]
        result = score_paired_run(
            {"required_signals": ["text", SIGNAL], "planned_pairs": 1,
             "acceptance_rule": {"minimum_changed_accuracy": 1.0}},
            run["observations"], run["pairs"],
        )
        assert result["status"] == "unavailable_signal"
        assert (result["eligible_pairs"], result["excluded_pairs"]) == (0, 1)
        assert result["baseline_accuracy"] is result["changed_accuracy"] is result["score_delta"] is None
        assert result["evidence_refs"] == []

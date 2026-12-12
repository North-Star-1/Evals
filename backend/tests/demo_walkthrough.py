"""Run the local browser demo using synthetic release fixtures and optional GPT-2."""

import argparse
import os
from pathlib import Path
from secrets import token_urlsafe
from threading import Thread
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
import uvicorn

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.evidence import ArtifactStore
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.rate_limit import RateLimitConfig
from backend.tests.test_decisions_api import (
    VALID_VECTORS, _auth_headers, _setup_completed_campaign,
)

REVISION = "607a30d783dfa663caf39e06633721c8d4cfcd7e"
TINY_REVISION = "71034c5d8bde858ff824298bdedc65515b97d2b9"


def checked(response):
    response.raise_for_status()
    return response.json()


def forensics(client, token, tenant, tiny):
    headers = _auth_headers(token)
    targets = checked(client.get("/forensics/targets", headers=headers))
    target, = targets
    scope = {"target_id": target["target_id"], "mode": "white_box"}
    capability = checked(client.post("/forensics/capabilities", headers=headers, json=scope))
    assert "activations" in capability["allowed_signals"] and capability["can_intervene"]
    prompt = "The capital of France is"
    position = 0 if tiny else 4
    score_token = "a" if tiny else " Paris"
    body = {
        **scope, "prompt": prompt,
        "plan": {"tenant_id": tenant, "model_id": target["model_id"], "model_revision": target["model_revision"],
                 "approved": False, "layers": [0], "token_indices": [position], "max_elements": 768,
                 "retain_raw_tensors": False, "retention_seconds": 3600},
    }
    for label, extra in [
        ("capture", {"kind": "capture"}),
        ("ablate", {"kind": "intervention", "target_token": score_token, "seeds": [7],
                    "intervention": {"kind": "ablate", "layer": 0, "token_index": position}}),
        ("patch", {"kind": "intervention", "target_token": score_token, "seeds": [7],
                   "patch_prompt": "Berlin is in Germany" if tiny else "The capital of Germany is",
                   "intervention": {"kind": "patch", "layer": 0, "token_index": position}}),
    ]:
        job = checked(client.post("/forensics/jobs", headers=_auth_headers(token, str(uuid4())),
                                  json={**body, **extra}))["job_id"]
        deadline = monotonic() + 180
        while monotonic() < deadline:
            result = checked(client.get(f"/forensics/jobs/{job}", headers=headers))
            if result["status"] in {"completed", "failed"}:
                break
            sleep(2)
        if result["status"] != "completed":
            raise RuntimeError(f"{label} {job}: {result['status']} {result['error']}")
        details = result["capture"] or result["intervention"]
        print(f"Forensics {label} {job}: {details}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    model = parser.add_mutually_exclusive_group()
    model.add_argument("--forensics", action="store_true")
    model.add_argument("--tiny-forensics", action="store_true", help="Use the random-weight GPT-2 test checkpoint")
    parser.add_argument("--keep-open", action="store_true", help="Keep the browser workspace available")
    parser.add_argument("--port", default=8765, type=int)
    args = parser.parse_args()
    tokens = TokenService(signing_secret=token_urlsafe(32))
    artifacts = ArtifactStore()
    tenant = VALID_VECTORS["actors"]["developer"]["tenant_id"]
    targets = {}
    if args.forensics or args.tiny_forensics:
        os.environ.update(
            HF_HOME=str(Path("data/demo-hf").resolve()),
            HF_HUB_OFFLINE="1",
        )
        os.environ.setdefault("OMP_NUM_THREADS", "2")
        os.environ.setdefault("MKL_NUM_THREADS", "2")
        from backend.core.forensics_adapter import Gpt2ForensicsAdapter

        class TinyGpt2Adapter(Gpt2ForensicsAdapter):
            model_id = "hf-internal-testing/tiny-random-gpt2"

        adapter = TinyGpt2Adapter if args.tiny_forensics else Gpt2ForensicsAdapter
        revision = TINY_REVISION if args.tiny_forensics else REVISION
        targets["gpt2"] = ForensicsTarget(
            tenant_id=UUID(tenant), model_id=adapter.model_id, revision=revision,
            rights=("observe", "instrument", "intervene"), available_signals=("text", "activations"),
            adapter_type=adapter,
            adapter_factory=lambda **kwargs: adapter(revision=revision, **kwargs),
        )
    app = create_app(token_service=tokens, artifact_store=artifacts, db_path=":memory:",
                     forensics_service=ForensicsService(targets),
                     rate_limit_config=RateLimitConfig(ip_limit=1000, user_limit=1000))
    app.state.test_artifacts = artifacts
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    deadline = monotonic() + 10
    while not server.started and thread.is_alive() and monotonic() < deadline:
        sleep(0.05)
    try:
        if not server.started:
            raise RuntimeError("Demo server did not start. Check whether the port is in use.")
        url = f"http://127.0.0.1:{args.port}"
        with httpx.Client(base_url=url, trust_env=False) as client:
            client.app = app  # Existing fixture helper needs the trusted in-process artifact store.
            checked(client.get("/health"))
            for path in ["/app/", "/app/src/app.js", "/app/vendor/yaml/index.js"]:
                client.get(path).raise_for_status()
            for expected, fail_first in [("PASS", False), ("BLOCK", True)]:
                token, campaign, _ = _setup_completed_campaign(
                    client, tokens, planned_trials=60, fail_first_trial=fail_first,
                )
                headers = _auth_headers(token, str(uuid4()))
                decision = checked(client.post(f"/campaigns/{campaign}/decision", headers=headers))
                assert decision["status"] == expected, decision
                checked(client.get(f"/campaigns/{campaign}/monitor", headers=headers))
                checked(client.get(f"/decisions/{decision['id']}/report", headers=headers))
                trials = checked(client.get(f"/campaigns/{campaign}/trials", headers=headers))
                trial_result = "fail" if fail_first else "pass"
                first = next(trial["id"] for trial in trials if trial["result"] == trial_result)
                checked(client.get(f"/trials/{first}/explorer", headers=headers))
                replay = checked(client.post(
                    f"/trials/{first}/replay", headers=_auth_headers(token, str(uuid4())),
                    json={"mode": "recorded_tool_replay"},
                ))
                assert replay["status"] == "replayed" and len(replay["responses"]) == 1
                print(f"{expected}: campaign {campaign}, trial {first}, decision {decision['id']}", flush=True)
            print(f"Browser: {url}/app/", flush=True)
            if targets:
                forensics(client, token, tenant, args.tiny_forensics)
            if args.keep_open:
                print(f"Local workspace token: {token}", flush=True)
                input("Press Enter to stop the demo server. ")
    finally:
        server.should_exit = True
        thread.join(timeout=10)


if __name__ == "__main__":
    main()

"""
CLI (`evals`) unit and integration tests for Part 4 (test-first).

Module: backend.tests.test_cli_evals
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.cli.main import main

VALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part4-valid-vectors.json"
INVALID_PATH = Path(__file__).resolve().parents[2] / "data" / "tests" / "part4-invalid-vectors.json"

VALID_VECTORS = json.loads(VALID_PATH.read_text(encoding="utf-8"))
INVALID_VECTORS = json.loads(INVALID_PATH.read_text(encoding="utf-8"))


def _make_mock_client(
    handler: Any,
    base_url: str = "http://evals-control-plane.test",
) -> httpx.Client:
    """Create an httpx.Client backed by an in-memory MockTransport."""
    transport = httpx.MockTransport(handler)
    return httpx.Client(base_url=base_url, transport=transport)


def test_cli_init_creates_project_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`evals init` creates an evals.yaml config scaffold in the target directory."""
    target_dir = tmp_path / "workspace"
    target_dir.mkdir()

    exit_code = main(["init", "--dir", str(target_dir)])
    captured = capsys.readouterr()

    assert exit_code == 0
    config_file = target_dir / "evals.yaml"
    assert config_file.exists()
    content = config_file.read_text(encoding="utf-8")
    assert "api_url" in content or "project_id" in content
    assert "evals.yaml" in captured.out or "Initialized" in captured.out


def test_cli_init_refuses_overwrite_without_force(tmp_path: Path) -> None:
    """`evals init` fails cleanly if evals.yaml already exists and --force is not set."""
    config_file = tmp_path / "evals.yaml"
    config_file.write_text("existing: true\n", encoding="utf-8")

    exit_code = main(["init", "--dir", str(tmp_path)])
    assert exit_code != 0
    assert config_file.read_text(encoding="utf-8") == "existing: true\n"


def test_cli_validate_accepts_valid_contract_and_manifest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`evals validate` returns 0 for valid RiskContract YAML and CandidateManifest JSON."""
    contract_file = tmp_path / "contract.yaml"
    contract_file.write_text(VALID_VECTORS["valid_contract_yaml"], encoding="utf-8")

    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(
        json.dumps(VALID_VECTORS["valid_candidate_manifest"]),
        encoding="utf-8",
    )

    exit_code = main(
        ["validate", "--contract", str(contract_file), "--candidate", str(manifest_file)]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "valid" in captured.out.lower()


@pytest.mark.parametrize(
    "bad_contract",
    [
        INVALID_VECTORS["invalid_contract_unsafe_expr"],
        INVALID_VECTORS["invalid_contract_malformed_yaml"],
    ],
)
def test_cli_validate_rejects_invalid_or_unsafe_contracts(
    tmp_path: Path,
    bad_contract: str,
) -> None:
    """`evals validate` rejects malformed YAML and unsafe AST invariant expressions."""
    contract_file = tmp_path / "bad_contract.yaml"
    contract_file.write_text(bad_contract, encoding="utf-8")

    exit_code = main(["validate", "--contract", str(contract_file)])
    assert exit_code != 0


def test_cli_validate_rejects_incomplete_manifest(tmp_path: Path) -> None:
    """`evals validate` rejects candidate manifests missing required identity digests."""
    manifest_file = tmp_path / "bad_manifest.json"
    manifest_file.write_text(
        json.dumps(INVALID_VECTORS["invalid_manifest_missing_digest"]),
        encoding="utf-8",
    )

    exit_code = main(["validate", "--candidate", str(manifest_file)])
    assert exit_code != 0


def test_cli_run_submits_campaign_with_auth_and_idempotency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`evals run --candidate <manifest> --contract <ref>` sends POST /campaigns with auth + idempotency."""
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(
        json.dumps(VALID_VECTORS["valid_candidate_manifest"]),
        encoding="utf-8",
    )

    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.method == "POST" and request.url.path == "/campaigns":
            return httpx.Response(202, json=VALID_VECTORS["campaign_accepted_response"])
        return httpx.Response(404, json={"error": "not_found", "message": "not found"})

    monkeypatch.setenv("EVALS_API_TOKEN", "test-bearer-token")
    client = _make_mock_client(handler)

    exit_code = main(
        [
            "run",
            "--candidate",
            str(manifest_file),
            "--contract",
            VALID_VECTORS["contract_id"],
            "--json",
        ],
        http_client=client,
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.headers.get("Authorization") == "Bearer test-bearer-token"
    assert req.headers.get("Idempotency-Key")
    output = json.loads(captured.out)
    assert output["id"] == VALID_VECTORS["campaign_id"]
    assert output["status"] == "queued"


def test_cli_run_fails_without_api_call_when_manifest_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`evals run` fails fast on invalid manifest before making any network request."""
    manifest_file = tmp_path / "bad_manifest.json"
    manifest_file.write_text(
        json.dumps(INVALID_VECTORS["invalid_manifest_missing_digest"]),
        encoding="utf-8",
    )

    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(202, json=VALID_VECTORS["campaign_accepted_response"])

    monkeypatch.setenv("EVALS_API_TOKEN", "test-bearer-token")
    client = _make_mock_client(handler)

    exit_code = main(
        ["run", "--candidate", str(manifest_file), "--contract", VALID_VECTORS["contract_id"]],
        http_client=client,
    )
    assert exit_code != 0
    assert called is False


def test_cli_replay_invokes_replay_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`evals replay <trial-id>` calls POST /trials/{id}/replay and reports outcome."""
    trial_id = VALID_VECTORS["trial_id"]
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.method == "POST" and request.url.path == f"/trials/{trial_id}/replay":
            return httpx.Response(200, json=VALID_VECTORS["replay_response"])
        return httpx.Response(404, json={"error": "not_found", "message": "not found"})

    monkeypatch.setenv("EVALS_API_TOKEN", "test-bearer-token")
    client = _make_mock_client(handler)

    exit_code = main(["replay", trial_id, "--json"], http_client=client)
    captured = capsys.readouterr()

    assert exit_code == 0
    assert len(captured_requests) == 1
    assert captured_requests[0].headers.get("Idempotency-Key")
    output = json.loads(captured.out)
    assert output["trial_id"] == trial_id
    assert output["diverged"] is False


@pytest.mark.parametrize("bad_uuid", INVALID_VECTORS["invalid_uuids"])
def test_cli_replay_and_gate_reject_invalid_uuids(
    bad_uuid: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`evals replay` and `evals gate` reject malformed UUIDs without hitting the API."""
    monkeypatch.setenv("EVALS_API_TOKEN", "test-bearer-token")
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    client = _make_mock_client(handler)

    assert main(["replay", bad_uuid], http_client=client) != 0
    assert main(["gate", bad_uuid], http_client=client) == 2
    assert called is False


@pytest.mark.parametrize(
    ("decision_status", "expected_exit"),
    [
        ("PASS", 0),
        ("BLOCK", 1),
        ("INSUFFICIENT EVIDENCE", 2),
    ],
)
def test_cli_gate_exit_codes_match_policy_spec(
    decision_status: str,
    expected_exit: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`evals gate <campaign-id>` exits 0=PASS, 1=BLOCK, 2=INSUFFICIENT EVIDENCE."""
    campaign_id = VALID_VECTORS["campaign_id"]
    decision_payload = VALID_VECTORS["decisions"][decision_status]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == f"/decisions/{campaign_id}":
            return httpx.Response(200, json=decision_payload)
        return httpx.Response(404, json={"error": "not_found", "message": "not found"})

    monkeypatch.setenv("EVALS_API_TOKEN", "test-bearer-token")
    client = _make_mock_client(handler)

    exit_code = main(["gate", campaign_id, "--json"], http_client=client)
    captured = capsys.readouterr()

    assert exit_code == expected_exit
    output = json.loads(captured.out)
    assert output["status"] == decision_status


@pytest.mark.parametrize("status_code", [401, 403, 404, 500])
def test_cli_gate_fails_closed_with_exit_2_on_api_errors(
    status_code: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`evals gate` returns exit code 2 on HTTP/infrastructure errors (fail-closed)."""
    campaign_id = VALID_VECTORS["campaign_id"]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            json={"error": "api_error", "message": "simulated failure"},
        )

    monkeypatch.setenv("EVALS_API_TOKEN", "test-bearer-token")
    client = _make_mock_client(handler)

    exit_code = main(["gate", campaign_id], http_client=client)
    assert exit_code == 2


def test_cli_gate_fails_closed_with_exit_2_on_network_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`evals gate` returns exit code 2 on transport/network exceptions."""
    campaign_id = VALID_VECTORS["campaign_id"]

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setenv("EVALS_API_TOKEN", "test-bearer-token")
    client = _make_mock_client(handler)

    exit_code = main(["gate", campaign_id], http_client=client)
    assert exit_code == 2


@pytest.mark.parametrize("unsafe_path", INVALID_VECTORS["unsafe_paths"])
def test_cli_rejects_unsafe_traversal_paths(unsafe_path: str) -> None:
    """`evals validate` and `evals init` reject path traversal and `~` home paths."""
    assert main(["validate", "--contract", unsafe_path]) != 0
    assert main(["validate", "--candidate", unsafe_path]) != 0
    assert main(["init", "--dir", unsafe_path]) != 0


def test_cli_init_allows_overwrite_with_force(tmp_path: Path) -> None:
    """`evals init --force` overwrites an existing evals.yaml."""
    config_file = tmp_path / "evals.yaml"
    config_file.write_text("existing: true\n", encoding="utf-8")

    exit_code = main(["init", "--dir", str(tmp_path), "--force"])
    assert exit_code == 0
    assert "api_url" in config_file.read_text(encoding="utf-8")


def test_cli_run_requires_api_token_before_network_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`evals run` fails fast without network request when EVALS_API_TOKEN is missing."""
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(
        json.dumps(VALID_VECTORS["valid_candidate_manifest"]),
        encoding="utf-8",
    )

    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(202, json=VALID_VECTORS["campaign_accepted_response"])

    monkeypatch.delenv("EVALS_API_TOKEN", raising=False)
    client = _make_mock_client(handler)

    exit_code = main(
        ["run", "--candidate", str(manifest_file), "--contract", VALID_VECTORS["contract_id"]],
        http_client=client,
    )
    assert exit_code == 2
    assert called is False


def test_cli_gate_fails_closed_on_unknown_status_or_bad_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`evals gate` exits 2 on unrecognized decision status or non-JSON body."""
    campaign_id = VALID_VECTORS["campaign_id"]
    monkeypatch.setenv("EVALS_API_TOKEN", "test-bearer-token")

    bad_status_client = _make_mock_client(
        lambda _req: httpx.Response(200, json={"status": "MAYBE"})
    )
    assert main(["gate", campaign_id], http_client=bad_status_client) == 2

    bad_json_client = _make_mock_client(
        lambda _req: httpx.Response(200, content=b"not-json")
    )
    assert main(["gate", campaign_id], http_client=bad_json_client) == 2

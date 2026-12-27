"""
EVALS CLI (`evals`) entrypoint and subcommands.

Subcommands:
- `evals init`: Scaffold `evals.yaml` workspace config.
- `evals validate`: Validate RiskContract YAML/JSON and/or CandidateManifest JSON locally.
- `evals run`: Submit a campaign (`POST /campaigns`) after local manifest validation.
- `evals replay`: Trigger trial replay (`POST /trials/{id}/replay`).
- `evals gate`: Fetch release decision (`GET /decisions/{id}`) and exit 0/1/2 fail-closed.

Module: backend.cli.main
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from typing import Any, Sequence

import httpx
import yaml

from backend.cli.client import (
    DEFAULT_API_URL,
    CliConfigError,
    build_auth_headers,
    build_http_client,
    resolve_api_token,
    resolve_api_url,
)
from backend.cli.validators import (
    CliValidationError,
    validate_candidate_file,
    validate_contract_file,
    validate_contract_ref,
    validate_safe_fs_path,
    validate_strict_uuid,
)

EXIT_PASS = 0
EXIT_BLOCK = 1
EXIT_INSUFFICIENT_OR_ERROR = 2

_GATE_STATUS_EXIT_MAP: dict[str, int] = {
    "PASS": EXIT_PASS,
    "BLOCK": EXIT_BLOCK,
    "INSUFFICIENT EVIDENCE": EXIT_INSUFFICIENT_OR_ERROR,
}


def _emit_error(message: str, *, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps({"error": "cli_error", "message": message}), file=sys.stderr)
    else:
        print(f"Error: {message}", file=sys.stderr)


def _cmd_init(args: argparse.Namespace) -> int:
    try:
        target_dir = validate_safe_fs_path(args.dir)
    except CliValidationError as exc:
        _emit_error(str(exc))
        return EXIT_BLOCK

    target_dir.mkdir(parents=True, exist_ok=True)
    config_path = target_dir / "evals.yaml"

    if config_path.exists() and not args.force:
        _emit_error(f"{config_path} already exists (use --force to overwrite)")
        return EXIT_BLOCK

    if args.project_id:
        try:
            project_id = str(validate_strict_uuid(args.project_id, label="project_id"))
        except CliValidationError as exc:
            _emit_error(str(exc))
            return EXIT_BLOCK
    else:
        project_id = "00000000-0000-4000-8000-000000000000"

    scaffold = {
        "api_url": args.api_url or DEFAULT_API_URL,
        "project_id": project_id,
        "adapter": "mcp",
        "contract_path": "contracts/refund-retry-safety.yaml",
        "candidate_path": "candidate-manifest.json",
    }
    config_path.write_text(yaml.safe_dump(scaffold, sort_keys=False), encoding="utf-8")
    print(f"Initialized EVALS config at {config_path}")
    return EXIT_PASS


def _cmd_validate(args: argparse.Namespace) -> int:
    if not args.contract and not args.candidate:
        _emit_error("Provide at least one of --contract or --candidate", as_json=args.json)
        return EXIT_BLOCK

    summary: dict[str, Any] = {"valid": True}

    try:
        if args.contract:
            contract = validate_contract_file(args.contract)
            summary["contract"] = {
                "contract_slug": contract.contract_slug,
                "version": contract.version,
                "invariants": len(contract.invariants),
            }
        if args.candidate:
            manifest = validate_candidate_file(args.candidate)
            summary["candidate"] = {
                "project_id": str(manifest.project_id),
                "commit_sha": manifest.commit_sha,
                "model_revision": manifest.model_revision,
            }
    except CliValidationError as exc:
        _emit_error(str(exc), as_json=args.json)
        return EXIT_BLOCK

    if args.json:
        print(json.dumps(summary))
    else:
        print("Valid specification(s).")
    return EXIT_PASS


def _resolve_client_and_token(
    args: argparse.Namespace,
    http_client: httpx.Client | None,
) -> tuple[Any, str]:
    token = resolve_api_token()
    if http_client is not None:
        return nullcontext(http_client), token
    api_url = resolve_api_url(getattr(args, "api_url", None))
    return build_http_client(api_url), token


def _cmd_run(args: argparse.Namespace, *, http_client: httpx.Client | None = None) -> int:
    try:
        manifest = validate_candidate_file(args.candidate)
        contract_ref = validate_contract_ref(args.contract)
        client_cm, token = _resolve_client_and_token(args, http_client)
    except (CliValidationError, CliConfigError) as exc:
        _emit_error(str(exc), as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    payload = {
        "project_id": str(manifest.project_id),
        "candidate_manifest": manifest.model_dump(mode="json"),
        "contract_ref": contract_ref,
    }
    headers = build_auth_headers(token=token, idempotent=True)

    try:
        with client_cm as client:
            response = client.post("/campaigns", json=payload, headers=headers)
    except httpx.HTTPError as exc:
        _emit_error(f"Request failed: {exc}", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    if response.status_code not in {200, 201, 202}:
        _emit_error(f"API returned HTTP {response.status_code}", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    try:
        data = response.json()
    except ValueError:
        _emit_error("Invalid JSON response from control plane", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    if args.json:
        print(json.dumps(data))
    else:
        print(f"Campaign {data.get('id')} status={data.get('status')} planned_trials={data.get('planned_trials')}")
    return EXIT_PASS


def _cmd_replay(args: argparse.Namespace, *, http_client: httpx.Client | None = None) -> int:
    try:
        trial_id = str(validate_strict_uuid(args.trial_id, label="trial_id"))
        client_cm, token = _resolve_client_and_token(args, http_client)
    except (CliValidationError, CliConfigError) as exc:
        _emit_error(str(exc), as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    headers = build_auth_headers(token=token, idempotent=True)
    body = {"mode": args.mode}

    try:
        with client_cm as client:
            response = client.post(f"/trials/{trial_id}/replay", json=body, headers=headers)
    except httpx.HTTPError as exc:
        _emit_error(f"Request failed: {exc}", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    if response.status_code not in {200, 201, 202}:
        _emit_error(f"API returned HTTP {response.status_code}", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    try:
        data = response.json()
    except ValueError:
        _emit_error("Invalid JSON response from control plane", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    if args.json:
        print(json.dumps(data))
    else:
        print(
            f"Replay trial={data.get('trial_id', trial_id)} "
            f"status={data.get('status')} diverged={data.get('diverged')}"
        )
    return EXIT_PASS


def _cmd_gate(args: argparse.Namespace, *, http_client: httpx.Client | None = None) -> int:
    try:
        campaign_id = str(validate_strict_uuid(args.campaign_id, label="campaign_id"))
        client_cm, token = _resolve_client_and_token(args, http_client)
    except (CliValidationError, CliConfigError) as exc:
        _emit_error(str(exc), as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    headers = build_auth_headers(token=token, idempotent=False)

    try:
        with client_cm as client:
            response = client.get(f"/decisions/{campaign_id}", headers=headers)
    except httpx.HTTPError as exc:
        _emit_error(f"Gate request failed (fail-closed): {exc}", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    if response.status_code != 200:
        _emit_error(f"Gate API returned HTTP {response.status_code} (fail-closed)", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    try:
        data = response.json()
    except ValueError:
        _emit_error("Invalid JSON decision payload (fail-closed)", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    if not isinstance(data, dict):
        _emit_error("Decision payload must be an object (fail-closed)", as_json=args.json)
        return EXIT_INSUFFICIENT_OR_ERROR

    status = data.get("status")
    exit_code = _GATE_STATUS_EXIT_MAP.get(status, EXIT_INSUFFICIENT_OR_ERROR)

    if args.json:
        print(json.dumps(data))
    else:
        reason = data.get("reason", "No reason provided")
        print(f"Gate decision: {status or 'UNKNOWN'} ({reason})")
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    from backend.cli.integration import add_integration_commands
    """Build the top-level ArgumentParser for `evals`."""
    parser = argparse.ArgumentParser(prog="evals", description="EVALS release assurance CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_p = subparsers.add_parser("init", help="Initialize evals.yaml configuration")
    init_p.add_argument("--dir", default=".", help="Target directory for evals.yaml")
    init_p.add_argument("--force", action="store_true", help="Overwrite existing evals.yaml")
    init_p.add_argument("--api-url", default=None, help="Control plane API URL")
    init_p.add_argument("--project-id", default=None, help="Project UUID")

    val_p = subparsers.add_parser("validate", help="Validate RiskContract and/or CandidateManifest")
    val_p.add_argument("--contract", default=None, help="Path to RiskContract YAML/JSON")
    val_p.add_argument("--candidate", default=None, help="Path to CandidateManifest JSON/YAML")
    val_p.add_argument("--json", action="store_true", help="Emit JSON output")

    run_p = subparsers.add_parser("run", help="Submit a release assurance campaign")
    run_p.add_argument("--candidate", required=True, help="Path to CandidateManifest JSON/YAML")
    run_p.add_argument("--contract", required=True, help="RiskContract ID or safe reference")
    run_p.add_argument("--api-url", default=None, help="Control plane API URL")
    run_p.add_argument("--json", action="store_true", help="Emit JSON output")

    replay_p = subparsers.add_parser("replay", help="Replay a recorded trial")
    replay_p.add_argument("trial_id", help="Trial UUID")
    replay_p.add_argument(
        "--mode",
        default="recorded_tool_replay",
        choices=["recorded_tool_replay", "stateful_rerun"],
        help="Replay mode",
    )
    replay_p.add_argument("--api-url", default=None, help="Control plane API URL")
    replay_p.add_argument("--json", action="store_true", help="Emit JSON output")

    gate_p = subparsers.add_parser("gate", help="Evaluate release gate decision for a campaign")
    gate_p.add_argument("campaign_id", help="Campaign UUID")
    gate_p.add_argument("--api-url", default=None, help="Control plane API URL")
    gate_p.add_argument("--json", action="store_true", help="Emit JSON output")

    add_integration_commands(subparsers)
    return parser


def main(argv: Sequence[str] | None = None, *, http_client: httpx.Client | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    from backend.cli.integration import COMMANDS, run_integration

    values = list(argv) if argv is not None else sys.argv[1:]
    parser = build_parser()
    try:
        args = parser.parse_args(values)
    except SystemExit as exc:
        if exc.code and values and values[0] in COMMANDS:
            return 3
        return int(exc.code) if isinstance(exc.code, int) else EXIT_INSUFFICIENT_OR_ERROR

    if args.command in COMMANDS:
        return run_integration(args, http_client)

    if args.command == "init":
        return _cmd_init(args)
    if args.command == "validate":
        return _cmd_validate(args)
    if args.command == "run":
        return _cmd_run(args, http_client=http_client)
    if args.command == "replay":
        return _cmd_replay(args, http_client=http_client)
    if args.command == "gate":
        return _cmd_gate(args, http_client=http_client)

    _emit_error(f"Unknown command: {args.command}")
    return EXIT_INSUFFICIENT_OR_ERROR


if __name__ == "__main__":
    raise SystemExit(main())

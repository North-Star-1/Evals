"""CLI entry points for the versioned integration APIs."""

import json
import os
from pathlib import Path
import sys
from uuid import UUID, uuid4

import httpx

from backend.cli.client import resolve_api_token, resolve_api_url
from backend.core.checkpoint_compatibility import ComparisonPreflightRequest
from backend.core.mechanistic_bundle import MAX_BUNDLE_BYTES
from backend.core.paired_plan import SubmitVerification
from backend.core.registration_dispatch import CreateModelVersion
from backend.sdk.client import EvalsClient, IntegrationError, VERDICT_EXIT, read_file, read_trust


COMMANDS = {"register-version", "compare", "verify", "evidence", "extension"}


def add_integration_commands(parsers):
    register = parsers.add_parser("register-version", help="Register an operator-approved checkpoint")
    register.add_argument("request", type=Path)
    compare = parsers.add_parser("compare", help="Preflight or run an exploratory checkpoint comparison")
    compare.add_argument("reference", type=UUID)
    compare.add_argument("candidate", type=UUID)
    compare.add_argument("--dataset", required=True, help="Registered DATASET@VERSION or a local JSON comparison plan")
    compare.add_argument("--split", choices=("train", "validation", "test", "calibration"), default="test")
    compare.add_argument("--preflight", action="store_true")
    verify = parsers.add_parser("verify", help="Queue verification and optionally await an authorized signed release")
    verify.add_argument("--contract", required=True, help="Contract UUID and immutable version, in UUID@VERSION form")
    verify.add_argument("--contract-digest", help="Override automatic lookup of the exact immutable contract version")
    verify.add_argument("--candidate", type=UUID, required=True)
    verify.add_argument("--trust-root", type=Path)
    for command in (register, compare, verify):
        command.add_argument("--api-url")
        command.add_argument("--key", help="Stable idempotency key")
        command.add_argument("--timeout", type=float, default=300)
        command.add_argument("--poll-interval", type=float, default=2)
        command.add_argument("--wait", action="store_true")
        command.add_argument("--json", action="store_true", help="Emit one JSON object")
    evidence = parsers.add_parser("evidence", help="Verify a signed evidence bundle offline")
    offline = evidence.add_subparsers(dest="evidence_command", required=True).add_parser("verify")
    offline.add_argument("bundle", type=Path)
    offline.add_argument("--tenant", type=UUID, required=True)
    offline.add_argument("--decision", type=UUID)
    offline.add_argument("--trust-root", type=Path, required=True)
    offline.add_argument("--approval-trust", type=Path, required=True)
    offline.add_argument("--json", action="store_true")
    extension = parsers.add_parser("extension", help="Validate an operator-installed diagnostic extension")
    check = extension.add_subparsers(dest="extension_command", required=True).add_parser("check")
    check.add_argument("--registry", type=Path, required=True)
    check.add_argument("--extension", required=True)
    check.add_argument("--fixture", type=Path, required=True)
    check.add_argument("--json", action="store_true")


def emit(result, *, as_json):
    if hasattr(result, "model_dump"):
        result = result.model_dump(mode="json")
    print(json.dumps(result, indent=None if as_json else 2, sort_keys=True))


def run_integration(args, http_client):
    receipt = None
    key = None
    try:
        if args.command == "evidence":
            result = EvalsClient.verify_bundle(
                read_file(args.bundle, MAX_BUNDLE_BYTES), read_trust(args.trust_root, args.tenant),
                read_trust(args.approval_trust, args.tenant), tenant=args.tenant, decision_id=args.decision,
            )
            emit(result, as_json=args.json)
            return 3 if result.evidence_expired else VERDICT_EXIT[result.decision]
        if args.command == "extension":
            from backend.sdk.extensions import check_installed_extension

            result = check_installed_extension(args.registry, args.extension, args.fixture)
            emit(result, as_json=args.json)
            return 0
        key = args.key if args.key is not None else str(uuid4())
        with EvalsClient(resolve_api_url(args.api_url), resolve_api_token(), transport_client=http_client) as client:
            if args.command == "register-version":
                payload = CreateModelVersion.model_validate_json(read_file(args.request, 256 * 1024))
                receipt = client.register_version(payload, key=key)
            elif args.command == "compare":
                if not Path(args.dataset).is_file() and "@" in args.dataset:
                    dataset, version = args.dataset.rsplit("@", 1)
                    payload = client.dataset_comparison(dataset, int(version), args.reference, args.candidate, split=args.split)
                else:
                    data = json.loads(read_file(args.dataset, 1024 * 1024))
                    if not isinstance(data, dict):
                        raise IntegrationError("invalid_comparison_plan")
                    for field, value in (("reference_version_id", args.reference), ("candidate_version_id", args.candidate)):
                        if field in data and data[field] != str(value):
                            raise IntegrationError("comparison_argument_mismatch")
                        data[field] = str(value)
                    payload = ComparisonPreflightRequest.model_validate(data)
                if args.preflight:
                    result = client.preflight(payload)
                    emit(result, as_json=args.json)
                    return 0 if result.required_outcome is None else 2
                receipt = client.compare(payload, key=key)
            else:
                trust_root = args.trust_root or os.environ.get("EVALS_DECISION_TRUST_ROOT")
                if args.wait and not trust_root:
                    raise IntegrationError("public_trust_required_for_wait")
                contract, version = args.contract.rsplit("@", 1)
                identifier, version = UUID(contract), int(version)
                digest = args.contract_digest or client.contract_version(identifier, version).contract_digest
                payload = SubmitVerification(contract_id=identifier, contract_version=version,
                                             contract_digest=digest, candidate_version_id=args.candidate)
                if args.wait:
                    candidate = client.model_version(args.candidate)
                    trust = read_trust(trust_root, candidate.tenant_id)
                receipt = client.verify(payload, key=key)
                if args.wait:
                    view = client.wait_release(receipt, timeout=args.timeout, interval=args.poll_interval)
                    signed = client.checked_verification(view, payload, candidate, receipt, trust)
                    emit({"receipt": receipt.model_dump(mode="json"), "decision": signed.report.decision,
                          "decision_id": str(signed.report.id), "report_digest": signed.signature.report_digest}, as_json=args.json)
                    return VERDICT_EXIT[signed.report.decision]
            result = client.wait(receipt, timeout=args.timeout, interval=args.poll_interval) if args.wait else receipt
            emit({"receipt": receipt.model_dump(mode="json"), "result": result.model_dump(mode="json")} if args.wait
                 else {"receipt": receipt.model_dump(mode="json"), "idempotency_key": key}, as_json=args.json)
            if args.wait and getattr(result, "status", None) not in {"completed", "succeeded"}:
                return 3
            if args.wait and getattr(result, "checkpoint_error", None):
                return 3
            return 0
    except (ValueError, OSError, httpx.HTTPError) as exc:
        code = getattr(exc, "code", "request_timeout" if isinstance(exc, httpx.TimeoutException) else "integration_error")
        response = {"error": code}
        if receipt is not None:
            response["receipt"] = receipt.model_dump(mode="json")
        if key is not None:
            response["idempotency_key"] = key
        print(json.dumps(response, sort_keys=True), file=sys.stderr)
        return 3

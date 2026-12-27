"""A19 integration through the real control plane and a simulated GitHub API."""

import json
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
import yaml

from backend.cli.main import main
from backend.core.auth import Role
from backend.core.checkpoint_compatibility import ComparisonPreflightRequest
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_decisions import MechanisticDecisionView, sign_release_decision
from backend.core.model_registry import file_digest
from backend.core.paired_plan import SubmitVerification, VerificationSubmissionReceipt
from backend.core.registration_dispatch import CreateModelVersion
from backend.core.verification_triggers import CiTrigger, CiTriggerReceipt
from backend.sdk.client import EvalsClient, IntegrationError
from backend.sdk.extensions import DiagnosticExtension, check_installed_extension
from backend.sdk.github_check import ActionBinding, GitHub, STATUS_CONTEXT, run_check
from backend.sdk.schemas import documents
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part05_compatibility import aliases, catalog, database, metric, postgres, prepare_pair, request
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source, signed_source
from backend.tests.test_v05_part12_paired import checkpoint
from backend.tests.test_v05_part13_decisions import active_contract, calibrated_policy, configured, execute_scored, publish


ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "https://evals.test"


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_a19_versioned_schemas_include_golden_wire_contracts_and_trusted_workflow():
    directory = ROOT / "schemas/v0.5"
    for name, expected in documents().items():
        assert json.loads((directory / name).read_bytes()) == expected
    samples = json.loads((directory / "golden-integration.json").read_bytes())
    for name, schema in {"ci_trigger": CiTrigger, "ci_receipt": CiTriggerReceipt, "verify": SubmitVerification,
                         "verification_receipt": VerificationSubmissionReceipt}.items():
        assert schema.model_validate(samples[name]).model_dump(mode="json") == samples[name]
    workflow = yaml.safe_load((ROOT / ".github/workflows/mechanistic-verification.yml").read_bytes())
    assert set(workflow.get("on", workflow.get(True))) == {"workflow_dispatch"}
    job = workflow["jobs"]["verify"]
    assert job["environment"] == "evals-verification"
    assert job["permissions"] == {"contents": "read", "pull-requests": "read", "statuses": "write"}
    assert all(len(step["uses"].split("@")[1]) == 40 for step in job["steps"] if "@" in step.get("uses", ""))
    assert job["steps"][0]["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}


def test_a19_public_sdk_registers_preflights_and_queues_a_scoped_comparison(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    with open_client() as api, EvalsClient(ORIGIN, api.headers["Authorization"].split(" ", 1)[1], transport_client=api) as sdk:
        model = sdk.model_version(UUID(reference["id"]))
        assert model.project_id == project.id
        registration = sdk.register_version(CreateModelVersion(project_id=project.id, target_id="base"), key="sdk-registration")
        assert registration.model_version.target_id == "base"
        plan = ComparisonPreflightRequest.model_validate({**request(project, reference, candidate, [metric("decoded_text", required=True)]),
                                                          "max_new_tokens": 4})
        frozen = sdk.preflight(plan)
        assert frozen.required_outcome is None
        receipt = sdk.compare(plan, key="sdk-comparison")
        assert receipt.preflight_digest == frozen.preflight_digest
        assert sdk.compare(plan, key="sdk-comparison") == receipt
        body(post(api, "/datasets", {"dataset_id": "sdk-test", "version": 1, "name": "SDK fixture", "items": [
            {"item_id": "capital", "prompt": "Le café de France", "expected_output": " Paris", "split": "test"},
            {"item_id": "excluded", "prompt": "Le café de Italy", "split": "train"},
        ]}), 201)
        selected = sdk.dataset_comparison("sdk-test", 1, model.id, UUID(candidate["id"]))
        assert [(sample.id, sample.expected_answer) for sample in selected.examples] == [("capital", " Paris")]


def cli_args(contract, candidate, trust, key):
    return ["verify", "--contract", f"{contract['contract_id']}@{contract['contract_version']}", "--contract-digest",
            contract["contract_digest"], "--candidate", candidate["id"], "--trust-root", str(trust), "--wait",
            "--timeout", "2", "--poll-interval", "0.01", "--key", key, "--api-url", ORIGIN, "--json"]


@pytest.mark.parametrize("variant,verdict,exit_code", [("exact", "PASS", 0), ("block", "BLOCK", 1),
                                                       ("low-baseline", "INSUFFICIENT EVIDENCE", 2)])
def test_a19_cli_exit_codes_timeout_receipt_wrong_candidate_and_revoked_key(configured, variant, verdict, exit_code,
                                                                          tmp_path, capsys, monkeypatch):
    case, study, candidate, trust, trust_path = configured
    monkeypatch.setattr("backend.sdk.client.datetime", case.clock)
    monkeypatch.setattr("backend.core.mechanistic_bundle.datetime", case.clock)
    calibrated_policy(case, study)
    contract = active_contract(case, f"sdk-{variant}")
    key = "sdk-verify"
    request_data = {**contract, "candidate_version_id": candidate["id"]}
    receipt = body(post(case.client, "/v1/verifications", request_data, key=key), 202)
    args = cli_args(contract, candidate, trust_path, key)
    monkeypatch.setenv("EVALS_API_TOKEN", case.client.headers["Authorization"].split(" ", 1)[1])
    if variant == "block":
        args[args.index("--timeout") + 1] = "0.05"
        assert main(args, http_client=case.client) == 3
        assert json.loads(capsys.readouterr().err) == {"error": "verification_timeout", "receipt": receipt, "idempotency_key": key}
        args[args.index("--timeout") + 1] = "2"
    manifest, selection = execute_scored(case, contract, candidate, variant, receipt["run_id"])
    signed = publish(case, {**manifest, "required": [selection]})
    if variant == "exact":
        monkeypatch.setenv("EVALS_DECISION_TRUST_ROOT", str(trust_path))
        for flag in ("--contract-digest", "--trust-root"):
            index = args.index(flag)
            del args[index:index + 2]
    assert main(args, http_client=case.client) == exit_code
    result = json.loads(capsys.readouterr().out)
    assert result["decision"] == verdict and result["report_digest"] == signed["signature"]["report_digest"]
    if variant == "block":
        release_view = MechanisticDecisionView.model_validate(body(case.client.get(receipt["status_url"] + "/release"), 200))
        report = release_view.signed.report.model_copy(deep=True)
        report.manifest.candidate_version_id = uuid4()
        report.manifest_digest = compute_request_hash(report.manifest.model_dump(mode="json"))
        wrong = release_view.model_copy(update={"signed": sign_release_decision(report)})
        with EvalsClient(ORIGIN, case.client.headers["Authorization"].split(" ", 1)[1], transport_client=case.client) as sdk:
            model = sdk.model_version(UUID(candidate["id"]))
        with pytest.raises(IntegrationError, match="release_candidate_scope_mismatch"):
            EvalsClient.checked_verification(wrong, SubmitVerification.model_validate(request_data), model,
                                             VerificationSubmissionReceipt.model_validate(receipt), trust)
        bundle = tmp_path / "release.json"
        bundle.write_bytes(case.client.get(f"/v1/release-decisions/{signed['report']['id']}/bundle").content)
        assert main(["evidence", "verify", str(bundle), "--tenant", str(case.tenant), "--trust-root", str(trust_path),
                     "--approval-trust", str(case.approval_trust_file), "--json"]) == 1
        assert json.loads(capsys.readouterr().out)["recomputed_components"] == 1
        revoked = write_json(tmp_path / "revoked.json", {str(case.tenant): {"public_keys": trust.public_keys,
                                                                         "revoked_key_ids": [signed["signature"]["key_id"]]}})
        args[args.index("--trust-root") + 1] = str(revoked)
        assert main(args, http_client=case.client) == 3
        assert json.loads(capsys.readouterr().err)["error"] == "untrusted_decision_signer"


@pytest.mark.parametrize("compiler_source,stale", [(True, False), ((True, "postgres"), True), (True, True)],
                         indirect=["compiler_source"])
def test_a19_action_binds_tested_head_and_ci_scope_without_merging(configured, stale, tmp_path, monkeypatch):
    case, study, candidate, trust, _ = configured
    monkeypatch.setattr("backend.sdk.client.datetime", case.clock)
    calibrated_policy(case, study)
    contract = active_contract(case, "sdk-action")
    actor = uuid4()
    binding = ActionBinding(tenant_id=case.tenant, project_id=case.finding.project_id, repository="example/repo",
                            head_sha="3" * 40, candidate_version_id=candidate["id"], candidate_artifact_digest=candidate["artifact_digest"],
                            required=[contract])
    trigger = binding.trigger("17")
    registry = write_json(tmp_path / "ci-bindings.json", [{**binding.model_dump(mode="json", exclude={"required"}),
                          "actor_id": str(actor), "required_digest": trigger.required_digest}])
    monkeypatch.setenv("EVALS_VERIFICATION_CI_BINDINGS_FILE", str(registry))
    token = case.tokens.issue_actor_token(case.tenant, actor, Role.CI)
    other = case.tokens.issue_actor_token(case.tenant, uuid4(), Role.CI)
    history = []
    statuses = []
    ci_receipts = []

    def github_request(request):
        assert request.url.host == "api.github.com"
        if request.method == "GET":
            assert request.url.path == "/repos/example/repo/pulls/23"
            history.append("head")
            head = "4" * 40 if stale and history.count("head") > 1 else trigger.head_sha
            return httpx.Response(200, json={"number": 23, "state": "open", "head": {"sha": head},
                                             "base": {"repo": {"full_name": "example/repo"}}})
        assert request.method == "POST" and request.url.path == f"/repos/example/repo/statuses/{trigger.head_sha}"
        statuses.append(json.loads(request.content))
        history.append(statuses[-1]["state"])
        return httpx.Response(201, json={})

    class WorkerFixtureClient(EvalsClient):
        def wait(self, receipt, **kwargs):
            ci_receipts.append(receipt)
            assert history == ["head", "pending"]
            assert case.client.get(receipt.status_url, headers={"Authorization": f"Bearer {other}"}).status_code == 404
            event = body(case.client.post(receipt.status_url + "/dispatch"), 200)
            assert case.client.get(f"/v1/verifications/{event['runs'][0]}",
                                   headers={"Authorization": f"Bearer {token}"}).status_code == 403
            assert case.client.get(receipt.status_url + "/release", headers={"Authorization": f"Bearer {token}"}).status_code == 404
            manifest, measured = execute_scored(case, contract, candidate, "exact", event["runs"][0])
            signed = publish(case, {**manifest, "required": [measured], "ci_trigger_id": event["id"]})
            assert signed["report"]["decision"] == "PASS"
            history.append("signed")
            return super().wait(receipt, **kwargs)

    with httpx.Client(transport=httpx.MockTransport(github_request)) as github_http:
        with WorkerFixtureClient(ORIGIN, token, transport_client=case.client) as sdk:
            result, code = run_check(GitHub(github_http, "gh-token", "example/repo"), sdk, binding, pull_request=23,
                                     workflow_run_id="17", trust=trust, timeout=20, interval=0.01)
    assert history == ["head", "pending", "signed", "head", "failure" if stale else "success"], result
    assert [row["context"] for row in statuses] == [STATUS_CONTEXT, STATUS_CONTEXT]
    if stale:
        assert code == 3 and result == {"error": "stale_pr_head", "head_sha": trigger.head_sha}
        assert "target_url" not in statuses[-1]
    else:
        assert code == 0 and result["decision"] == "PASS"
        assert result["report_digest"] in statuses[-1]["description"]
        assert statuses[-1]["target_url"].startswith(ORIGIN + "/app/?decision=")
        registry.write_text("[]", encoding="utf-8")
        assert case.client.get(ci_receipts[0].status_url + "/release", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_a19_extension_checks_replay_limits_timeout_and_operator_allowlist(tmp_path, capsys):
    example = ROOT / "examples/extensions"
    result = check_installed_extension(example / "registry.json", "mean-example", example / "fixture.json")
    assert result["status"] == "passed" and result["result"] == {"metric": "mean", "value": 3.0, "count": 3}
    assert {"invalid_input", "unavailable_profile", "budget_exhausted", "denied_operation", "tampered_reduction"} == set(result["refusals"])
    data, = json.loads((example / "registry.json").read_bytes())
    with pytest.raises(IntegrationError, match="extension_module_path_denied"):
        DiagnosticExtension.installed(write_json(tmp_path / "escaped.json", [{**data, "module": str(example / "mean.py")}]), "mean-example")
    local = tmp_path / "worker.py"
    local.write_text("def describe(request):\n    while True:\n        pass\n", encoding="utf-8")
    timed = write_json(tmp_path / "registry.json", [{**data, "module": local.name, "module_digest": file_digest(local),
                                                   "timeout_seconds": 0.1}])
    assert main(["extension", "check", "--registry", str(timed), "--extension", "mean-example", "--fixture",
                 str(example / "fixture.json"), "--json"]) == 3
    assert json.loads(capsys.readouterr().err) == {"error": "extension_timeout"}
    local.write_text("raise RuntimeError('unapproved code')", encoding="utf-8")
    with pytest.raises(IntegrationError, match="extension_module_digest_mismatch"):
        DiagnosticExtension.installed(timed, "mean-example")

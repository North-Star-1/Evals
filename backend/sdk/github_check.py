"""Publish a fail-closed mechanistic status from a protected GitHub workflow."""

import json
import os
import re
import sys
import time
from uuid import UUID

import httpx
from pydantic import Field

from backend.core.mechanistic_decisions import DecisionError
from backend.core.verification_triggers import CiTrigger, Repository, RequiredContract
from backend.schemas.entities import CommitSha, Sha256Digest, StrictModel
from backend.sdk.client import EvalsClient, IntegrationError, VERDICT_EXIT, _TRUST, api_origin


STATUS_CONTEXT = "evals/mechanistic-verification"
GITHUB_API = "https://api.github.com"


class ActionBinding(StrictModel):
    tenant_id: UUID
    project_id: UUID
    repository: Repository
    head_sha: CommitSha
    candidate_version_id: UUID
    candidate_artifact_digest: Sha256Digest
    required: tuple[RequiredContract, ...] = Field(min_length=1, max_length=20)

    def trigger(self, workflow_run_id):
        return CiTrigger(**self.model_dump(exclude={"tenant_id"}), workflow_run_id=workflow_run_id)


class GitHub:
    def __init__(self, client, token, repository):
        self.client, self.repository = client, repository
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"}

    def request(self, method, suffix, **values):
        try:
            response = self.client.request(method, f"{GITHUB_API}/repos/{self.repository}{suffix}",
                                           headers=self.headers, timeout=10, follow_redirects=False, **values)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise IntegrationError("github_request_failed") from exc

    def head(self, pull_request):
        data = self.request("GET", f"/pulls/{pull_request}")
        try:
            if (data["number"] != pull_request or data["state"] != "open"
                    or data["base"]["repo"]["full_name"].lower() != self.repository):
                raise IntegrationError("pull_request_scope_changed")
            head = data["head"]["sha"]
        except (TypeError, KeyError, AttributeError) as exc:
            raise IntegrationError("invalid_github_pull_request") from exc
        if not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
            raise IntegrationError("invalid_github_head")
        return head

    def publish(self, sha, state, description, *, link=None):
        payload = {"state": state, "description": description, "context": STATUS_CONTEXT}
        if link:
            payload["target_url"] = link
        self.request("POST", f"/statuses/{sha}", json=payload)


def run_check(github, sdk, binding, *, pull_request, workflow_run_id, trust, timeout=540, interval=3):
    trigger = binding.trigger(workflow_run_id)
    if pull_request <= 0 or not 0 < timeout <= 900:
        raise IntegrationError("invalid_action_inputs")
    head_sha = trigger.head_sha
    start = time.monotonic()
    try:
        if github.head(pull_request) != head_sha:
            raise IntegrationError("stale_pr_head")
        github.publish(head_sha, "pending", "Waiting for a signed EVALS release")
        receipt = sdk.submit_ci(trigger, key=trigger.identity_key)
        event = sdk.wait(receipt, timeout=timeout - (time.monotonic() - start), interval=interval)
        if event.status != "completed" or event.tenant_id != binding.tenant_id or event.ci != trigger:
            raise IntegrationError("ci_event_unavailable_or_unbound")
        remaining = timeout - (time.monotonic() - start)
        view = sdk.wait_release(receipt, timeout=remaining, interval=interval)
        signed = sdk.checked_ci(view, trigger, binding.tenant_id, event, trust)
        result = signed.report.decision
        if github.head(pull_request) != head_sha:
            raise IntegrationError("stale_pr_head")
        # A status is attached to the tested SHA even if GitHub moves the head after the recheck.
        github.publish(head_sha, "success" if result == "PASS" else "failure",
                       f"{result} {signed.signature.report_digest}", link=f"{sdk.origin}/app/?decision={signed.report.id}#drift")
        return {"decision": result, "decision_id": str(signed.report.id), "report_digest": signed.signature.report_digest,
                "manifest_digest": signed.report.manifest_digest, "head_sha": head_sha}, VERDICT_EXIT[result]
    except (IntegrationError, DecisionError, httpx.HTTPError) as exc:
        code = getattr(exc, "code", "ci_transport_error")
        github.publish(head_sha, "failure", f"EVALS verification failed ({code})")
        result = {"error": code, "head_sha": head_sha}
        if getattr(exc, "receipt", None) is not None:
            result["receipt"] = exc.receipt.model_dump(mode="json")
        return result, 3


def main():
    try:
        if os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch" or os.environ.get("GITHUB_REF_PROTECTED") != "true":
            raise IntegrationError("untrusted_workflow_context")
        raw = os.environ["EVALS_CI_BINDING"]
        public_keys = os.environ["EVALS_CI_TRUST"]
        if len(raw) > 32 * 1024 or len(public_keys) > 256 * 1024:
            raise IntegrationError("invalid_action_configuration")
        binding = ActionBinding.model_validate_json(raw)
        repository = os.environ["GITHUB_REPOSITORY"].lower()
        trust = _TRUST.validate_json(public_keys).get(binding.tenant_id)
        service = api_origin(os.environ["EVALS_API_URL"], https_only=True)
        if trust is None or repository != binding.repository.lower():
            raise IntegrationError("action_scope_or_trust_mismatch")
        with httpx.Client(trust_env=False) as gh_http, EvalsClient(service, os.environ["EVALS_API_TOKEN"]) as sdk:
            github = GitHub(gh_http, os.environ["GITHUB_TOKEN"], repository)
            repo = github.request("GET", "")
            if not isinstance(repo, dict) or os.environ.get("GITHUB_REF") != "refs/heads/" + str(repo.get("default_branch")):
                raise IntegrationError("workflow_must_run_on_default_branch")
            result, code = run_check(github, sdk, binding, pull_request=int(os.environ["EVALS_PULL_REQUEST"]),
                                     workflow_run_id=os.environ["GITHUB_RUN_ID"], trust=trust)
    except (ValueError, KeyError, httpx.HTTPError) as exc:
        result, code = {"error": getattr(exc, "code", "invalid_action_configuration")}, 3
    print(json.dumps(result, sort_keys=True), file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

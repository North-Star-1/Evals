"""Subscription creation against active, currently eligible contract versions."""

from contextlib import closing
from datetime import timedelta
import json

import pytest

from backend.core.evidence import _sha256_digest
from backend.core.findings import FindingReviewRequest, FindingsRegistry
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part01_source import NOW, fixture_id, signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import (
    approve_mechanistic_review, compiler_source, submit_mechanistic_review, write_state,
)


SUBSCRIPTIONS = "/v1/subscriptions"


def contract_in_state(case, state, *, evidence_expires_at=None):
    if state == "draft":
        case.install_package(reviewed=True)
        return body(post(case.client, case.url, case.request), 201)
    _, target, expected = submit_mechanistic_review(case, evidence_expires_at=evidence_expires_at)
    if state == "review":
        return body(case.client.get(target), 200)
    approved = approve_mechanistic_review(case, target, expected)
    if state == "approved":
        return approved
    active = body(post(case.client, f"{target}/activate", expected, headers=case.reviewer_auth), 200)
    if state == "retired":
        return body(post(case.client, f"{target}/retire", expected, headers=case.reviewer_auth), 200)
    assert state == "active"
    return active


def subscription_request(contract):
    return {
        "contract_id": contract["id"], "contract_version": contract["version"],
        "expected_digest": contract["contract_digest"], "family_id": fixture_id(21),
    }


def test_active_reviewed_source_provisions_one_durable_subscription(compiler_source):
    case = compiler_source
    active = contract_in_state(case, "active")
    request = {
        **subscription_request(active), "trigger_types": ["registration", "schedule"],
        "schedule_utc": "03:30", "max_runs_per_day": 12,
    }
    before = write_state(case.database)
    assert before["verification_subscriptions"] == []
    assert post(case.client, SUBSCRIPTIONS, request, headers=case.foreign).status_code == 404
    response = post(case.client, SUBSCRIPTIONS, request, key="provision")
    created = body(response, 201)
    assert created["status"] == "active"
    assert created["tenant_id"] == str(case.tenant)
    assert created["project_id"] == str(case.finding.project_id)
    assert created["contract_id"] == request["contract_id"]
    assert created["contract_version"] == request["contract_version"]
    assert created["contract_digest"] == request["expected_digest"]
    for field in ("family_id", "trigger_types", "schedule_utc", "max_runs_per_day"):
        assert created[field] == request[field]

    location = response.headers["Location"]
    assert location == f"{SUBSCRIPTIONS}/{created['id']}"
    assert body(case.client.get(location), 200) == created
    assert case.client.get(location, headers=case.foreign).status_code == 404
    assert body(post(case.client, SUBSCRIPTIONS, request, key="provision"), 201) == created
    conflict = post(case.client, SUBSCRIPTIONS, {**request, "max_runs_per_day": 13}, key="provision")
    assert body(conflict, 409)["error"] == "idempotency_conflict"
    duplicate = post(case.client, SUBSCRIPTIONS, request, key="duplicate-family")
    assert body(duplicate, 409)["error"] == "subscription_exists"
    after = write_state(case.database)
    assert len(after["verification_subscriptions"]) == 1
    assert json.loads(after["verification_subscriptions"][0][-1]) == created
    assert len(after["idempotency_records"]) == len(before["idempotency_records"]) + 1
    assert after["mechanistic_contract_events"] == before["mechanistic_contract_events"]


@pytest.mark.parametrize("state", ["draft", "review", "approved", "retired"])
def test_inactive_or_retired_version_creates_no_subscription(compiler_source, state):
    case = compiler_source
    contract = contract_in_state(case, state)
    assert contract["status"] == state
    before = write_state(case.database)
    denied = post(case.client, SUBSCRIPTIONS, subscription_request(contract), key="inactive")
    assert body(denied, 409)["error"] == "mechanistic_contract_inactive"
    assert before["verification_subscriptions"] == []
    assert write_state(case.database) == before


@pytest.mark.parametrize(("variant", "reason"), [
    ("missing", "missing_source_evidence"),
    ("expired-review", "review_expired"),
    ("expired-artifact", "source_evidence_expired"),
    ("superseded-review", "source_review_changed"),
    ("replacement", "source_manifest_changed"),
    ("revoked-source-key", "untrusted_signer"),
    ("revoked-approval-key", "untrusted_approval_signer"),
])
def test_active_version_with_stale_or_missing_evidence_creates_no_subscription(compiler_source, variant, reason):
    case = compiler_source
    artifact_expiry = NOW - timedelta(milliseconds=500) if variant == "expired-artifact" else None
    active = contract_in_state(case, "active", evidence_expires_at=artifact_expiry)
    assert active["status"] == "active"

    if variant == "missing":
        case.archive_path.unlink()
    elif variant == "expired-review":
        case.clock.current = NOW
    elif variant == "expired-artifact":
        case.clock.current = artifact_expiry
    elif variant == "superseded-review":
        with closing(FindingsRegistry(case.database)) as registry:
            registry.review(
                finding=case.finding, reviewer_id=case.reviewer,
                payload=FindingReviewRequest(disposition="disagree", rationale="Agreement withdrawn"),
                key="withdraw-agreement-before-provisioning",
            )
    elif variant == "replacement":
        case.install_package(reviewed=True, evidence_expires_at=NOW + timedelta(days=2))
    else:
        trust_path = case.source_trust_file if variant == "revoked-source-key" else case.approval_trust_file
        trust = json.loads(trust_path.read_text(encoding="utf-8"))
        tenant = trust[str(case.tenant)]
        tenant["revoked_key_ids"] = list(tenant["public_keys"])
        trust_path.write_text(json.dumps(trust), encoding="utf-8")

    before = write_state(case.database)
    request = subscription_request(active)
    denied = post(case.client, SUBSCRIPTIONS, request, key="provision-after-change")
    assert body(denied, 409)["error"] == reason
    assert before["verification_subscriptions"] == []
    assert write_state(case.database) == before

    if variant == "missing":
        case.install_package(reviewed=True)
        assert body(post(case.client, SUBSCRIPTIONS, request, key="provision-after-change"), 201)["status"] == "active"
        assert len(write_state(case.database)["verification_subscriptions"]) == 1


def test_subscription_checks_frozen_digest_and_schedule_before_creating(compiler_source):
    case = compiler_source
    active = contract_in_state(case, "active")
    request = subscription_request(active)
    before = write_state(case.database)
    mismatched = {**request, "expected_digest": _sha256_digest(b"different contract")}
    assert body(post(case.client, SUBSCRIPTIONS, mismatched), 409)["error"] == "mechanistic_digest_mismatch"
    invalid_schedule = post(case.client, SUBSCRIPTIONS, {**request, "trigger_types": ["schedule"]})
    assert body(invalid_schedule, 400)["error"] == "validation_error"
    assert write_state(case.database) == before

"""Governance hardening regression tests (admin non-bypass & contract immutability)."""

from __future__ import annotations

import json

from backend.core.auth import Role
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part01_source import signed_source
from backend.tests.test_v05_part01_v041 import v041_plan
from backend.tests.test_v05_part11_compiler import compiler_source, submit_mechanistic_review


def test_admin_cannot_bypass_mechanistic_separation_of_duties(compiler_source) -> None:
    """Even Role.ADMIN cannot approve a mechanistic contract they created."""
    case = compiler_source
    _draft, target, expected = submit_mechanistic_review(case)

    resp = case.client.post(
        f"{target}/approve",
        json=expected,
        headers={**case.author_admin, "Idempotency-Key": "app-adm-01"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"] == "mechanistic_self_approval"


def test_tampered_contract_digest_rejected_on_approval(compiler_source) -> None:
    """Supplying a mismatched expected_digest on approval fails closed with 409."""
    case = compiler_source
    _draft, target, _expected = submit_mechanistic_review(case)

    resp = case.client.post(
        f"{target}/approve",
        json={"expected_digest": "sha256:" + "0" * 64},
        headers={**case.reviewer_auth, "Idempotency-Key": "app-bad-dig-01"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"] == "mechanistic_digest_mismatch"

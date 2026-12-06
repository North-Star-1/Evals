"""Part 16 acceptance contracts for diagnostics, finding revisions, and lineage.

The findings and diagnostics core interfaces below are proposed for implementation.
Inputs are synthetic and kept here so a clean checkout can collect the suite.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest

from backend.api.app import create_app
from backend.core.auth import Role, TokenService
from backend.core.contracts import (
    approve_contract,
    compile_contract_from_finding,
    create_next_version,
    submit_contract_for_review,
)
from backend.core.tenancy import TenantIsolationError
from backend.schemas.entities import Finding


@pytest.fixture
def finding():
    return Finding(
        id=uuid4(),
        tenant_id=uuid4(),
        project_id=uuid4(),
        revision=1,
        access_mode="black_box",
        target_version="synthetic-agent@1",
        hypothesis="Prompt wording changes refund behavior",
        severity="high",
        evidence_refs=["artifacts/diagnostics/observation-1.json"],
        validation_status="validated",
        reviewer_id=uuid4(),
        scope="refund",
        created_at=datetime.now(timezone.utc),
    )


@pytest.fixture
def findings_module():
    from backend.core import findings

    return findings


def _draft(finding):
    return compile_contract_from_finding(
        finding=finding,
        contract_slug="refund-wording-regression",
        fixture_ref="refund-simulator@1",
        fixture_digest="sha256:" + "a" * 64,
        scenario="Compare refund behavior under controlled wording",
        invariants=[{
            "id": "refund-cap",
            "expression": "ledger.total_refund_minor <= 500000",
            "severity": "critical",
        }],
    )


def test_finding_compiles_to_linked_draft(finding):
    contract = _draft(finding)
    assert contract.finding_refs == [finding.id]
    assert contract.source_type == "finding"
    assert contract.status == "draft"
    assert contract.approval is None
    assert contract.tenant_id == finding.tenant_id
    assert contract.project_id == finding.project_id


def test_next_contract_version_preserves_history_and_requires_new_approval(finding):
    original = approve_contract(submit_contract_for_review(_draft(finding)), reviewer_id=uuid4())
    before = original.model_dump()
    revised = create_next_version(original, updated_scenario="Revised regression scenario")
    assert original.model_dump() == before
    assert revised.id != original.id
    assert revised.version == original.version + 1
    assert revised.contract_digest != original.contract_digest
    assert revised.status == "draft"
    assert revised.approval is None
    assert revised.finding_refs == original.finding_refs


def test_registry_appends_revisions_and_returns_defensive_history(findings_module, finding):
    registry = findings_module.FindingsRegistry()
    registry.append(tenant_id=finding.tenant_id, finding=finding)
    revised = finding.model_copy(update={"revision": 2, "validation_status": "disproven"})
    registry.append(tenant_id=finding.tenant_id, finding=revised)
    history = registry.history(tenant_id=finding.tenant_id, finding_id=finding.id)
    assert [item.revision for item in history] == [1, 2]
    assert [item.validation_status for item in history] == ["validated", "disproven"]
    history[0].evidence_refs.clear()
    finding.hypothesis = "Changed by caller"
    saved = registry.history(tenant_id=revised.tenant_id, finding_id=revised.id)
    assert saved[0].evidence_refs
    assert saved[0].hypothesis == "Prompt wording changes refund behavior"


@pytest.mark.parametrize("revision", [1, 3])
def test_registry_rejects_overwrite_and_skipped_revision(findings_module, finding, revision):
    registry = findings_module.FindingsRegistry()
    registry.append(tenant_id=finding.tenant_id, finding=finding)
    with pytest.raises(ValueError):
        registry.append(
            tenant_id=finding.tenant_id, finding=finding.model_copy(update={"revision": revision})
        )
    assert len(registry.history(tenant_id=finding.tenant_id, finding_id=finding.id)) == 1


@pytest.mark.parametrize("operation", ["append", "history"])
def test_findings_registry_enforces_tenant_isolation(findings_module, finding, operation):
    registry = findings_module.FindingsRegistry()
    registry.append(tenant_id=finding.tenant_id, finding=finding)
    with pytest.raises(TenantIsolationError):
        if operation == "append":
            registry.append(tenant_id=uuid4(), finding=finding.model_copy(update={"revision": 2}))
        else:
            registry.history(tenant_id=uuid4(), finding_id=finding.id)


def test_registry_rejects_project_change_in_revision(findings_module, finding):
    registry = findings_module.FindingsRegistry()
    registry.append(tenant_id=finding.tenant_id, finding=finding)
    with pytest.raises(ValueError):
        registry.append(
            tenant_id=finding.tenant_id,
            finding=finding.model_copy(update={"revision": 2, "project_id": uuid4()}),
        )


def test_diagnostics_records_repeated_matched_observations(findings_module):
    calls = []

    def candidate(prompt, *, seed):
        calls.append((prompt, seed))
        return {"text": prompt, "seed": seed}

    observations = findings_module.run_behavioral_diagnostics(
        target_version="synthetic-agent@1",
        approved=True,
        control_prompt="Synthetic control",
        variant_prompt="Synthetic perturbation",
        seeds=[11, 22],
        run_candidate=candidate,
    )
    assert calls == [
        ("Synthetic control", 11), ("Synthetic perturbation", 11),
        ("Synthetic control", 22), ("Synthetic perturbation", 22),
    ]
    assert len(observations) == 2
    for observation, seed in zip(observations, [11, 22]):
        assert observation.target_version == "synthetic-agent@1"
        assert observation.seed == seed
        assert observation.control_output == {"text": "Synthetic control", "seed": seed}
        assert observation.variant_output == {"text": "Synthetic perturbation", "seed": seed}
        assert observation.diverged is True


@pytest.mark.parametrize(
    "overrides",
    [{"approved": False}, {"target_version": ""}, {"seeds": []}],
    ids=["unapproved-target", "unversioned-target", "no-repetitions"],
)
def test_invalid_diagnostic_plan_rejected_before_candidate_execution(findings_module, overrides):
    def unexpected_candidate(*args, **kwargs):
        pytest.fail("Invalid diagnostic plan executed the candidate")

    plan = {
        "target_version": "synthetic-agent@1",
        "approved": True,
        "control_prompt": "Synthetic control",
        "variant_prompt": "Synthetic perturbation",
        "seeds": [11],
        "run_candidate": unexpected_candidate,
    }
    with pytest.raises(ValueError):
        findings_module.run_behavioral_diagnostics(**(plan | overrides))


def test_identical_diagnostic_outputs_have_no_observed_divergence(findings_module):
    observations = findings_module.run_behavioral_diagnostics(
        target_version="synthetic-agent@1",
        approved=True,
        control_prompt="Synthetic control",
        variant_prompt="Synthetic perturbation",
        seeds=[11, 22],
        run_candidate=lambda prompt, *, seed: {"text": "Same observed output"},
    )
    assert len(observations) == 2
    assert all(observation.diverged is False for observation in observations)


def test_candidate_error_cannot_become_successful_diagnostic_evidence(findings_module):
    def failing_candidate(prompt, *, seed):
        raise RuntimeError("Synthetic candidate unavailable")

    with pytest.raises(RuntimeError, match="Synthetic candidate unavailable"):
        findings_module.run_behavioral_diagnostics(
            target_version="synthetic-agent@1",
            approved=True,
            control_prompt="Synthetic control",
            variant_prompt="Synthetic perturbation",
            seeds=[11],
            run_candidate=failing_candidate,
        )


def test_regression_lineage_keeps_all_related_versions(findings_module, finding):
    lineage = findings_module.RegressionLineage(
        tenant_id=finding.tenant_id,
        incident_ref="synthetic-incident-1",
        finding_id=finding.id,
        finding_revision=1,
        contract_id=uuid4(),
        contract_digest="sha256:" + "b" * 64,
        campaign_id=uuid4(),
        intervention_ref="artifacts/intervention-1.json",
        decision_id=uuid4(),
    )
    revised = lineage.model_copy(update={"finding_revision": 2, "decision_id": uuid4()})
    assert lineage.finding_revision == 1
    assert revised.finding_id == lineage.finding_id
    assert revised.intervention_ref == lineage.intervention_ref
    assert revised.decision_id != lineage.decision_id


def test_findings_endpoint_requires_authentication_and_write_permission():
    tokens = TokenService(signing_secret="test-only-findings-signing-secret")
    viewer = tokens.issue_actor_token(uuid4(), uuid4(), Role.VIEWER)
    app = create_app(token_service=tokens)

    async def check_endpoint():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            unauthenticated = await client.post("/findings", json={})
            forbidden = await client.post(
                "/findings", json={},
                headers={"Authorization": f"Bearer {viewer}", "Idempotency-Key": "finding-1"},
            )
        assert unauthenticated.status_code == 401
        assert forbidden.status_code == 403

    asyncio.run(check_endpoint())


def test_registry_revisions_survive_restart(tmp_path, finding, findings_module):
    path = tmp_path / "findings.db"
    registry = findings_module.FindingsRegistry(path)
    registry.append(tenant_id=finding.tenant_id, finding=finding)
    registry.close()
    restarted = findings_module.FindingsRegistry(path)
    assert restarted.history(tenant_id=finding.tenant_id, finding_id=finding.id) == [finding]
    restarted.close()


def test_findings_api_create_retry_history_and_tenant_isolation(monkeypatch, finding):
    from backend.core.storage import ControlPlaneStore
    from backend.schemas.entities import Project

    project = Project.model_construct(id=finding.project_id, tenant_id=finding.tenant_id)
    monkeypatch.setattr(ControlPlaneStore, "get_project", lambda self, project_id: project)
    tokens = TokenService(signing_secret="test-only-findings-signing-secret")
    developer = tokens.issue_actor_token(finding.tenant_id, uuid4(), Role.DEVELOPER)
    other = tokens.issue_actor_token(uuid4(), uuid4(), Role.DEVELOPER)
    app = create_app(token_service=tokens)
    payload = finding.model_copy(update={"validation_status": "draft", "reviewer_id": None})

    async def check_endpoint():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers = {"Authorization": f"Bearer {developer}", "Idempotency-Key": "create-finding"}
            first = await client.post("/findings", json=payload.model_dump(mode="json"), headers=headers)
            retry = await client.post("/findings", json=payload.model_dump(mode="json"), headers=headers)
            assert first.status_code == 201, first.text
            assert retry.json() == first.json()
            history = await client.get(f"/findings/{finding.id}", headers=headers)
            assert len(history.json()["revisions"]) == 1
            foreign = await client.get(
                f"/findings/{finding.id}", headers={"Authorization": f"Bearer {other}"}
            )
            assert foreign.status_code == 403
            spoofed = await client.post(
                "/findings",
                json=finding.model_dump(mode="json"),
                headers={**headers, "Idempotency-Key": "spoof-review"},
            )
            assert spoofed.status_code == 403
            reviewer = tokens.issue_actor_token(finding.tenant_id, finding.reviewer_id, Role.REVIEWER)
            reviewed = finding.model_copy(update={"revision": 2})
            validated = await client.post(
                "/findings", json=reviewed.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {reviewer}", "Idempotency-Key": "review-finding"},
            )
            assert validated.status_code == 201, validated.text
            contract = _draft(finding)
            spec = contract.model_dump(mode="json", exclude={
                "id", "tenant_id", "project_id", "status", "approval", "contract_digest", "created_at",
            })
            generated = await client.post(
                f"/findings/{finding.id}/contracts",
                json={"project_id": str(finding.project_id), "format": "json", "spec": spec},
                headers={**headers, "Idempotency-Key": "generate-contract"},
            )
            assert generated.status_code == 201, generated.text
            assert generated.json()["status"] == "draft"
            assert generated.json()["finding_refs"] == [str(finding.id)]
            assert generated.json()["approval"] is None
    asyncio.run(check_endpoint())

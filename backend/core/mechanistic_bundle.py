"""Portable evidence for the signed reference decision and its numerical replay."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, TypeAdapter

from backend.core.evidence import _canonical_json_bytes
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_contracts import MechanisticDecisionRule, MechanisticPolicy, TenantSourceTrust, _read_evidence
from backend.core.mechanistic_decisions import (
    DecisionError, DecisionSignature, SignedMechanisticDecision, VerificationDecision,
    combine_decisions, evaluate_mechanistic_result, sign_decision_digest, verify_decision_digest, verify_release_signature,
)
from backend.core.mechanistic_lifecycle import MechanisticApproval, verify_mechanistic_approval
from backend.core.paired_inference_results import PairedInferenceResult, verify_measurement_provenance
from backend.core.paired_plan import PairedReductionRules, VerificationPlanView, child_manifests, validate_paired_arms
from backend.core.registration_dispatch import VerificationExecution
from backend.schemas.entities import StrictModel


MAX_BUNDLE_BYTES = 32 * 1024 * 1024


class ReproductionEvidence(StrictModel):
    approval: MechanisticApproval
    policy: MechanisticPolicy
    decision: MechanisticDecisionRule
    rules: PairedReductionRules
    view: VerificationPlanView
    execution: VerificationExecution
    result: PairedInferenceResult


class BundlePayload(StrictModel):
    schema_version: Literal["mechanistic-bundle.v1"] = "mechanistic-bundle.v1"
    release: SignedMechanisticDecision
    required: tuple[ReproductionEvidence | None, ...] = Field(max_length=20)
    diagnostics: tuple[ReproductionEvidence | None, ...] = Field(max_length=20)


class SignedBundle(StrictModel):
    payload: BundlePayload
    signature: DecisionSignature


class BundleVerification(StrictModel):
    decision_id: UUID
    decision: Literal["PASS", "BLOCK", "INSUFFICIENT EVIDENCE"]
    recomputed_components: int
    unavailable_components: int
    evidence_expired: bool


def _signature_message(key_id, digest):
    return b"evals-mechanistic-bundle.v1\n" + _canonical_json_bytes({"key_id": key_id, "bundle_digest": digest})


def _require_pairing(release, component, evidence):
    report, selection = release.report, component.selection
    plan, result = evidence.view.plan, evidence.result
    approval = evidence.approval
    contract = (selection.contract_id, selection.contract_version, selection.contract_digest)
    plan.require_digest(selection.plan_digest)
    if (selection.run_id is None or evidence.execution.finished_at is None
            or (plan.tenant_id, plan.project_id) != (report.manifest.tenant_id, report.manifest.project_id)
            or (plan.contract_id, plan.contract_version, plan.contract_digest) != contract
            or (approval.contract_id, approval.version, approval.contract_digest) != contract
            or approval.tenant_id != plan.tenant_id or approval.approved_at > report.decided_at
            or plan.candidate.model_version_id != report.manifest.candidate_version_id
            or plan.candidate.artifact_digest != report.manifest.artifact_digest
            or plan.candidate.runtime_fingerprint != report.manifest.runtime_fingerprint):
        raise DecisionError("bundle_measurement_identity_mismatch")
    receipts = {branch.role: branch.worker_receipt_id for branch in result.branches}
    children = evidence.view.children
    identifiers = tuple(child.manifest.id for child in children)
    if len(identifiers) != 3 * len(plan.groups) or len(set(identifiers)) != len(identifiers):
        raise DecisionError("bundle_receipt_mismatch")
    expected = child_manifests(plan, selection.run_id, ids=identifiers)
    if any(child.manifest != shard or child.status != "succeeded" or child.worker_receipt_id != receipts.get(shard.role)
           for child, shard in zip(children, expected, strict=True)):
        raise DecisionError("bundle_receipt_mismatch")
    verify_measurement_provenance(
        result, execution_id=evidence.execution.id, capability_proof_id=plan.candidate.capability_proof_id,
        artifact_digest=plan.candidate.artifact_digest, runtime_fingerprint=plan.candidate.runtime_fingerprint,
    )
    if evaluate_mechanistic_result(selection, evidence, validate_paired_arms(evidence.view, result, evidence.rules)) != component:
        raise DecisionError("bundle_component_mismatch")


def _capture(store, release, component: VerificationDecision, clock, memory_review):
    if component.evidence_digest is None:
        return None
    tenant, selection = release.report.manifest.tenant_id, component.selection
    raw = store.verification_run(tenant, selection.run_id)
    view = store.verification_plan(tenant, selection.run_id)
    records = store._mechanistic_records(str(tenant), selection.contract_id, selection.contract_version)
    if raw is None or view is None or records is None:
        raise DecisionError("bundle_evidence_unavailable")
    draft, events = records
    _, source = store._check_verification_source(draft, events, selection.contract_digest, clock, memory_review)
    evidence = ReproductionEvidence(
        approval=events[-2].approval, policy=draft.policy.model_copy(update={"study": None}), decision=draft.decision,
        rules=PairedReductionRules.from_protocol(source.plan), view=view,
        execution=raw.get("execution"), result=raw.get("paired_result"),
    )
    _require_pairing(release, component, evidence)
    return evidence


def export_bundle(store, tenant, decision_id, *, clock, memory_review):
    view = store.mechanistic_release(tenant, decision_id, clock=clock, memory_review=memory_review)
    if view is None:
        raise DecisionError("not_found", status=404)
    if not view.current:
        raise DecisionError("bundle_evidence_stale")
    release = view.signed
    payload = BundlePayload(
        release=release,
        required=tuple(_capture(store, release, item, clock, memory_review) for item in release.report.required),
        diagnostics=tuple(_capture(store, release, item, clock, memory_review) for item in release.report.diagnostics),
    )
    digest = compute_request_hash(payload.model_dump(mode="json"))
    signed = SignedBundle(payload=payload, signature=sign_decision_digest(tenant, digest, _signature_message))
    raw = _canonical_json_bytes(signed.model_dump(mode="json"))
    if len(raw) > MAX_BUNDLE_BYTES:
        raise DecisionError("bundle_too_large", status=413)
    return raw


def verify_bundle(
    raw: bytes, trust, approval_trust, *, expected_tenant: UUID, expected_decision: UUID | None = None, now=None,
) -> BundleVerification:
    """Verify with separately installed public keys and replay retained arms without an API or database."""
    if len(raw) > MAX_BUNDLE_BYTES:
        raise DecisionError("bundle_too_large")
    signed = SignedBundle.model_validate_json(raw)
    payload, signature = signed.payload, signed.signature
    if compute_request_hash(payload.model_dump(mode="json")) != signature.report_digest:
        raise DecisionError("bundle_digest_mismatch")
    verify_decision_digest(signature, trust, _signature_message)
    release, report = payload.release, payload.release.report
    if report.manifest.tenant_id != expected_tenant:
        raise DecisionError("bundle_tenant_mismatch")
    if expected_decision is not None and report.id != expected_decision:
        raise DecisionError("bundle_decision_mismatch")
    verify_release_signature(release, trust)
    recomputed = unavailable = 0
    for selections, components, retained in (
        (report.manifest.required, report.required, payload.required),
        (report.manifest.diagnostics, report.diagnostics, payload.diagnostics),
    ):
        if not len(selections) == len(components) == len(retained):
            raise DecisionError("bundle_component_mismatch")
        for selection, component, evidence in zip(selections, components, retained, strict=True):
            if component.selection != selection or (evidence is None) != (component.evidence_digest is None):
                raise DecisionError("bundle_component_mismatch")
            if evidence is None:
                if component.decision != "INSUFFICIENT EVIDENCE":
                    raise DecisionError("bundle_evidence_unavailable")
                unavailable += 1
                continue
            verify_mechanistic_approval(evidence.approval, approval_trust)
            _require_pairing(release, component, evidence)
            recomputed += 1
    decision = combine_decisions(report.common_identity_valid, [item.decision for item in report.required])
    if report.expires_at is not None and report.decided_at >= report.expires_at:
        decision = "INSUFFICIENT EVIDENCE"
    if decision != report.decision:
        raise DecisionError("bundle_verdict_mismatch")
    return BundleVerification(
        decision_id=report.id, decision=decision, recomputed_components=recomputed, unavailable_components=unavailable,
        evidence_expired=report.expires_at is not None and (now or datetime.now(timezone.utc)) >= report.expires_at,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify and replay a signed mechanistic decision bundle offline")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--decision-id", type=UUID)
    parser.add_argument("--decision-trust", required=True, type=Path)
    parser.add_argument("--approval-trust", required=True, type=Path)
    options = parser.parse_args(argv)
    trust_registry = TypeAdapter(dict[UUID, TenantSourceTrust])
    try:
        trust = trust_registry.validate_json(_read_evidence(options.decision_trust, 256 * 1024)).get(options.tenant)
        approvals = trust_registry.validate_json(_read_evidence(options.approval_trust, 256 * 1024)).get(options.tenant)
        result = verify_bundle(
            _read_evidence(options.bundle, MAX_BUNDLE_BYTES) or b"", trust, approvals,
            expected_tenant=options.tenant, expected_decision=options.decision_id,
        )
    except ValueError as error:
        parser.exit(1, f"Bundle verification failed ({getattr(error, 'code', type(error).__name__)})\n")
    print(result.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

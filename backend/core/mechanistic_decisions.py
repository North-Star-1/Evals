"""Scientific decisions and signed local release manifests for paired verifications."""

from os import getenv
from pathlib import Path
from statistics import fmean
from typing import Annotated, Literal
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import AwareDatetime, Field, FiniteFloat, NonNegativeInt, PositiveInt, TypeAdapter, ValidationError, model_serializer

from backend.core.decision_calibration import INCONCLUSIVE, Verdict, interval_verdict, paired_intervals
from backend.core.evidence import _canonical_json_bytes
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_contracts import TenantSourceTrust, _read_evidence, load_tenant_trust
from backend.core.mechanistic_lifecycle import ApprovalSigningKey, MechanisticLifecycleError
from backend.core.paired_inference_results import (
    PairedGroupEffect, PairedInferenceError, PairedInferenceResult, verify_measurement_provenance,
)
from backend.core.paired_plan import validate_paired_result
from backend.core.registration_dispatch import (
    RegistrationError, VerificationRun, checkpoint_registration_digest, operator_checkpoint_registry, resolve_operator_checkpoint,
)
from backend.core.source_eligibility import SourceEligibilityError
from backend.core.verification_triggers import CiTrigger, TriggerError, VerificationTriggerEvent, authorize_ci_trigger
from backend.schemas.entities import Sha256Digest, StrictModel


class DecisionError(ValueError):
    def __init__(self, code: str, *, status: int = 409):
        super().__init__(code)
        self.code, self.status = code, status


class VerificationSelection(StrictModel):
    contract_id: UUID
    contract_version: PositiveInt
    contract_digest: Sha256Digest
    run_id: UUID | None = None
    plan_digest: Sha256Digest | None = None


class ReleaseSelection(StrictModel):
    project_id: UUID
    candidate_version_id: UUID | None = None
    artifact_digest: Sha256Digest | None = None
    runtime_fingerprint: Sha256Digest | None = None
    required: tuple[VerificationSelection, ...] = Field(default=(), max_length=20)
    diagnostics: tuple[VerificationSelection, ...] = Field(default=(), max_length=20)
    ad3_diagnostic_runs: tuple[UUID, ...] = Field(default=(), max_length=20)
    ci_trigger_id: UUID | None = None

    @model_serializer(mode="wrap")
    def preserve_local_identity(self, serialize):
        data = serialize(self)
        if self.ci_trigger_id is None:
            data.pop("ci_trigger_id", None)
        return data


class ReleaseManifest(ReleaseSelection):
    schema_version: Literal["mechanistic-release-manifest.v1"] = "mechanistic-release-manifest.v1"
    tenant_id: UUID


class VerificationDecision(StrictModel):
    selection: VerificationSelection
    decision: Verdict = INCONCLUSIVE
    reasons: list[str] = Field(default_factory=list)
    method: Literal["fixed_group_percentile", "exact_fixture_agreement"] | None = None
    planned_groups: NonNegativeInt = 0
    eligible_groups: NonNegativeInt = 0
    groups: list[PairedGroupEffect] = Field(default_factory=list)
    allowance: FiniteFloat | None = None
    baseline_floor: FiniteFloat | None = None
    mean_loss: FiniteFloat | None = None
    loss_interval: tuple[FiniteFloat, FiniteFloat] | None = None
    candidate_effect_interval: tuple[FiniteFloat, FiniteFloat] | None = None
    evidence_digest: Sha256Digest | None = None
    calibration_digest: Sha256Digest | None = None


class ComparisonDiagnostic(StrictModel):
    run_id: UUID
    report_digest: Sha256Digest | None = None
    reason: str | None = None


class MechanisticReleaseReport(StrictModel):
    schema_version: Literal["mechanistic-release.v1"] = "mechanistic-release.v1"
    id: UUID
    manifest: ReleaseManifest
    manifest_digest: Sha256Digest
    decided_at: AwareDatetime
    decided_by: UUID
    expires_at: AwareDatetime | None
    decision: Verdict
    common_identity_valid: bool
    reasons: list[str]
    required: list[VerificationDecision]
    diagnostics: list[VerificationDecision]
    ad3_diagnostics: list[ComparisonDiagnostic]
    ci: CiTrigger | None = None

    @model_serializer(mode="wrap")
    def preserve_local_report(self, serialize):
        data = serialize(self)
        if self.ci is None:
            data.pop("ci", None)
        return data


class DecisionSignature(StrictModel):
    key_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    report_digest: Sha256Digest
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


class SignedMechanisticDecision(StrictModel):
    report: MechanisticReleaseReport
    signature: DecisionSignature


class MechanisticDecisionView(StrictModel):
    signed: SignedMechanisticDecision
    current: bool
    reliance_allowed: bool
    current_reasons: list[str]


_KEYS = TypeAdapter(dict[UUID, ApprovalSigningKey])


def combine_decisions(common_identity_valid: bool, required: list[Verdict]) -> Verdict:
    if not common_identity_valid or not required:
        return INCONCLUSIVE
    if "BLOCK" in required:
        return "BLOCK"
    return "PASS" if all(value == "PASS" for value in required) else INCONCLUSIVE


def evaluate_mechanistic_result(selection, draft, result: PairedInferenceResult) -> VerificationDecision:
    """Apply the signed policy to a result already rejoined against its retained arms."""
    rule, policy, assessment = draft.decision, draft.policy, result.assessment
    decision = VerificationDecision(
        selection=selection, evidence_digest=compute_request_hash(result.model_dump(mode="json")),
        allowance=policy.D, baseline_floor=policy.F_ref, calibration_digest=policy.calibration_digest,
        groups=result.groups, planned_groups=assessment.planned_groups if assessment else 0,
        eligible_groups=assessment.eligible_groups if assessment else 0,
    )
    if not assessment or not rule or not rule.calibration or rule.calibration.digest != policy.calibration_digest:
        decision.reasons.append("calibration_unavailable")
        return decision
    if not result.shams_within_tolerance:
        decision.reasons.append("sham_outside_tolerance")
    if not result.reference_repeat_within_tolerance:
        decision.reasons.append("reference_repeat_outside_tolerance")
    if (not assessment.complete_group_coverage or assessment.planned_groups != rule.minimum_eligible_groups
            or len(result.groups) != assessment.planned_groups or len(result.groups) < 10):
        decision.reasons.append("incomplete_group_coverage")
    if decision.reasons:
        return decision
    decision.mean_loss = fmean(group.loss for group in result.groups)
    if min(fmean(group.reference for group in result.groups),
           fmean(group.reference_repeat for group in result.groups)) <= policy.F_ref:
        decision.reasons.append("baseline_effect_below_floor")
        return decision
    reference, repeat, candidate = result.branches
    if (rule.calibration.exact_fixture_qualified and candidate.artifact_digest == reference.artifact_digest
            and reference.cells == repeat.cells == candidate.cells):
        decision.decision, decision.method = "PASS", "exact_fixture_agreement"
        return decision
    if not rule.calibration.ordinary_qualified:
        decision.reasons.append("power_or_calibration_unqualified")
        return decision
    if len({group.loss for group in result.groups}) < 2 or len({group.candidate for group in result.groups}) < 2:
        decision.reasons.append("degenerate_group_distribution")
        return decision
    loss, candidate_effect = paired_intervals([(group.loss, group.candidate) for group in result.groups])
    if loss[0] == loss[1] or candidate_effect[0] == candidate_effect[1]:
        decision.reasons.append("degenerate_group_distribution")
        return decision
    decision.method = "fixed_group_percentile"
    decision.loss_interval, decision.candidate_effect_interval = loss, candidate_effect
    decision.decision = interval_verdict(loss, candidate_effect, policy.D)
    if decision.decision == "BLOCK":
        decision.reasons.append("loss_exceeds_allowance")
    elif decision.decision == INCONCLUSIVE:
        if loss[1] > policy.D:
            decision.reasons.append("loss_interval_overlaps_allowance")
        if candidate_effect[0] <= 0:
            decision.reasons.append("candidate_direction_unresolved")
    return decision


def _check_reference(run, reference):
    entry = next((item for item in operator_checkpoint_registry()
                  if item.tenant_id == run.tenant_id and item.target_id == reference.target_id), None)
    if (entry is None or entry.artifact_digest != reference.artifact_digest
            or checkpoint_registration_digest(entry) != reference.registration_digest):
        raise DecisionError("reference_checkpoint_changed")
    _, _, profile = resolve_operator_checkpoint(entry, allow_derived=reference.model_version_id is not None)
    if profile["fingerprint"] != reference.runtime_fingerprint:
        raise DecisionError("reference_profile_changed")


def _validate_worker_result(store, run, view, protocol, *, for_release=False):
    if run.status != "succeeded" or run.paired_result is None or run.execution is None or not run.execution.finished_at:
        raise DecisionError(run.reason or "verification_result_unavailable")
    if for_release:
        if run.rerun_of is not None or not store.first_candidate_look(run):
            raise DecisionError("verification_look_unapproved")
        store.verify_ci_run_context(run)
    result = run.paired_result
    verify_measurement_provenance(
        result, execution_id=run.execution.id, capability_proof_id=run.capability_proof_id,
        artifact_digest=run.candidate_artifact_digest, runtime_fingerprint=run.runtime_fingerprint,
    )
    result = validate_paired_result(view, result, protocol)
    receipts = {branch.role: branch.worker_receipt_id for branch in result.branches}
    if any(child.status != "succeeded" or child.worker_receipt_id != receipts[child.manifest.role] for child in view.children):
        raise DecisionError("verification_receipt_mismatch")
    saved = store.verification_receipt_ids(run.tenant_id, run.id)
    if saved != set(receipts.values()):
        raise DecisionError("verification_receipt_mismatch")
    attempts = store._verification_attempts(run)
    if not attempts or attempts[-1].state != "succeeded":
        raise DecisionError("verification_attempt_unavailable")
    if attempts[-1].mode == "cells":
        accepted = store._accepted_verification_cells(run, view)
        roles = {child.manifest.id: child.manifest.role for child in view.children}
        for branch in result.branches:
            if branch.cells != [row.cell for row in accepted if roles[row.child_id] == branch.role]:
                raise DecisionError("verification_journal_mismatch")
    return result


def _component(store, manifest, selection, candidate, clock, memory_review, *, required=True):
    decision = VerificationDecision(selection=selection)
    try:
        records = store._mechanistic_records(str(manifest.tenant_id), selection.contract_id, selection.contract_version)
    except ValidationError:
        decision.reasons.append("common_contract_identity_invalid")
        return decision, False, None
    if records is None:
        decision.reasons.append("contract_not_found")
        return decision, False, None
    draft, events = records
    if draft.source.binding.project_id != manifest.project_id or draft.contract_digest != selection.contract_digest:
        decision.reasons.append("common_contract_identity_mismatch")
        return decision, False, None
    if selection.run_id is None and selection.plan_digest is None:
        decision.reasons.append("verification_result_unavailable")
        return decision, True, None
    raw = store.verification_run(manifest.tenant_id, selection.run_id) if selection.run_id is not None else None
    if raw is None or selection.plan_digest is None:
        decision.reasons.append("common_run_identity_missing")
        return decision, False, None
    try:
        run = VerificationRun.model_validate({**raw, "paired_result": None})
        view = store._verification_plan(run)
    except (PairedInferenceError, ValueError):
        decision.reasons.append("common_run_identity_invalid")
        return decision, False, None
    plan = view.plan
    if ((run.tenant_id, run.project_id, run.model_version_id, run.contract_id, run.contract_version,
         run.contract_digest, run.plan_digest) !=
            (manifest.tenant_id, manifest.project_id, manifest.candidate_version_id, selection.contract_id,
             selection.contract_version, selection.contract_digest, selection.plan_digest)
            or (plan.tenant_id, plan.project_id, plan.contract_id, plan.contract_version, plan.contract_digest) !=
            (run.tenant_id, run.project_id, run.contract_id, run.contract_version, run.contract_digest)
            or (plan.candidate.model_version_id, plan.candidate.artifact_digest, plan.candidate.runtime_fingerprint) !=
            (run.model_version_id, run.candidate_artifact_digest, run.runtime_fingerprint)
            or required and manifest.ci_trigger_id != (run.trigger_event_id if run.trigger == "ci" else None)
            or manifest.artifact_digest is not None and manifest.artifact_digest != run.candidate_artifact_digest
            or manifest.runtime_fingerprint is not None and manifest.runtime_fingerprint != run.runtime_fingerprint):
        decision.reasons.append("common_run_identity_mismatch")
        return decision, False, None
    try:
        _, source = store._check_verification_source(draft, events, selection.contract_digest, clock, memory_review)
        if (plan.source_manifest_digest != source.manifest_digest
                or plan.reference.artifact_digest != source.source.checkpoint_digest
                or plan.paired_activation_limit != draft.policy.paired_activation_limit):
            raise DecisionError("verification_source_mismatch")
        if problem := store._verification_checkpoint_rejection(run, candidate):
            raise DecisionError(problem)
        _check_reference(run, plan.reference)
        if run.compatibility_reasons is not None:
            if (run.status != "rejected" or run.reason != "incompatible_checkpoint_pair"
                    or run.execution is not None or raw.get("paired_result") is not None
                    or any(child.status != "rejected" for child in view.children)
                    or run.compatibility_reasons != store._verification_compatibility_challenge(run, candidate, draft, plan.reference)):
                raise DecisionError("compatibility_evidence_invalid")
            decision.reasons.extend([run.reason, *run.compatibility_reasons])
            return decision, True, min(draft.source.review_expires_at, draft.source.evidence_expires_at, draft.policy.evaluation_horizon)
        if raw.get("paired_result") is not None:
            run.paired_result = PairedInferenceResult.model_validate(raw["paired_result"])
        result = _validate_worker_result(store, run, view, source.plan, for_release=True)
        decision = evaluate_mechanistic_result(selection, draft, result)
    except ValidationError:
        decision.reasons.append("verification_result_invalid")
        return decision, True, None
    except (DecisionError, MechanisticLifecycleError, SourceEligibilityError, RegistrationError,
            PairedInferenceError, TriggerError) as exc:
        decision.reasons.append(exc.code)
        return decision, True, None
    expires = min(draft.source.review_expires_at, draft.source.evidence_expires_at, draft.policy.evaluation_horizon)
    return decision, True, expires


def _ad3_diagnostic(store, manifest, run_id):
    from backend.core.behavioral_comparison_models import CheckpointComparisonRun

    raw = store.checkpoint_comparison(manifest.tenant_id, run_id)
    if raw is None:
        return ComparisonDiagnostic(run_id=run_id, reason="ad3_diagnostic_unavailable")
    try:
        run = CheckpointComparisonRun.model_validate(raw)
    except ValidationError:
        return ComparisonDiagnostic(run_id=run_id, reason="ad3_diagnostic_unavailable")
    if (run.project_id != manifest.project_id or run.benchmark is None or run.benchmark.id != "AD3"
            or run.preflight.candidate.get("version_id") != str(manifest.candidate_version_id)
            or run.preflight.candidate.get("artifact_digest") != manifest.artifact_digest
            or run.preflight.candidate.get("runtime_fingerprint") != manifest.runtime_fingerprint):
        return ComparisonDiagnostic(run_id=run_id, reason="ad3_diagnostic_identity_mismatch")
    if run.status != "succeeded" or run.report is None:
        return ComparisonDiagnostic(run_id=run_id, reason="ad3_diagnostic_unavailable")
    return ComparisonDiagnostic(run_id=run_id, report_digest=run.report.report_digest)


def _release_ci_identity(store, manifest):
    raw = store.verification_trigger_event(manifest.tenant_id, manifest.ci_trigger_id)
    if raw is None:
        raise DecisionError("ci_trigger_identity_missing")
    try:
        event = VerificationTriggerEvent.model_validate(raw)
    except ValidationError as exc:
        raise DecisionError("ci_trigger_identity_invalid") from exc
    ci = event.ci
    if (event.status != "completed" or ci is None
            or (ci.project_id, ci.candidate_version_id, ci.candidate_artifact_digest)
            != (manifest.project_id, manifest.candidate_version_id, manifest.artifact_digest)
            or {(row.contract_id, row.contract_version, row.contract_digest) for row in ci.required} != {
                (row.contract_id, row.contract_version, row.contract_digest) for row in manifest.required
            }):
        raise DecisionError("ci_trigger_identity_mismatch")
    authorize_ci_trigger(manifest.tenant_id, event.requested_by, ci)
    return ci


def build_release_report(store, manifest, actor, identifier, clock, memory_review):
    tenant = manifest.tenant_id
    project = store.get_project(manifest.project_id)
    if project is None or project.tenant_id != tenant:
        raise DecisionError("project_not_found", status=404)
    candidate = store.model_version_lineage(tenant, manifest.candidate_version_id) if manifest.candidate_version_id else None
    reasons = []
    identity = bool(candidate and candidate.project_id == manifest.project_id and candidate.artifact_digest == manifest.artifact_digest
                    and manifest.runtime_fingerprint is not None)
    if not identity:
        reasons.append("common_candidate_identity_invalid")
    if len({item.contract_id for item in manifest.required}) != len(manifest.required):
        identity = False
        reasons.append("duplicate_required_contract")
    ci = None
    if manifest.ci_trigger_id is not None:
        try:
            ci = _release_ci_identity(store, manifest)
        except (DecisionError, TriggerError) as exc:
            identity = False
            reasons.append(exc.code)
    required = []
    expirations = []
    for selection in manifest.required:
        component, matches, expires = _component(store, manifest, selection, candidate, clock, memory_review)
        required.append(component)
        identity = identity and matches
        if expires is not None:
            expirations.append(expires)
    if not identity:
        reasons.append("common_manifest_unverified")
    if not required:
        reasons.append("empty_required_set")
    diagnostics = [
        _component(store, manifest, item, candidate, clock, memory_review, required=False)[0] for item in manifest.diagnostics
    ]
    decided_at = clock()
    expiry = min(expirations) if expirations else None
    verdict = combine_decisions(identity, [item.decision for item in required])
    if expiry is not None and decided_at >= expiry:
        verdict = INCONCLUSIVE
        reasons.append("decision_evidence_expired")
    return MechanisticReleaseReport(
        id=identifier, manifest=manifest, manifest_digest=compute_request_hash(manifest.model_dump(mode="json")),
        decided_at=decided_at, decided_by=actor, expires_at=expiry, decision=verdict,
        common_identity_valid=identity, reasons=reasons, required=required, diagnostics=diagnostics,
        ad3_diagnostics=[_ad3_diagnostic(store, manifest, run_id) for run_id in manifest.ad3_diagnostic_runs],
        ci=ci,
    )


def decision_signature_message(key_id: str, report_digest: str) -> bytes:
    return b"evals-mechanistic-release.v1\n" + _canonical_json_bytes({"key_id": key_id, "report_digest": report_digest})


def verify_release_signature(
    signed: SignedMechanisticDecision, trust: TenantSourceTrust | None, *, expected_manifest: ReleaseManifest | None = None,
) -> None:
    proof, report = signed.signature, signed.report
    if trust is None or proof.key_id not in trust.public_keys or proof.key_id in trust.revoked_key_ids:
        raise DecisionError("untrusted_decision_signer")
    if (proof.report_digest != compute_request_hash(report.model_dump(mode="json"))
            or report.manifest_digest != compute_request_hash(report.manifest.model_dump(mode="json"))):
        raise DecisionError("decision_digest_mismatch")
    if expected_manifest is not None and report.manifest != expected_manifest:
        raise DecisionError("common_manifest_mismatch")
    verify_decision_digest(proof, trust, decision_signature_message)


def verify_decision_digest(proof, trust, message):
    if trust is None or proof.key_id not in trust.public_keys or proof.key_id in trust.revoked_key_ids:
        raise DecisionError("untrusted_decision_signer")
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(trust.public_keys[proof.key_id]))
        key.verify(bytes.fromhex(proof.signature), message(proof.key_id, proof.report_digest))
    except (InvalidSignature, ValueError) as exc:
        raise DecisionError("invalid_decision_signature") from exc


def sign_decision_digest(tenant, digest, message):
    try:
        path = getenv("EVALS_MECHANISTIC_DECISION_KEYS_FILE")
        raw = _read_evidence(Path(path), 256 * 1024) if path else None
        signing = _KEYS.validate_json(raw).get(tenant) if raw is not None else None
        if signing is None:
            raise ValueError("No decision signer")
        key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(signing.private_key))
        trust = load_tenant_trust("EVALS_MECHANISTIC_DECISION_TRUST_FILE", tenant)
    except ValueError as exc:
        raise DecisionError("decision_signing_unavailable", status=503) from exc
    proof = DecisionSignature(
        key_id=signing.key_id, report_digest=digest, signature=key.sign(message(signing.key_id, digest)).hex(),
    )
    verify_decision_digest(proof, trust, message)
    return proof


def sign_release_decision(report: MechanisticReleaseReport) -> SignedMechanisticDecision:
    digest = compute_request_hash(report.model_dump(mode="json"))
    signed = SignedMechanisticDecision(
        report=report, signature=sign_decision_digest(report.manifest.tenant_id, digest, decision_signature_message),
    )
    return signed

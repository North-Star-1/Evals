"""Read models for signed drift history and protected group evidence."""

from json import loads
from urllib.parse import urlencode

from pydantic import ValidationError

from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_contracts import load_tenant_trust
from backend.core.mechanistic_decisions import DecisionError, SignedMechanisticDecision, verify_release_signature
from backend.core.paired_inference_results import PairedInferenceError, PairedInferenceResult
from backend.core.registration_dispatch import RegistrationError, operator_checkpoint_registry
from backend.core.source_eligibility import SourceEligibilityError


def dashboard_url(decision_id):
    return "/app/?" + urlencode({"decision": str(decision_id)}) + "#drift"


def comparison_plan(store, manifest, selection):
    if selection.run_id is None or selection.plan_digest is None:
        return None
    try:
        view = store.verification_plan(manifest.tenant_id, selection.run_id)
    except PairedInferenceError:
        return None
    if view is None:
        return None
    plan = view.plan
    if (plan.digest, plan.project_id, plan.contract_id, plan.contract_version, plan.contract_digest,
        plan.candidate.model_version_id, plan.candidate.artifact_digest, plan.candidate.runtime_fingerprint) != (
        selection.plan_digest, manifest.project_id, selection.contract_id, selection.contract_version,
        selection.contract_digest, manifest.candidate_version_id, manifest.artifact_digest, manifest.runtime_fingerprint,
    ):
        return None
    return plan


def release_history(store, selected, family, now):
    if family is None:
        return []
    tenant = selected.manifest.tenant_id
    try:
        trust = load_tenant_trust("EVALS_MECHANISTIC_DECISION_TRUST_FILE", tenant)
    except SourceEligibilityError:
        return []
    series = None
    rows = []
    seen = set()
    selected_runs = tuple(sorted(str(item.selection.run_id) for item in selected.required if item.selection.run_id))
    for raw, digest, row_id in store.drift_publications(tenant, family.project_id, family.id):
        try:
            signed = SignedMechanisticDecision.model_validate(loads(raw))
            verify_release_signature(signed, trust)
        except (DecisionError, ValueError):
            continue
        report = signed.report
        manifest = report.manifest
        if (str(report.id) != row_id or signed.signature.report_digest != digest
                or (manifest.tenant_id, manifest.project_id) != (tenant, family.project_id)):
            continue
        comparisons = []
        for item in report.required:
            selection = item.selection
            if selection.run_id is None:
                continue
            plan = comparison_plan(store, manifest, selection)
            if plan is None:
                continue
            raw_run = store.verification_run(tenant, selection.run_id) or {}
            proof = next((item for item in store.model_capability_proofs(tenant, manifest.candidate_version_id)
                          if item.id == plan.candidate.capability_proof_id), None)
            profile = compute_request_hash(proof.profile.model_dump(mode="json", exclude={"runtime_fingerprint"})) if proof else None
            comparisons.append({
                "run_id": selection.run_id, "contract_id": selection.contract_id, "contract_version": selection.contract_version,
                "reference_version_id": plan.reference.model_version_id, "protocol_digest": plan.protocol_digest,
                "reference_artifact_digest": plan.reference.artifact_digest, "profile": profile,
                "rerun_of": raw_run.get("rerun_of"),
            })
        runs = tuple(sorted(str(row["run_id"]) for row in comparisons))
        if runs and (runs in seen or runs == selected_runs) and report.id != selected.id:
            continue
        if runs:
            seen.add(runs)
        identity = sorted((str(row["contract_id"]), row["contract_version"], str(row["reference_version_id"]),
                           row["reference_artifact_digest"], row["protocol_digest"], row["profile"] or "")
                          for row in comparisons)
        rows.append({
            "decision_id": report.id, "candidate_version_id": manifest.candidate_version_id, "published_at": report.decided_at,
            "decision": report.decision, "selected": report.id == selected.id,
            "expired": report.expires_at is not None and now >= report.expires_at, "comparisons": comparisons,
            "series_break": series is not None and (series != identity or not identity or any(not row["profile"] for row in comparisons)),
        })
        series = identity
    return rows


def require_raw_checkpoint_rights(plan):
    try:
        entries = {entry.target_id: entry for entry in operator_checkpoint_registry()
                   if entry.tenant_id == plan.tenant_id}
    except RegistrationError as exc:
        raise DecisionError("raw_evidence_denied", status=403) from exc
    for checkpoint in (plan.reference, plan.candidate):
        entry = entries.get(checkpoint.target_id)
        if (entry is None or entry.artifact_digest != checkpoint.artifact_digest or "export_tensors" not in entry.rights):
            raise DecisionError("raw_evidence_denied", status=403)


def ci_run_has_protected_evidence(store, tenant, run):
    seen = set()
    while run:
        if run.get("trigger") == "ci":
            return True
        previous = run.get("rerun_of")
        if not previous:
            return False
        if previous in seen:
            return True
        seen.add(previous)
        run = store.verification_run(tenant, previous)
    return True


def group_measurements(store, release, run_id, group_id):
    report = release.signed.report
    component = next((item for item in report.required if item.selection.run_id == run_id), None)
    plan = comparison_plan(store, report.manifest, component.selection) if component else None
    group = next((item for item in plan.groups if item.id == group_id), None) if plan else None
    if group is None:
        raise DecisionError("drift_group_not_found", status=404)
    require_raw_checkpoint_rights(plan)
    if not release.current or component.evidence_digest is None:
        raise DecisionError("raw_evidence_unavailable")
    raw = store.verification_run(report.manifest.tenant_id, run_id)
    try:
        result = PairedInferenceResult.model_validate((raw or {}).get("paired_result"))
    except ValidationError as exc:
        raise DecisionError("raw_evidence_unavailable") from exc
    if compute_request_hash(result.model_dump(mode="json")) != component.evidence_digest:
        raise DecisionError("raw_evidence_unavailable")
    return {"group_id": group.id, "branches": [
        {"role": branch.role, "cells": [cell for cell in branch.cells if cell.group_id == group.id]}
        for branch in result.branches
    ]}

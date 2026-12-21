"""Authenticated reference-only collection for the frozen GPT-2 capital experiment."""

from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
import json
import os
from pathlib import Path
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import TypeAdapter

from backend.core.bundles import BUNDLE_SCHEMA, bundle_archive
from backend.core.diagnostic_experiments import DiagnosticPlan, planned_sweep_cells
from backend.core.evidence import _canonical_json_bytes, _sha256_digest
from backend.core.idempotency import compute_request_hash
from backend.core.mechanistic_contracts import _read_evidence, load_tenant_trust
from backend.core.model_registry import ApprovedCheckpoint, checkpoint_runtime_fingerprint
from backend.core.paired_inference_results import CapitalArmScores
from backend.core.registration_dispatch import operator_checkpoint_registry, resolve_operator_checkpoint
from backend.core.source_eligibility import (
    ArmMeasurement, CapitalControl, CapitalSource, RetainedSourceRun, SourceBinding, SourceEligibilityError,
    GPT2_CAPITAL_FREEZE_DIGEST as FREEZE_DIGEST, GPT2_CAPITAL_PLAN_DIGEST as PLAN_DIGEST,
    SourceSignature, source_signature_message, verify_capital_source,
)


REFERENCE_DIGEST = "sha256:9321c937799136247822fc8b34aec4708d6432eb3a997e7a805ed32426f7b742"
REFERENCE_REVISION = "607a30d783dfa663caf39e06633721c8d4cfcd7e"
REFERENCE_MODEL = "openai-community/gpt2"
_CONTROLS = TypeAdapter(dict[str, CapitalControl])


@dataclass(frozen=True)
class CapitalFreeze:
    plan: DiagnosticPlan
    controls: dict[str, CapitalControl]
    donors: dict[str, str]
    discovery_bytes: bytes
    reference: ApprovedCheckpoint
    frozen_reference: ApprovedCheckpoint

    def provenance(self) -> dict:
        return {
            **self.plan.discovery.model_dump(mode="json"),
            "origin": "retained_local_development_search",
            "freeze_digest": FREEZE_DIGEST,
        }


def _require(condition, code, message):
    if not condition:
        raise SourceEligibilityError(code, message)


def load_capital_freeze(tenant_id: UUID, project_id: UUID) -> CapitalFreeze:
    setting = os.environ.get("EVALS_GPT2_CAPITAL_FREEZE_DIR")
    _require(setting and str(tenant_id) == os.environ.get("EVALS_GPT2_CAPITAL_REFERENCE_TENANT")
             and str(project_id) == os.environ.get("EVALS_GPT2_CAPITAL_REFERENCE_PROJECT"),
             "capital_scope_unavailable", "The GPT-2 reference freeze is unavailable in this project")
    root = Path(setting).resolve()

    def read(name, expected):
        path = (root / name).resolve()
        _require(path.is_relative_to(root), "capital_freeze_mismatch", "A frozen member leaves the configured root")
        raw = _read_evidence(path, 256 * 1024)
        _require(raw is not None and _sha256_digest(raw) == expected,
                 "capital_freeze_mismatch", f"The frozen {name} is unavailable or changed")
        return raw

    members = json.loads(read("review-freeze.json", FREEZE_DIGEST))["files"]
    plan = DiagnosticPlan.model_validate_json(read("plan.review.json", members["plan.review.json"]))
    _require(compute_request_hash(plan.model_dump(mode="json")) == PLAN_DIGEST,
             "capital_plan_mismatch", "The ordered capital reference plan changed")
    controls_name = "matched-controls.review.json"
    controls = _CONTROLS.validate_json(read(controls_name, members[controls_name]))
    reference_name = "checkpoint-registry.review.json"
    original = ApprovedCheckpoint.model_validate(next(
        row for row in json.loads(read(reference_name, members[reference_name]))
        if row["model_id"] == REFERENCE_MODEL and row["revision"] == REFERENCE_REVISION
    ))
    donors = {}
    for input_id, control in controls.items():
        name = f"controls.review/{original.tenant_id}/{control.unrelated_donor_digest[7:]}.txt"
        donors[input_id] = read(name, control.unrelated_donor_digest).decode("utf-8")

    discovery_name = "development-search.json"
    discovery_bytes = read(discovery_name, plan.discovery.artifact_digest)
    discovery = json.loads(discovery_bytes)
    layer = plan.selection.layers[0]
    site = {"component": plan.selection.components[0], "layer": layer, "token_index": plan.selection.positions[0]}
    selected = next(item for item in discovery["layer_sweep"] if item["layer"] == layer)
    cell = compute_request_hash({"site": site, "example": selected["groups"][0], "seed": plan.seeds[0]})
    _require(discovery["reference_artifact"] == REFERENCE_DIGEST and discovery["selected_layer"] == layer
             and members[discovery_name] == plan.discovery.artifact_digest and cell == plan.discovery.cell_id
             and len(discovery["layer_sweep"]) == plan.discovery.discovery_search_size,
             "capital_discovery_mismatch", "The frozen site does not match its local discovery evidence")
    unscoped = original.model_dump(exclude={"tenant_id", "family_id"})
    entries = [
        entry for entry in operator_checkpoint_registry()
        if entry.tenant_id == tenant_id and entry.model_dump(exclude={"tenant_id", "family_id"}) == unscoped
        and entry.model_id == REFERENCE_MODEL and entry.revision == entry.tokenizer_revision == REFERENCE_REVISION
        and entry.artifact_digest == REFERENCE_DIGEST
        and "intervention" in entry.operations and {"observe", "instrument", "intervene"} <= entry.rights
    ]
    _require(len(entries) == 1, "capital_reference_unavailable", "The exact reference checkpoint is unavailable")
    return CapitalFreeze(plan, controls, donors, discovery_bytes, entries[0], original)


def validate_capital_runtime(freeze: CapitalFreeze, profile: dict | None) -> None:
    # The archived fingerprint records the fixture tenant. Only the registration
    # binding changes when the exact runtime is used in the operator's tenant.
    _require(profile and profile.get("fingerprint") == checkpoint_runtime_fingerprint(profile, freeze.reference)
             and freeze.plan.runtime_fingerprint == checkpoint_runtime_fingerprint(profile, freeze.frozen_reference),
             "capital_reference_unavailable", "The reference runtime differs from the freeze")


def collect_capital_reference(freeze: CapitalFreeze) -> list[dict]:
    from backend.core.paired_inference import LocalCheckpoint, _preflight, collect_capital_cells

    checkpoint = LocalCheckpoint(freeze.reference, *resolve_operator_checkpoint(freeze.reference))
    validate_capital_runtime(freeze, checkpoint.profile)
    _preflight(freeze.plan, freeze.controls, freeze.donors, checkpoint)
    collected = collect_capital_cells(checkpoint, freeze.plan, freeze.controls, freeze.donors)
    measurements = []
    for locator, cell in zip(planned_sweep_cells(freeze.plan), collected, strict=True):
        control = freeze.controls[cell.input_id]
        passed = cell.scores.shams_pass(freeze.plan.absolute_tolerance)
        measurements.append({
            **locator, "observed_revision": REFERENCE_REVISION, "capital_reference_freeze": FREEZE_DIGEST,
            "scores": cell.scores.model_dump(), "control_passed": passed,
            "status": "completed" if passed else "excluded",
            "exclusion_reason": None if passed else "sham_outside_tolerance",
            "control_mapping": control.model_dump(mode="json"),
            "hook_cleanup": {"forward_hooks_restored": True},
        })
    return measurements


def capital_reference_estimate(plan, estimate):
    # Each candidate-margin cell has eight score forwards and four donor forwards.
    return {**estimate, "forward_passes": 12 * len(planned_sweep_cells(DiagnosticPlan.model_validate(plan)))}


def _retained_capital_run(run, freeze, read_artifact):
    _require(run and run["status"] == "succeeded" and run.get("capital_reference_freeze") == FREEZE_DIGEST
             and run["target"].get("requested_revision") == REFERENCE_REVISION,
             "capital_run_unavailable", "A completed authenticated capital reference run is required")
    attempts = [item for item in run["attempts"] if item["status"] == "succeeded"]
    _require(len(attempts) == 1, "capital_run_unavailable", "The capital worker receipt is missing or ambiguous")
    attempt, = attempts
    locators = planned_sweep_cells(freeze.plan)
    rows = run["diagnostic"]["results"]
    _require([row["cell_id"] for row in rows] == [row["cell_id"] for row in locators],
             "capital_run_unavailable", "A capital run lacks the exact frozen measurements")
    refs = {ref["id"]: ref for ref in run["artifacts"]}
    measurements, documents, manifests = [], {}, []
    for locator, row in zip(locators, rows, strict=True):
        ref = refs.get(row["artifact_id"])
        _require(ref and ref["redaction_class"] == "diagnostic_cell" and ref["digest"] == row["artifact_digest"]
                 and row.get("attempt_id") == attempt["attempt_id"],
                 "capital_run_unavailable", "A cell lacks its authenticated worker artifact")
        state, raw = read_artifact(ref)
        _require(state == "available" and raw is not None and _sha256_digest(raw) == ref["digest"],
                 "capital_run_unavailable", "A retained capital worker artifact is unavailable")
        measured = json.loads(raw)
        control = freeze.controls[locator["input_id"]]
        _require(all(measured.get(key) == value for key, value in locator.items())
                 and measured.get("capital_reference_freeze") == FREEZE_DIGEST
                 and measured.get("observed_revision") == REFERENCE_REVISION
                 and measured.get("control_mapping") == control.model_dump(mode="json")
                 and measured.get("hook_cleanup", {}).get("forward_hooks_restored") is True,
                 "capital_run_unavailable", "The retained capital cell provenance differs")
        scores = CapitalArmScores.model_validate(measured["scores"])
        for arm, score in scores.model_dump().items():
            donor = {"donor_digest": control.unrelated_donor_digest,
                     "donor_token_index": control.unrelated_donor_token_index} if arm == "matched_control" else {}
            measurements.append(ArmMeasurement(cell_id=locator["cell_id"], arm=arm, score=score, **donor))
        name = f"artifacts/{UUID(run['run_id'])}/{UUID(ref['id'])}.json"
        documents[name] = raw
        manifests.append({"run_id": run["run_id"], "artifact_id": ref["id"], "sha256": ref["digest"],
                          "path": name, "retention_until": ref["retention_until"]})
    receipt = RetainedSourceRun(
        run_id=run["run_id"], source_run_id=run["source_run_id"], submitted_by=run["submitted_by"],
        worker_receipt_id=attempt["attempt_id"], completed_at=attempt["finished_at"], status="succeeded",
        plan_digest=PLAN_DIGEST, checkpoint_digest=REFERENCE_DIGEST, measurements=measurements,
    )
    return receipt, documents, manifests


def export_capital_source(finding, review, investigation, reference, rerun, freeze, read_artifact, *, now, signer_id):
    """Export a detached signed package from authenticated records and retained artifacts."""
    _require(signer_id not in {finding.author_id, review.reviewer_id},
             "source_signer_required", "A separate operator must sign the reviewed source")
    binding = SourceBinding(tenant_id=finding.tenant_id, project_id=finding.project_id, finding_id=finding.id,
                            finding_revision=finding.revision, review_id=review.id)
    original, original_files, original_refs = _retained_capital_run(reference, freeze, read_artifact)
    repeat, repeat_files, repeat_refs = _retained_capital_run(rerun, freeze, read_artifact)
    entries = original_refs + repeat_refs
    source = CapitalSource(
        schema_version="capital-source.v1", evidence_scope="reviewed", binding=binding, author_id=finding.author_id,
        claim_kind=finding.claim_kind, interpretation=finding.interpretation, review=review,
        checkpoint_digest=REFERENCE_DIGEST, plan_version=reference["plan_version"], num_layers=12,
        controls=freeze.controls, evidence_expires_at=min(datetime.fromisoformat(ref["retention_until"]) for ref in entries),
    )
    files = {
        name: _canonical_json_bytes(value) for name, value in {
            "plan.json": freeze.plan.model_dump(mode="json"), "run.json": original.model_dump(mode="json"),
            "rerun.json": repeat.model_dump(mode="json"), "source_eligibility.json": source.model_dump(mode="json"),
            "artifact_manifests.json": entries,
            "investigation.json": {key: investigation[key] for key in ("id", "project_id", "created_at", "question")},
            "model_identity.json": {"model_id": REFERENCE_MODEL, "requested_revision": REFERENCE_REVISION,
                                    "artifact_digest": REFERENCE_DIGEST},
            "discovery/provenance.json": freeze.provenance(),
        }.items()
    }
    files.update(original_files)
    files.update(repeat_files)
    files["discovery/development-search.json"] = freeze.discovery_bytes
    manifest = {
        "schema_version": BUNDLE_SCHEMA, "investigation_id": investigation["id"], "run_id": str(original.run_id),
        "plan_version": source.plan_version, "plan_digest": PLAN_DIGEST, "source_signer_actor_id": str(signer_id),
        "files": {name: {"size_bytes": len(raw), "sha256": _sha256_digest(raw)} for name, raw in files.items()},
    }
    digest = _sha256_digest(_canonical_json_bytes(manifest))
    path = os.environ.get("EVALS_CAPITAL_SOURCE_SIGNING_KEYS_FILE")
    try:
        signing = json.loads(_read_evidence(Path(path), 256 * 1024) or b"{}") if path else {}
        key = signing[str(binding.tenant_id)]
        private = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(key["private_key"]))
        signature = SourceSignature(key_id=key["key_id"], manifest_digest=digest,
                                    signature=private.sign(source_signature_message(key["key_id"], digest)).hex())
    except (KeyError, TypeError, ValueError):
        raise SourceEligibilityError("source_signing_unavailable", "The operator source signing key is unavailable") from None
    trust = load_tenant_trust("EVALS_CAPITAL_SOURCE_TRUST_FILE", binding.tenant_id)
    archive = bundle_archive(manifest, files)
    verify_capital_source(
        archive, signature, expected=binding, now=now,
        trusted_public_keys={key: bytes.fromhex(value) for key, value in trust.public_keys.items()} if trust else {},
        revoked_key_ids=trust.revoked_key_ids if trust else frozenset(),
    )
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as exported:
        exported.writestr("bundle.zip", archive)
        exported.writestr("signature.json", _canonical_json_bytes(signature.model_dump(mode="json")))
    return output.getvalue(), digest

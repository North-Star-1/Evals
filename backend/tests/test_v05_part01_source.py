"""Part 01B source verification, signature and time-bound agreement cases."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from uuid import UUID
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from backend.core import findings
from backend.core.bundles import BUNDLE_SCHEMA, bundle_archive, verify_bundle_archive
from backend.core.diagnostic_experiments import DiagnosticPlan, planned_sweep_cells
from backend.core.evidence import _canonical_json_bytes, _sha256_digest
from backend.core.source_eligibility import (
    SourceBinding, SourceEligibilityError, SourceSignature, source_signature_message, verify_capital_source,
)
from backend.tests.test_decisions_api import VALID_VECTORS
from backend.tests.test_investigation_findings import body, post, start_finding, workspace
from backend.tests.test_v05_part01_v041 import v041_plan


NOW = datetime(2026, 12, 18, 9, tzinfo=timezone.utc)
KEY_ID = "a01-synthetic"
SCORES = {
    "clean": 2.0, "changed": -2.0, "patched": 1.0, "clean_sham": 2.0,
    "changed_sham": -2.0, "matched_control": -2.0, "reverse": -1.0, "half_strength": -0.5,
}


def fixture_id(value):
    return str(UUID(int=value))


@pytest.fixture
def signed_source(v041_plan):
    model_digest = _sha256_digest(b"synthetic-checkpoint")
    donor_digest = _sha256_digest(b"The capital of Spain is")
    binding = {
        "tenant_id": fixture_id(1), "project_id": fixture_id(2), "finding_id": fixture_id(3),
        "finding_revision": 1, "review_id": fixture_id(4),
    }
    review = {
        "id": binding["review_id"], "finding_id": binding["finding_id"], "finding_revision": 1,
        "reviewer_id": fixture_id(5), "disposition": "agree", "rationale": "Synthetic source fixture",
        "created_at": (NOW - timedelta(hours=1)).isoformat(), "expires_at": NOW.isoformat(),
        "comparison_run_ids": [fixture_id(7)],
    }
    source = {
        "schema_version": "capital-source.v1", "evidence_scope": "synthetic", "binding": binding,
        "author_id": fixture_id(8), "claim_kind": "mechanism_hypothesis", "interpretation": "supported",
        "review": review, "plan_version": 1, "checkpoint_digest": model_digest, "num_layers": 3,
        "controls": {"italy-france": {
            "token_role": "country", "recipient_prompt_tokens": 5, "unrelated_donor_digest": donor_digest,
            "unrelated_donor_token_index": 3,
        }},
        "evidence_expires_at": (NOW + timedelta(days=1)).isoformat(),
    }
    documents = {
        "model_identity.json": {"checkpoint_digest": model_digest},
        "investigation.json": {"project_id": binding["project_id"]},
        "source_eligibility.json": source,
        "plan.json": v041_plan.model_dump(mode="json"),
        "artifact_manifests.json": [],
    }
    for member, run_id, author, receipt, parent, hours in (
        ("run.json", fixture_id(6), source["author_id"], fixture_id(9), None, 3),
        ("rerun.json", fixture_id(7), review["reviewer_id"], fixture_id(10), fixture_id(6), 2),
    ):
        documents[member] = {
            "run_id": run_id, "source_run_id": parent, "submitted_by": author, "worker_receipt_id": receipt,
            "status": "succeeded", "completed_at": (NOW - timedelta(hours=hours)).isoformat(),
            "checkpoint_digest": model_digest,
            "measurements": [
                {"arm": arm, "score": score, **(
                    {"donor_digest": donor_digest, "donor_token_index": 3} if arm == "matched_control" else {}
                )} for arm, score in SCORES.items()
            ],
        }

    # The test signer is separate from the verifier, and its key exists only in memory.
    signer = Ed25519PrivateKey.generate()
    trust_roots = {KEY_ID: signer.public_key().public_bytes_raw()}

    def package(records):
        records = deepcopy(records)
        raw_plan = _canonical_json_bytes(records["plan.json"])
        plan = DiagnosticPlan.model_validate_json(raw_plan)
        cells = planned_sweep_cells(plan)
        for member in ("run.json", "rerun.json"):
            records[member]["plan_digest"] = _sha256_digest(raw_plan)
            records[member]["measurements"] = [
                {**measurement, "cell_id": cell["cell_id"]}
                for cell in cells for measurement in records[member]["measurements"]
            ]
        files = {name: _canonical_json_bytes(value) for name, value in records.items()}
        manifest = {
            "schema_version": BUNDLE_SCHEMA, "run_id": records["run.json"]["run_id"], "plan_version": 1,
            "plan_digest": _sha256_digest(files["plan.json"]),
            "files": {name: {"size_bytes": len(raw), "sha256": _sha256_digest(raw)} for name, raw in files.items()},
        }
        digest = _sha256_digest(_canonical_json_bytes(manifest))
        signature = SourceSignature(
            key_id=KEY_ID, manifest_digest=digest, signature=signer.sign(source_signature_message(KEY_ID, digest)).hex(),
        )
        return bundle_archive(manifest, files), signature

    return documents, package, trust_roots, SourceBinding.model_validate(binding)


def verify_fixture(signed_source, *, allow_synthetic=True, now=NOW - timedelta(seconds=1)):
    documents, package, trust_roots, binding = signed_source
    archive, signature = package(documents)
    return verify_capital_source(
        archive, signature, trusted_public_keys=trust_roots, expected=binding, now=now,
        allow_synthetic=allow_synthetic,
    )


def test_a01_05_independent_verifier_reads_complete_signed_source(signed_source):
    source = verify_fixture(signed_source)
    assert source.reference.run_id == source.rerun.source_run_id
    assert source.rerun.run_id in source.source.review.comparison_run_ids
    assert source.plan.frozen_hypothesis.planned_groups == 1
    assert {row.arm for row in source.reference.measurements} == SCORES.keys()
    assert source.source.evidence_scope == "synthetic"
    with pytest.raises(SourceEligibilityError, match="Synthetic") as denied:
        verify_fixture(signed_source, allow_synthetic=False)
    assert denied.value.code == "synthetic_source"


@pytest.mark.parametrize(("member", "field", "value"), [
    ("investigation.json", "project_id", fixture_id(55)),
    ("model_identity.json", "checkpoint_digest", _sha256_digest(b"different-checkpoint")),
])
def test_a01_05_signed_source_requires_consistent_bundle_identity(signed_source, member, field, value):
    documents, _, _, _ = signed_source
    documents[member][field] = value
    with pytest.raises(SourceEligibilityError) as denied:
        verify_fixture(signed_source)
    assert denied.value.code == "source_binding_mismatch"


@pytest.mark.parametrize("schema", ["unknown", None])
def test_a01_02_rejects_unsupported_or_missing_source_schema(signed_source, schema):
    documents, _, _, _ = signed_source
    records = documents["source_eligibility.json"]
    if schema is None:
        del records["schema_version"]
    else:
        records["schema_version"] = schema
    with pytest.raises(SourceEligibilityError) as denied:
        verify_fixture(signed_source)
    assert denied.value.code == "invalid_source_schema"


@pytest.mark.parametrize("missing", list(SCORES))
def test_a01_06_requires_each_measured_arm_on_linked_rerun(signed_source, missing):
    documents, _, _, _ = signed_source
    rows = documents["rerun.json"]["measurements"]
    rows[:] = [row for row in rows if row["arm"] != missing]
    if missing == "matched_control":
        rows.append({"arm": "random_control", "score": SCORES[missing]})
    with pytest.raises(SourceEligibilityError, match=f"missing {missing}") as denied:
        verify_fixture(signed_source)
    assert denied.value.code == "missing_measurement"


@pytest.mark.parametrize(
    ("member", "arm", "field", "substitute", "code"),
    [
        ("run.json", "matched_control", "donor_digest", _sha256_digest(b"unrelated wrong donor"), "invalid_control"),
        ("run.json", "clean_sham", "score", 0.0, "failed_sham"),
        ("rerun.json", "half_strength", "score", 0.1, "rerun_mismatch"),
    ],
)
def test_a01_06_checks_measured_control_provenance_and_scores(signed_source, member, arm, field, substitute, code):
    documents, _, _, _ = signed_source
    next(row for row in documents[member]["measurements"] if row["arm"] == arm)[field] = substitute
    with pytest.raises(SourceEligibilityError) as denied:
        verify_fixture(signed_source)
    assert denied.value.code == code


def test_a01_06_duplicate_measurement_cannot_satisfy_coverage(signed_source):
    documents, _, _, _ = signed_source
    rows = documents["rerun.json"]["measurements"]
    rows.append(rows[0].copy())
    with pytest.raises(SourceEligibilityError, match="Duplicate") as denied:
        verify_fixture(signed_source)
    assert denied.value.code == "invalid_measurement"


def test_a01_07_rejects_signed_direct_readout_replacement(signed_source):
    documents, _, _, _ = signed_source
    plan = documents["plan.json"]
    plan["inputs"][0].update(recipient_token_index=4, donor_token_index=4)
    plan["selection"].update(layers=[2], positions=[4], donor_positions={"4": 4})
    plan["frozen_hypothesis"]["primary_site"] = "residual:2"
    with pytest.raises(SourceEligibilityError, match="direct readout replacement") as denied:
        verify_fixture(signed_source)
    assert denied.value.code == "direct_readout_replacement"
    assert documents["source_eligibility.json"]["review"]["disposition"] == "agree"


@pytest.mark.parametrize("offset", [timedelta(), timedelta(seconds=1)], ids=["boundary", "after"])
def test_a01_08_signed_agreement_expires_without_artifact_expiry(signed_source, offset):
    assert verify_fixture(signed_source).source.review.disposition == "agree"
    with pytest.raises(SourceEligibilityError, match="agreement expired") as denied:
        verify_fixture(signed_source, now=NOW + offset)
    assert denied.value.code == "review_expired"


def test_a01_08_source_agreement_requires_an_expiry(signed_source):
    documents, _, _, _ = signed_source
    del documents["source_eligibility.json"]["review"]["expires_at"]
    with pytest.raises(SourceEligibilityError, match="agreement with expiry") as denied:
        verify_fixture(signed_source)
    assert denied.value.code == "review_not_current"


def test_a01_08_timed_review_preserves_history_and_blocks_fresh_contract_use(workspace, monkeypatch):
    start = datetime.now(timezone.utc)

    class Clock(datetime):
        current = start

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)

    monkeypatch.setattr(findings, "datetime", Clock)
    monkeypatch.setattr("backend.api.app.datetime", Clock)
    with workspace() as work:
        finding, _ = start_finding(work)
        body(post(work.client, "/findings", finding), 201)
        url = f"/findings/{finding['id']}"
        expiry = start + timedelta(minutes=1)
        recorded = body(post(
            work.client, f"{url}/revisions/1/reviews",
            {"disposition": "agree", "rationale": "Time-bound fixture approval", "expires_at": expiry.isoformat()},
            headers=work.reviewer, key="a01-timed-review",
        ), 201)
        assert datetime.fromisoformat(recorded["expires_at"].replace("Z", "+00:00")) == expiry
        assert body(work.client.get(url), 200)["revisions"][0]["validation_status"] == "validated"
        request = {"project_id": finding["project_id"], "finding_revision": 1,
                   "format": "json", "spec": VALID_VECTORS["valid_contract_spec"]}
        draft = body(post(work.client, f"{url}/contracts", request), 201)
        body(post(work.client, f"/contracts/{draft['id']}/review"), 200)

        Clock.current = expiry
        historical = body(work.client.get(url), 200)["revisions"][0]
        assert historical["reviews"] == [recorded]
        assert historical["validation_status"] == "draft"
        replay = post(
            work.client, f"{url}/revisions/1/reviews",
            {"disposition": "agree", "rationale": "Time-bound fixture approval", "expires_at": expiry.isoformat()},
            headers=work.reviewer, key="a01-timed-review",
        )
        assert body(replay, 201) == recorded
        assert body(post(work.client, f"{url}/contracts", request), 409)["error"] == "finding_review_expired"
        approval = post(work.client, f"/contracts/{draft['id']}/approve", headers=work.reviewer)
        assert body(approval, 409)["error"] == "finding_review_expired"


@pytest.mark.parametrize("variant", ["changed-signature", "wrong-key", "revoked", "changed-member"])
def test_a01_09_rejects_invalid_authenticity_or_integrity(signed_source, variant):
    documents, package, trust_roots, binding = signed_source
    archive, signature = package(documents)
    revoked = frozenset()
    expected_code = "invalid_signature"
    if variant == "changed-signature":
        # Preserve the authenticated manifest digest and all underlying member bytes.
        assert verify_bundle_archive(BytesIO(archive), expected_manifest_digest=signature.manifest_digest)
        first = "1" if signature.signature[0] == "0" else "0"
        signature = signature.model_copy(update={"signature": first + signature.signature[1:]})
    elif variant == "wrong-key":
        trust_roots = {KEY_ID: Ed25519PrivateKey.generate().public_key().public_bytes_raw()}
    elif variant == "revoked":
        revoked = frozenset({KEY_ID})
        expected_code = "untrusted_signer"
    else:
        with ZipFile(BytesIO(archive)) as original:
            manifest = original.read("manifest.json")
            members = {name: original.read(name) for name in original.namelist() if name != "manifest.json"}
        members["rerun.json"] = members["rerun.json"].replace(b'"score":-0.5', b'"score":-0.9')
        archive = bundle_archive(json.loads(manifest), members)
        expected_code = "invalid_source_archive"
    with pytest.raises(SourceEligibilityError) as denied:
        verify_capital_source(
            archive, signature, trusted_public_keys=trust_roots, expected=binding, revoked_key_ids=revoked,
            allow_synthetic=True, now=NOW - timedelta(seconds=1),
        )
    assert denied.value.code == expected_code


def test_a01_10_source_boundary_requires_authorized_fixture(signed_source):
    documents, package, trust_roots, binding = signed_source
    archive, signature = package(documents)
    for supplied, proof, expected_code in (
        (None, None, "missing_source_evidence"),
        (archive, None, "missing_signature"),
        (archive, signature, "source_binding_mismatch"),
    ):
        with pytest.raises(SourceEligibilityError) as denied:
            verify_capital_source(
                supplied, proof, trusted_public_keys=trust_roots, allow_synthetic=True,
                expected=binding.model_copy(update={"project_id": UUID(int=99)}), now=NOW - timedelta(seconds=1),
            )
        assert denied.value.code == expected_code

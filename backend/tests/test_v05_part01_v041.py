"""Part 01 checks for the interfaces supplied by the pinned v0.4.1 dependency."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile

from pydantic import ValidationError
import pytest

from backend.core import bundles, diagnostic_experiments as diagnostics
from backend.core.finding_evidence import assess_evidence
from backend.tests.test_investigation_findings import start_finding, workspace


def digest(raw):
    return "sha256:" + sha256(raw).hexdigest()


@pytest.fixture
def v041_plan():
    if "frozen_hypothesis" not in diagnostics.DiagnosticPlan.model_fields:
        pytest.skip("A01-02: the v0.4.1 diagnostic schema is absent from this checkout.")
    selected = {"cell_id": digest(b"selected"), "artifact_digest": digest(b"discovery-measurements"),
                "component": "residual", "layer": 0, "token_index": 3, "donor_token_index": 3,
                "delta": 3.0, "trivial_output_restoration": False}
    direct = {**selected, "cell_id": digest(b"direct"), "layer": 2,
              "token_index": 4, "delta": 6.0, "trivial_output_restoration": True}
    source = {
        "run_id": "00000000-0000-0000-0000-000000000001", "plan_version": 2,
        "plan": {
            "inputs": [{"group_id": "discovery", "prompt": "Synthetic discovery prompt"}],
            "metric": {"name": "candidate_margin", "units": "nats", "target_token": " Paris", "foil_token": " Rome"},
            "expected_direction": "increase", "absolute_tolerance": 0.001, "seeds": [7], "repetitions": 1,
            "resource_limit": {"max_runtime_seconds": 5, "max_activation_elements": 10000},
        },
        "diagnostic": {"cells": [selected, direct]},
    }
    sample = {
        "dataset_id": "a01-synthetic", "version": 3, "content_digest": digest(b"held-out-test-data"), "seed": 11,
        "items": [{
            "item_id": "italy-france", "group_id": "italy-france", "split": "validation",
            "prompt": "The capital of Italy is", "patch_prompt": "The capital of France is", "token_role": "country",
            "recipient_token_index": 3, "donor_token_index": 3, "target_token": " Paris", "foil_token": " Rome",
            "expected_output": "Paris",
        }],
    }
    data = diagnostics.validation_plan(source, selected, "country", sample).model_dump(mode="json")
    data["controls"].update(bidirectional=True, sensitivity_scales=[0.0, 0.5, 1.0])
    return diagnostics.DiagnosticPlan.model_validate(data)


def test_a01_02_v041_preserves_frozen_search_and_control_schema(v041_plan):
    raw = v041_plan.model_dump_json().encode("utf-8")
    saved = diagnostics.DiagnosticPlan.model_validate_json(raw)
    assert saved.model_dump_json().encode("utf-8") == raw
    assert saved.protocol_version == "diagnostic-v2"
    assert saved.discovery.plan_version == 2
    assert saved.discovery.discovery_search_size == 2
    higher_scoring, selected = saved.discovery.selection_history
    assert higher_scoring["delta"] > selected["delta"]
    assert higher_scoring["trivial_output_restoration"] and not higher_scoring["selected"]
    assert selected["selected"] and selected["cell_id"] == saved.discovery.cell_id
    assert saved.dataset.dataset_version == 3
    assert saved.dataset.sample_ids == ["italy-france"]
    assert saved.frozen_hypothesis.primary_site == "residual:0"
    assert saved.frozen_hypothesis.predicted_direction == "increase"
    assert saved.frozen_hypothesis.stopping_rule == "fixed_n_groups"
    assert saved.frozen_hypothesis.planned_groups == 1
    assert saved.controls.bidirectional
    assert saved.controls.sensitivity_scales == [0.0, 0.5, 1.0]

    malformed = json.loads(raw)
    with pytest.raises(ValidationError, match="protocol_version"):
        diagnostics.DiagnosticPlan.model_validate({**malformed, "protocol_version": "unknown"})
    for section, field in (("frozen_hypothesis", "primary_site"), ("discovery", "artifact_digest"),
                           ("controls", "random_layer")):
        variant = deepcopy(malformed)
        del variant[section][field]
        with pytest.raises(ValidationError, match=rf"{section}\.{field}"):
            diagnostics.DiagnosticPlan.model_validate(variant)


@pytest.fixture
def signed_exports(workspace, monkeypatch):
    if not hasattr(bundles, "verify_manifest_signature"):
        pytest.skip("A01-04/09: the v0.4.1 HMAC bundle interface is absent from this checkout.")
    secret = "a01-synthetic-bundle-key"
    with workspace() as work:
        _, source = start_finding(work)
        url = f"/investigations/{source['investigation_id']}/bundle"
        params = {"run_id": source["run_id"], "include_epistemic_status": True}
        monkeypatch.delenv("EVALS_BUNDLE_SIGNING_SECRET", raising=False)
        unsigned = work.client.get(url, params={**params, "format": "zip"})
        monkeypatch.setenv("EVALS_BUNDLE_SIGNING_SECRET", secret)
        signed = work.client.get(url, params={**params, "format": "zip"})
        manifest = work.client.get(url, params=params)
    for response in (unsigned, signed, manifest):
        assert response.status_code == 200, response.text
    return unsigned, signed, manifest, secret


def test_a01_04_v041_hmac_json_zip_and_unsigned_compatibility(signed_exports):
    unsigned, signed, manifest, secret = signed_exports
    anchored = signed.headers["X-Evals-Manifest-Digest"]
    verified = bundles.verify_bundle_archive(BytesIO(signed.content), expected_manifest_digest=anchored,
                                             signing_secret=secret)
    assert verified == manifest.json()["manifest"]
    assert verified["evidence_assessment"] == manifest.json()["evidence_assessment"]
    assert "epistemic_status" in verified["evidence_assessment"]
    assert anchored == manifest.headers["X-Evals-Manifest-Digest"]
    assert verified["signature"] == signed.headers["X-Evals-Manifest-Signature"]
    assert bundles.verify_manifest_signature(manifest.json()["manifest"], secret)

    original = bundles.verify_bundle_archive(BytesIO(unsigned.content),
                                             expected_manifest_digest=unsigned.headers["X-Evals-Manifest-Digest"])
    with ZipFile(BytesIO(unsigned.content)) as archive, ZipFile(BytesIO(signed.content)) as signed_archive:
        assert digest(signed_archive.read("manifest.json")) == anchored
        assert archive.namelist() == signed_archive.namelist()
        for name in original["files"]:
            assert archive.read(name) == signed_archive.read(name), name
    assert original == {key: value for key, value in verified.items() if key != "signature"}


@pytest.mark.parametrize("variant", ["wrong-key", "unsigned", "changed-signature"])
def test_a01_09_v041_rejects_invalid_hmac_bundle(signed_exports, variant):
    unsigned, signed, manifest, secret = signed_exports
    source = signed.content
    anchor = signed.headers["X-Evals-Manifest-Digest"]
    if variant == "wrong-key":
        secret = "different-synthetic-bundle-key"
    elif variant == "unsigned":
        source = unsigned.content
        anchor = unsigned.headers["X-Evals-Manifest-Digest"]
    else:
        changed = manifest.json()["manifest"]
        signature = changed["signature"]
        changed["signature"] = signature[:-1] + ("1" if signature[-1] == "0" else "0")
        with ZipFile(BytesIO(source)) as archive:
            original = {name: archive.read(name) for name in changed["files"]}
        source = bundles.bundle_archive(changed, original)
        with ZipFile(BytesIO(source)) as archive:
            anchor = digest(archive.read("manifest.json"))
        # The changed archive still passes every byte-integrity check with its new anchor.
        assert bundles.verify_bundle_archive(BytesIO(source), expected_manifest_digest=anchor) == changed
    with pytest.raises(ValueError, match="signature invalid or missing"):
        bundles.verify_bundle_archive(BytesIO(source), expected_manifest_digest=anchor, signing_secret=secret)


@pytest.fixture
def tiny_adapter(v041_plan):
    # Reuse the actual upstream worker fixture. This is a synthetic mechanism control.
    upstream = pytest.importorskip("backend.tests.test_v041_causal_credibility")
    return upstream._make_adapter()


def test_a01_05_06_v041_records_optional_controls_and_excludes_missing_measurements(
    v041_plan, tiny_adapter, monkeypatch,
):
    input_row = v041_plan.inputs[0]
    cell, = diagnostics.planned_sweep_cells(v041_plan)
    measured = diagnostics._matched_validation(tiny_adapter, v041_plan, input_row, cell)
    assert measured["status"] == "completed"
    assert measured["control_causally_reachable"]
    assert measured["scores"]["sham"] == measured["scores"]["changed"]
    assert measured["reverse_patching"]["reverse_effect"] < 0
    assert measured["reverse_patching"]["bidirectional_consistent"]
    assert [point["scale"] for point in measured["sensitivity_curve"]] == [0, 0.5, 1]
    half = measured["sensitivity_curve"][1]
    assert measured["scores"]["changed"] < half["score"] < measured["scores"]["patched"]

    executor = tiny_adapter.executor
    for missing in ("reverse", "half-strength"):
        def executor_with_missing_arm(**metric):
            score = executor(**metric)
            reversing_prompt = tiny_adapter.prompt == input_row.donor_prompt

            def measure(*, seed, intervention):
                if intervention and ((missing == "reverse" and reversing_prompt)
                                     or (missing == "half-strength" and intervention.get("scale") == 0.5)):
                    raise ValueError("Fixture measurement unavailable")
                return score(seed=seed, intervention=intervention)

            return measure

        with monkeypatch.context() as patch:
            patch.setattr(tiny_adapter, "executor", executor_with_missing_arm)
            excluded = diagnostics._matched_validation(tiny_adapter, v041_plan, input_row, cell)
        assert excluded["status"] == "excluded"
        assert excluded["exclusion_reason"] == "unavailable_arm"
        assert "reverse_patching" not in excluded
        assert "sensitivity_curve" not in excluded


@pytest.mark.parametrize("variant", ["intermediate", "direct", "missing-sham", "missing-random-control"])
def test_a01_06_07_v041_retains_measurements_and_limits_mechanistic_claims(v041_plan, tiny_adapter, variant):
    input_row = v041_plan.inputs[0]
    cell, = diagnostics.planned_sweep_cells(v041_plan)
    if variant == "direct":
        cell = {**cell, "layer": 2, "token_index": 4, "donor_token_index": 4, "cell_id": digest(b"direct")}
    measurement = diagnostics._matched_validation(tiny_adapter, v041_plan, input_row, cell)
    assert measurement["status"] == "completed"
    assert measurement["scores"]["patched"] == pytest.approx(measurement["scores"]["clean"])
    assert measurement["scores"]["patched"] > measurement["scores"]["changed"]
    if variant == "missing-sham":
        del measurement["scores"]["sham"]
    elif variant == "missing-random-control":
        del measurement["scores"]["random_control"]

    locator = {key: cell[key] for key in ("cell_id", "layer", "component", "token_index")}
    raw = json.dumps({**measurement, **locator, "observed_revision": tiny_adapter.revision}).encode("utf-8")
    reference = {"id": "a01-measurement", "digest": digest(raw)}
    run = {
        "target": {"requested_revision": tiny_adapter.revision},
        "plan": v041_plan.model_dump(mode="json"),
        "diagnostic": {"planned": [locator], "results": [
            {"cell_id": cell["cell_id"], "artifact_id": reference["id"], "artifact_digest": reference["digest"]},
        ]},
        "artifacts": [reference],
    }
    assessment = assess_evidence(run, lambda _: ("available", raw), claim_kind="mechanism_hypothesis")
    assert assessment["measurements"][0]["artifact_digest"] == digest(raw)
    assert assessment["level"] == ("L3" if variant == "intermediate" else "L0")
    assert assessment["coverage"]["tested_pairs"] == (1 if variant == "intermediate" else 0)
    if variant == "direct":
        assert measurement["trivial_output_restoration"]
        assert assessment["epistemic_status"]["intervention_support"] == "output_restoration_only"
        assert any("direct output-state restoration" in reason for reason in assessment["reasons"])

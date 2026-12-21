"""Part 05 read-only pair preflight through the authenticated API."""

from copy import deepcopy
import json
from struct import pack
from uuid import uuid4

import pytest

from backend.tests.test_investigation_findings import body
from backend.core.forensics_adapter import TransformerForensicsAdapter
from backend.core.idempotency import compute_request_hash
from backend.tests.test_v05_part02_lineage import GRAPH_ROWS, parent, register, snapshot
from backend.tests.test_v05_part03_compositions import catalog, database, postgres


URL = "/v1/checkpoint-comparisons/preflight"


def metric(name, *, site=None, required=False):
    result = {"name": name, "required": required}
    if site is not None:
        result["sites"] = [site]
    return result


RESIDUAL = {"reference_layer": 0, "candidate_layer": 0, "component": "residual", "token_role": "country"}
ATTENTION = {**RESIDUAL, "component": "attn", "heads": [{"reference": 0, "candidate": 0}]}


def role(prompt, word):
    start = prompt.encode().index(word.encode())
    return {"token_role": "country", "start_byte": start, "end_byte": start + len(word.encode())}


def example():
    prompt, donor, control = "Le café de France", "Le café de Italy", "Le café de Spain"
    return {
        "id": "capital", "group_id": "capital", "prompt": prompt, "target": " Paris", "foil": " Rome",
        "roles": [role(prompt, "France")],
        "donor": {"prompt": donor, "roles": [role(donor, "Italy")]},
        "matched_control": {"prompt": control, "roles": [role(control, "Spain")]},
    }


def request(project, reference, candidate, metrics):
    return {
        "project_id": str(project.id), "reference_version_id": reference["id"], "candidate_version_id": candidate["id"],
        "metrics": metrics, "examples": [example()], "seeds": [7],
    }


@pytest.fixture
def aliases(catalog, monkeypatch, tmp_path):
    from backend.core.capability_probes import OperationProbe, ProbeMeasurements

    def measured_fixture(_entry, _cache, _runtime, _profile, operations):
        return {operation: OperationProbe(status="eligible", measurements=ProbeMeasurements(
            forward_passes={"behavioral": 2, "capture": 3, "intervention": 12}[operation],
            vocabulary_size=24, prompt_tokens=4, layers=2, hidden_size=8, parity_error=0., sham_error=0.,
            forward_hooks_restored=True,
        )) for operation in operations}

    monkeypatch.setattr("backend.core.capability_probes.execute_probe", measured_fixture)
    monkeypatch.setattr(TransformerForensicsAdapter, "__init__",
                        lambda *_args, **_kwargs: pytest.fail("Comparison preflight must never load model weights"))
    project, db, stage, open_client = catalog
    return project, db, stage, open_client, tmp_path / "registry.json"


def test_a05_preflight_requires_scoped_registered_versions(aliases):
    project, _, _, open_client, _ = aliases
    with open_client() as client:
        unknown = {"id": str(uuid4())}
        response = client.post(URL, json=request(project, unknown, unknown, [metric("decoded_text")]))
        assert body(response, 404)["error"] == "comparison_version_not_found"


def tokenizer_bytes(*, split=False):
    tokenizers = pytest.importorskip("tokenizers")
    vocabulary = {word: index for index, word in enumerate(
        ("[UNK]", "Le", "café", "de", "France", "Italy", "Spain", "Germany", "Paris", "Rome", "Fran", "ce"),
    )}
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel(vocabulary, unk_token="[UNK]"))
    whitespace = tokenizers.pre_tokenizers.Whitespace()
    tokenizer.pre_tokenizer = (tokenizers.pre_tokenizers.Sequence([
        whitespace, tokenizers.pre_tokenizers.Split(tokenizers.Regex("Fran|ce"), behavior="isolated"),
    ]) if split else whitespace)
    return tokenizer.to_str().encode()


def weight_bytes(fill, elements=8):
    size = elements * 4
    header = json.dumps({"weight": {"dtype": "F32", "shape": [elements], "data_offsets": [0, size]}}).encode()
    return pack("<Q", len(header)) + header + bytes([fill]) * size


def prepare_pair(aliases, *, change=None, link=False, elements=8, rights=None):
    project, _, stage, open_client, manifest = aliases
    config = b'{"model_type":"gpt2","n_embd":8,"n_positions":32,"n_layer":2,"n_head":2,"vocab_size":24}'
    files = {"config.json": config, "tokenizer.json": tokenizer_bytes(), "model.safetensors": weight_bytes(0, elements)}
    stage("base", {"kind": "base"}, updates=files, rights=rights)
    changed = files.copy()
    if change == "split":
        changed["tokenizer.json"] = tokenizer_bytes(split=True)
    elif change == "weights":
        changed["model.safetensors"] = weight_bytes(1)
    stage("candidate", {"kind": "base"}, updates=changed, revision="b" * 40 if change else "a" * 40, rights=rights)
    entries = json.loads(manifest.read_text(encoding="utf-8"))
    for entry in entries:
        entry.update(tokenizer_revision=entry["revision"], operations=["behavioral", "capture", "intervention"])
    manifest.write_text(json.dumps(entries), encoding="utf-8")
    with open_client(automatic_registration_dispatch=True) as client:
        ref = body(register(client, "base", project), 202)["model_version"]
        relation = [parent(ref, "derived_from" if change else "alias_of")] if link else None
        candidate = body(register(client, "candidate", project, relation), 202)["model_version"]
    return ref, candidate


def test_a05_freezes_offsets_mapping_and_three_branch_costs(aliases):
    project, database_path, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [
        metric("decoded_text"), metric("candidate_margin"), metric("prediction_trajectory", site=RESIDUAL),
        metric("attention", site=ATTENTION), metric("intervention_dependency", site=RESIDUAL),
    ])
    payload["max_new_tokens"] = 4
    before = snapshot(database_path, GRAPH_ROWS)
    with open_client() as client:
        report = body(client.post(URL, json=payload), 200)
        assert body(client.post(URL, json=payload), 200) == report
    assert snapshot(database_path, GRAPH_ROWS) == before
    assert report["reference"]["artifact_digest"] == report["candidate"]["artifact_digest"]
    assert len(report["runnable_metrics"]) == 5 and report["required_outcome"] is None
    rows = {row["name"]: row for row in report["metrics"]}
    intervention = rows["intervention_dependency"]
    expected = intervention["estimate"]
    assert expected["reference"] == expected["reference_repeat"]
    assert expected["reference"]["forward_passes"] == expected["candidate"]["forward_passes"] == 12
    assert expected["total_forward_passes"] == 36
    assert rows["prediction_trajectory"]["estimate"]["projection_elements"] == 3 * 3 * 24
    assert rows["attention"]["estimate"]["attention_elements"] == 3 * 4 * 4
    assert report["aggregate"]["total_forward_passes"] == 57
    alignment = intervention["alignment"]
    basis = alignment["basis"]
    assert basis["normalization"] == "transformer.ln_f" and basis["position_policy"] == "absolute_input_token_order"
    assert basis["shared_artifact"] == reference["artifact_digest"]
    first = alignment["examples"][0]["reference"]
    assert first["sites"][0]["recipient"] == {
        "index": 3, "token_id": 4, "start_byte": len("Le café de ".encode()), "end_byte": len("Le café de France".encode()),
    }
    assert first["events"][0]["label_digest"] == compute_request_hash(" Paris")
    assert intervention["alignment_digest"] == compute_request_hash(alignment)
    assert report["preflight_digest"] == compute_request_hash({key: value for key, value in report.items()
                                                               if key != "preflight_digest"})


@pytest.mark.parametrize(("change", "link", "reason"), [
    ("weights", False, "shared_layer_basis_unverified"),
    ("split", True, "ambiguous_token_role"),
])
def test_a05_text_remains_eligible_when_internal_mapping_fails(aliases, change, link, reason):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, change=change, link=link)
    payload = request(project, reference, candidate, [
        metric("decoded_text"), metric("intervention_dependency", site=RESIDUAL, required=True),
    ])
    payload["max_new_tokens"] = 4
    with open_client() as client:
        report = body(client.post(URL, json=payload), 200)
    text, intervention = report["metrics"]
    assert text["status"] == "eligible" and text["estimate"]["total_forward_passes"] == 12
    assert intervention["status"] == "unavailable" and intervention["reasons"] == [reason]
    assert intervention["alignment_digest"] is None
    assert report["runnable_metrics"] == ["decoded_text"]
    assert report["required_outcome"] == "INSUFFICIENT EVIDENCE"


def test_a05_missing_heads_and_ambiguous_roles_have_scoped_reasons(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [
        metric("attention", site={**ATTENTION, "heads": [{"reference": 0, "candidate": 1}]}),
        metric("activation_cosine", site=RESIDUAL), metric("decoded_text"),
    ])
    payload["examples"][0]["roles"] += [role("Le café de France", "café")]
    payload["max_new_tokens"] = 4
    with open_client() as client:
        report = body(client.post(URL, json=payload), 200)
    assert [row["reasons"] for row in report["metrics"]] == [
        ["unmapped_attention_heads"], ["ambiguous_token_role"], [],
    ]


def test_a05_cost_limits_block_individual_and_aggregate_work(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [
        metric("decoded_text"), metric("candidate_margin"), metric("intervention_dependency", site=RESIDUAL, required=True),
    ])
    payload.update(max_new_tokens=4, limits={"max_forward_passes": 35})
    with open_client() as client:
        report = body(client.post(URL, json=payload), 200)
        assert report["metrics"][2]["reasons"] == ["forward_pass_limit_exceeded"]
        assert report["metrics"][2]["estimate"]["total_forward_passes"] == 36
        assert report["runnable_metrics"] == ["decoded_text", "candidate_margin"]
        payload["limits"]["max_forward_passes"] = 14
        limited = body(client.post(URL, json=payload), 200)
        assert limited["aggregate"]["total_forward_passes"] == 15
        assert limited["budget_reasons"] == ["forward_pass_limit_exceeded"]
        assert limited["runnable_metrics"] == []


def test_a05_cka_budgets_gram_matrices_for_ordered_common_samples(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [metric("linear_cka", site=RESIDUAL)])
    alternate = deepcopy(payload["examples"][0])
    alternate.update(id="other", group_id="other", prompt="Le café de Germany")
    alternate["roles"] = [role(alternate["prompt"], "Germany")]
    payload["examples"].append(alternate)
    payload["seeds"].append(17)
    with open_client() as client:
        report = body(client.post(URL, json=payload), 200)
        row, = report["metrics"]
        assert row["status"] == "eligible"
        assert row["estimate"]["reduction_bytes"] == 4 * 8 * 4**2
        payload["examples"].reverse()
        reordering = body(client.post(URL, json=payload), 200)
        assert reordering["metrics"][0]["alignment_digest"] != row["alignment_digest"]


def test_a05_multi_token_events_require_a_sequence_metric(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [
        metric("next_token_probability", required=True), metric("sequence_log_probability"),
    ])
    payload["examples"][0]["target"] = " Paris Rome"
    with open_client() as client:
        report = body(client.post(URL, json=payload), 200)
    single, sequence = report["metrics"]
    assert single["reasons"] == ["scoring_token_boundary_mismatch"]
    assert sequence["status"] == "eligible"
    assert sequence["alignment"]["examples"][0]["reference"]["events"][0]["token_ids"] == [8, 9]
    assert sequence["estimate"]["total_forward_passes"] == 3


def test_a05_weight_residency_and_context_limits_are_checked_before_load(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, elements=300_000)
    payload = request(project, reference, candidate, [metric("decoded_text")])
    with open_client() as client:
        overflow = body(client.post(URL, json=payload), 200)
        assert overflow["metrics"][0]["reasons"] == ["context_limit_exceeded"]
        payload.update(max_new_tokens=4, limits={"max_memory_mb": 1})
        limited = body(client.post(URL, json=payload), 200)
        assert limited["metrics"][0]["reasons"] == ["memory_limit_exceeded"]
        assert limited["metrics"][0]["estimate"]["estimated_peak_memory_bytes"] > 1024**2
        assert limited["runnable_metrics"] == []
        payload["limits"]["max_memory_mb"] = 2
        release = body(client.post(URL, json=payload), 200)
        assert release["runnable_metrics"] == ["decoded_text"]


def test_a05_requires_fresh_proofs_even_for_a_text_only_preview(aliases):
    project, _, _, open_client, manifest = aliases
    reference, candidate = prepare_pair(aliases)
    entries = json.loads(manifest.read_text(encoding="utf-8"))
    entries[1]["rights"] = []
    manifest.write_text(json.dumps(entries), encoding="utf-8")
    payload = request(project, reference, candidate, [metric("decoded_text", required=True)])
    payload["max_new_tokens"] = 4
    with open_client() as client:
        report = body(client.post(URL, json=payload), 200)
    assert report["metrics"][0]["reasons"] == ["candidate:checkpoint_registration_changed"]
    assert report["required_outcome"] == "INSUFFICIENT EVIDENCE"

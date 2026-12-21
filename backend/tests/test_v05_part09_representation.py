"""A09 checks representation metrics and their frozen comparison scope."""

from contextlib import closing
from math import log
from types import SimpleNamespace

import pytest

from backend.core.behavioral_comparison_worker import CheckpointComparisonWorker
from backend.core.control_database import connect_control_database
from backend.core.idempotency import compute_request_hash
from backend.core.representation_comparison import (
    ActivationSample, RepresentationUnavailable, aligned_cosine, attention_js, centered_linear_cka, cka_site_report,
    collect_attention, compare_attention_heads, matched_activations, normalized_attention,
)
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part05_compatibility import (
    ATTENTION, RESIDUAL, aliases, catalog, database, metric, postgres, prepare_pair, request, role,
)
from backend.tests.test_v05_part08_behavioral import URL, actual_pair, collect


def test_a09_centered_cka_is_invariant_to_orthogonal_rotation_and_rejects_constant_rows():
    torch = pytest.importorskip("torch")
    reference = torch.tensor([[0.0, 0.0], [2.0, 1.0], [0.0, 3.0], [4.0, 2.0]])
    rotated = reference @ torch.tensor([[0.0, -1.0], [1.0, 0.0]])
    assert centered_linear_cka(reference, rotated) == pytest.approx(1.0)
    assert centered_linear_cka(reference, rotated[[2, 0, 3, 1]]) == pytest.approx(19 / 37)
    wider = torch.cat((rotated + 9, torch.ones(4, 1)), dim=1)
    assert centered_linear_cka(reference, wider) == pytest.approx(1.0)
    with pytest.raises(RepresentationUnavailable, match="zero_centered_gram_norm"):
        centered_linear_cka(reference[:3], torch.full((3, 2), 0.1, dtype=torch.float64))


def test_a09_cka_separates_sample_alignment_from_shuffled_control_and_reports_subsets():
    torch = pytest.importorskip("torch")
    values = torch.tensor([[0.0, 0.0], [2.0, 1.0], [0.0, 3.0], [4.0, 2.0], [3.0, 5.0]])
    expected = tuple((f"group-{i}", f"example-{i}", 1, 7) for i in range(len(values)))
    reference = [ActivationSample(key, value) for key, value in zip(expected, values, strict=True)]
    repeat = [ActivationSample(key, value.clone()) for key, value in zip(expected, values, strict=True)]
    candidate = [ActivationSample(key, value.flip(0)) for key, value in zip(expected, values, strict=True)]
    mismatched = [candidate[1], candidate[0], *candidate[2:]]
    with pytest.raises(RepresentationUnavailable, match="cka_sample_mismatch"):
        matched_activations(expected, (reference, repeat, mismatched))
    with pytest.raises(RepresentationUnavailable, match="cka_sample_mismatch"):
        matched_activations(expected, (reference, repeat, [candidate[0], candidate[0], *candidate[2:]]))
    report = cka_site_report(0, RESIDUAL, compute_request_hash("site"), expected, (reference, repeat, candidate))
    assert report.usable_group_range == (4, 5)
    assert [point.samples for point in report.points] == [2, 4, 5]
    assert all(point.reference_repeat_cka == pytest.approx(1) and point.candidate_cka == pytest.approx(1) for point in report.points)
    assert report.points[-1].shuffled_candidate_cka < 1
    assert "two_sample_cka_degenerate" in report.points[0].warnings
    assert "high_dimensional_cka_bias" in report.points[0].warnings
    constant = [ActivationSample(key, torch.ones(2)) for key in expected]
    unavailable = cka_site_report(0, RESIDUAL, compute_request_hash("site"), expected, (reference, repeat, constant))
    assert unavailable.unavailable_reason == "zero_centered_gram_norm"
    assert unavailable.points[-1].candidate_cka is None
    assert unavailable.points[-1].reference_repeat_cka == pytest.approx(1)


def test_a09_cosine_is_signed_and_excludes_zero_or_incompatible_vectors():
    torch = pytest.importorskip("torch")
    left = torch.tensor([3., 4.])
    assert aligned_cosine(left, left * 2) == pytest.approx(1)
    assert aligned_cosine(left, -left) == pytest.approx(-1)
    assert aligned_cosine(left, torch.tensor([-4., 3.])) == pytest.approx(0)
    with pytest.raises(RepresentationUnavailable, match="zero_activation_norm"):
        aligned_cosine(left, torch.zeros_like(left))
    with pytest.raises(RepresentationUnavailable, match="activation_width_mismatch"):
        aligned_cosine(left, torch.ones(3))


def test_a09_attention_keeps_common_keys_and_rejects_padding_or_future_leakage():
    indices, probabilities = normalized_attention([0.25, 0.0, 0.75, 0.0], query_index=2, padding_positions=(1,))
    assert indices == [0, 2]
    assert probabilities == pytest.approx([0.25, 0.75])
    for weights in ([0.25, 0.1, 0.65, 0.0], [0.25, 0.0, 0.65, 0.1]):
        with pytest.raises(RepresentationUnavailable, match="masked_attention_mass"):
            normalized_attention(weights, query_index=2, padding_positions=(1,))
    with pytest.raises(RepresentationUnavailable, match="attention_row_not_normalized"):
        normalized_attention([0.1, 0.0, 0.6, 0.0], query_index=2, padding_positions=(1,))
    keys = [{"index": 0, "token_id": 14}, {"index": 2, "token_id": 12}]
    left = {"keys": keys, "weights": [1.0, 0.0]}
    right = {"keys": keys, "weights": [0.0, 1.0]}
    assert attention_js(left, right) == pytest.approx(log(2))
    with pytest.raises(RepresentationUnavailable, match="attention_key_alignment_mismatch"):
        attention_js(left, {**right, "keys": list(reversed(keys))})


def test_a09_missing_runtime_head_leaves_other_heads_available():
    torch = pytest.importorskip("torch")
    site = {"recipient": {"index": 1}, "attention": {"padding_positions": [], "keys": [
        {"index": 0, "token_id": 3}, {"index": 1, "token_id": 4},
    ]}}
    adapter = SimpleNamespace(tokens=torch.tensor([[3, 4, 5]]),
                              attention_rows=lambda **_: torch.tensor([[0.25, 0.75, 0.0]]))
    evidence = collect_attention(adapter, layer=0, site=site, heads=[{"reference": 0}, {"reference": 1}], side="reference")
    assert evidence["heads"][1] == {"head": 1, "unavailable_reason": "attention_head_unavailable"}
    compared = compare_attention_heads(evidence["heads"], evidence["heads"])
    assert compared[0]["js_to_reference_nats"] == 0
    assert "js_to_reference_nats" not in compared[1]


def test_a09_unmapped_heads_and_invalid_padding_remain_unavailable_on_both_stores(aliases):
    project, path, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [metric("attention", site={
        **ATTENTION, "heads": [{"reference": 0, "candidate": 1}],
    }, required=True)])
    with open_client() as client, closing(ControlPlaneStore(path)) as store:
        receipt = body(post(client, URL, payload), 202)
        assert CheckpointComparisonWorker(store).run_once()
        run = body(client.get(receipt["status_url"]), 200)
        assert run["status"] == "inconclusive"
        assert run["report"]["metrics"][0]["reasons"] == ["unmapped_attention_heads"]
        assert run["report"]["row_count"] == 0
        payload["metrics"] = [metric("attention", site=ATTENTION, required=True)]
        payload["examples"][0]["padding_positions"] = [0]
        denied = body(client.post(URL + "/preflight", json=payload), 200)
        assert denied["metrics"][0]["reasons"] == ["invalid_attention_padding"]


@pytest.mark.parametrize("database", ["sqlite"], indirect=True)
@pytest.mark.parametrize("actual_pair", ["different"], indirect=True)
def test_a09_registered_models_measure_representation_and_masked_attention(actual_pair, tmp_path):
    project, path, open_client, reference, candidate, tokenizer, model, torch = actual_pair
    examples = []
    for country in ("France", "Italy", "Spain", "Germany", "Japan"):
        prompt = f"Le café<pad> de {country} is"
        ids = tokenizer.encode(prompt)
        examples.append({"id": country, "group_id": country, "prompt": prompt, "roles": [role(prompt, country)],
                         "padding_positions": [ids.index(tokenizer.pad_token_id)]})
    site_pairs = [RESIDUAL, {**RESIDUAL, "reference_layer": 1, "candidate_layer": 1}]
    payload = request(project, reference, candidate, [
        {"name": "activation_cosine", "required": True, "sites": site_pairs},
        {"name": "linear_cka", "required": True, "sites": site_pairs},
        metric("attention", site={**ATTENTION, "heads": [{"reference": n, "candidate": n} for n in (0, 1)]}, required=True),
    ])
    payload.update(examples=examples, seeds=[7, 11])

    with closing(connect_control_database(path)) as db, db:
        db.execute("INSERT INTO release_reports (decision_id, data_json) VALUES (?, ?)",
                   ("existing-release", '{"decision":"PASS","fixture":"part09"}'))

    def verification_history():
        with closing(connect_control_database(path)) as db:
            return tuple(tuple(tuple(row) for row in db.execute(f"SELECT * FROM {table}").fetchall())
                         for table in ("verification_runs", "release_reports"))

    before = verification_history()
    with open_client(inline_checkpoint_comparison_worker=True) as client:
        run, rows = collect(client, payload)
    assert verification_history() == before
    assert run["status"] == "succeeded", run.get("reason") or run["report"]
    report = run["report"]
    assert report["schema_version"] == "checkpoint-comparison.v2"
    assert [value["measured_rows"] for value in report["metrics"]] == [20, 20, 10]
    assert report["forward_passes"] == dict.fromkeys(("reference", "reference_repeat", "candidate"), 50)
    assert report["rows_digest"] == compute_request_hash([row["row_digest"] for row in rows])

    cosines = [row for row in rows if row["metric"] == "activation_cosine"]
    for row in cosines:
        assert row["reference_repeat"]["values"]["cosine_to_reference"] == pytest.approx(1)
        assert row["candidate_minus_reference"]["l2_norm"] == pytest.approx(
            row["candidate"]["values"]["l2_norm"] - row["reference"]["values"]["l2_norm"],
        )
        assert "vector" not in row["reference"]["values"]
    for index, site in enumerate(report["cka_sites"]):
        assert site["site_index"] == index and site["candidate_layer"] == index
        assert [point["samples"] for point in site["points"]] == [4, 8, 10]
        assert site["usable_group_range"] == [4, 5]
        assert all(point["reference_repeat_cka"] == pytest.approx(1) for point in site["points"])
        assert 0 <= site["points"][-1]["shuffled_candidate_cka"] < 1

    item = next(row for row in rows if row["metric"] == "attention")
    observed = item["candidate"]["values"]
    assert observed["position"]["start_byte"] == len("Le café<pad> de ".encode())
    ids = tokenizer.encode(examples[0]["prompt"])
    query = observed["position"]["index"]
    pads = set(examples[0]["padding_positions"])
    from transformers import AutoModelForCausalLM

    changed_model = AutoModelForCausalLM.from_pretrained(
        tmp_path / "different-comparison", local_files_only=True, attn_implementation="eager",
    ).eval()
    if hasattr(model, "set_attn_implementation"):
        model.set_attn_implementation("eager")
    else:
        model.config._attn_implementation = "eager"
    mask = torch.tensor([[int(i not in pads) for i in range(len(ids))]])
    with torch.inference_mode():
        attention = [checkpoint(torch.tensor([ids]), attention_mask=mask, use_cache=False,
                                output_attentions=True).attentions[0][0, :, query, :] for checkpoint in (model, changed_model)]
        activation = [checkpoint(torch.tensor([ids]), use_cache=False, output_hidden_states=True).hidden_states[1][0, query]
                      for checkpoint in (model, changed_model)]
    direct_cosine = float(torch.nn.functional.cosine_similarity(*activation, dim=0))
    assert cosines[0]["candidate"]["values"]["cosine_to_reference"] == pytest.approx(direct_cosine, abs=1e-6)
    assert direct_cosine < 0.99
    for index, head in enumerate(observed["heads"]):
        keys = [entry["index"] for entry in head["keys"]]
        assert keys == [i for i in range(query + 1) if i not in pads]
        a, b = [row[index, keys].double() for row in attention]
        a, b = a / a.sum(), b / b.sum()
        assert head["weights"] == pytest.approx(b.tolist(), abs=1e-6)
        assert sum(head["weights"]) == pytest.approx(1)
        m = (a + b) / 2
        expected_js = float(0.5 * ((a * (a / m).log()).sum() + (b * (b / m).log()).sum()))
        assert head["js_to_reference_nats"] == pytest.approx(expected_js, abs=1e-10)
        assert expected_js > 0

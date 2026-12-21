"""A08 behavioral measurement through registered comparison jobs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from math import log
from threading import Barrier
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from backend.core.auth import Role, TokenService
from backend.core.behavioral_comparison import BehavioralMeasurementError, behavioral_accuracy, distribution_js
from backend.core.behavioral_comparison_models import BehavioralObservation
from backend.core.behavioral_comparison_worker import CheckpointComparisonWorker
from backend.core.checkpoint_compatibility import ComparisonExample
from backend.core.idempotency import compute_request_hash
from backend.core.investigation_worker import utcnow
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_findings import body, post
from backend.tests.test_v05_part02_lineage import parent, register
from backend.tests.test_v05_part05_compatibility import (
    RESIDUAL, aliases, catalog, database, metric, postgres, prepare_pair, request, role,
)


URL = "/v1/checkpoint-comparisons"


def test_a08_submission_freezes_the_pair_and_replays_its_receipt(aliases):
    project, _, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [metric("decoded_text", required=True)])
    payload["max_new_tokens"] = 2
    with open_client() as client:
        response = post(client, URL, payload, key="a08-comparison")
        receipt = body(response, 202)
        assert response.headers["Location"] == receipt["status_url"]
        assert body(post(client, URL, payload, key="a08-comparison"), 202) == receipt
        changed = post(client, URL, {**payload, "max_new_tokens": 3}, key="a08-comparison")
        assert body(changed, 409)["error"] == "idempotency_conflict"
        run = body(client.get(receipt["status_url"]), 200)
        assert run["status"] == "queued"
        assert run["preflight"]["preflight_digest"] == receipt["preflight_digest"]
        assert run["preflight"]["runnable_metrics"] == ["decoded_text"]


def test_a08_concurrent_delivery_gets_one_run_and_foreign_reads_are_hidden(aliases):
    project, path, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [metric("decoded_text", required=True)])
    payload["max_new_tokens"] = 2
    barrier = Barrier(2, timeout=10)

    def submit(client):
        barrier.wait()
        return body(post(client, URL, payload, key="shared-a08-comparison"), 202)

    with open_client() as left, open_client() as right, ThreadPoolExecutor(2) as workers:
        first, second = list(workers.map(submit, (left, right)))
        assert first == second
        tokens = TokenService(signing_secret="a03-composition-registration-test-key")
        foreign = {"Authorization": f"Bearer {tokens.issue_actor_token(uuid4(), uuid4(), Role.DEVELOPER)}"}
        assert left.get(first["status_url"], headers=foreign).status_code == 404
        assert left.get(first["status_url"] + "/results", headers=foreign).status_code == 404
    with closing(ControlPlaneStore(path)) as store:
        assert store.claim_checkpoint_comparison(now=utcnow())[3].id == UUID(first["run_id"])
        assert store.claim_checkpoint_comparison(now=utcnow()) is None


def test_a08_records_a_blocked_metric_and_fails_closed_on_changed_preflight(aliases):
    project, path, _, open_client, manifest = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    with open_client() as client, closing(ControlPlaneStore(path)) as store:
        blocked = request(project, reference, candidate, [metric("prediction_trajectory", required=True)])
        blocked_url = body(post(client, URL, blocked), 202)["status_url"]
        assert CheckpointComparisonWorker(store).run_once()
        run = body(client.get(blocked_url), 200)
        assert run["status"] == "inconclusive"
        assert run["report"]["metrics"][0]["reasons"] == ["site_mapping_required"]
        assert body(client.get(blocked_url + "/results"), 200)["rows"] == []

        runnable = request(project, reference, candidate, [metric("decoded_text", required=True)])
        runnable["max_new_tokens"] = 2
        expected = body(post(client, URL, runnable, key="compare-then-revoke"), 202)
        manifest.write_text("[]", encoding="utf-8")
        assert body(post(client, URL, runnable, key="compare-then-revoke"), 202) == expected
        assert CheckpointComparisonWorker(store).run_once()
        replaced = body(client.get(expected["status_url"]), 200)
        assert replaced["status"] == "failed" and replaced["reason"] == "comparison_preflight_changed"
        assert replaced["report"] is None


def test_a08_expired_worker_cannot_publish_after_reopen(aliases):
    project, path, _, open_client, _ = aliases
    reference, candidate = prepare_pair(aliases, link=True)
    payload = request(project, reference, candidate, [metric("decoded_text", required=True)])
    payload["max_new_tokens"] = 1
    with open_client() as client:
        receipt = body(post(client, URL, payload), 202)
    with closing(ControlPlaneStore(path)) as first:
        tenant, attempt, deadline, record, _ = first.claim_checkpoint_comparison(now=utcnow())
    with closing(ControlPlaneStore(path)) as second:
        assert second.claim_checkpoint_comparison(now=deadline) is None
        assert not second.finish_checkpoint_comparison(tenant, record.id, attempt, now=deadline, reason="stale_write")
    with open_client() as reopened:
        run = body(reopened.get(receipt["status_url"]), 200)
        assert run["status"] == "interrupted" and run["reason"] == "comparison_lease_expired"
        assert body(reopened.get(receipt["status_url"] + "/results"), 200)["rows"] == []


def test_a08_distribution_divergence_requires_full_vectors_and_matches_independent_math():
    torch = pytest.importorskip("torch")
    left = (0.5, 0.3, 0.2)
    right = (0.1, 0.2, 0.7)
    a, b = (torch.tensor([log(item) for item in row], dtype=torch.float64) for row in (left, right))
    expected = sum(0.5 * (p * log(2 * p / (p + q)) + q * log(2 * q / (p + q)))
                   for p, q in zip(left, right, strict=True))
    assert distribution_js(a, b, 3) == pytest.approx(expected)
    assert distribution_js(a, a, 3) == 0.0
    with pytest.raises(BehavioralMeasurementError, match="full_distribution_required"):
        distribution_js(a[:2], b[:2], 3)


def test_a08_accuracy_counts_paired_exact_answers_flips_and_unique_denominator():
    examples = [ComparisonExample(id=key, group_id="group", prompt="The capital is", expected_answer=label)
                for key, label in (("improved", " Paris"), ("degraded", "Paris"), ("stable", "Paris"),
                                   ("incomplete", "Paris"), ("unlabeled", None))]
    predictions = {
        "improved": ("Paris", "Paris", " Paris"), "degraded": ("Paris", "Paris", " Paris"),
        "stable": ("Paris", "Paris", "Paris"), "incomplete": ("Paris", "Paris", None),
        "unlabeled": ("different", "different", "Paris"),
    }
    rows = []
    for example in examples:
        for _ in (7, 9):
            ref, repeat, candidate = [BehavioralObservation(values={"text": text}) if text is not None
                                      else BehavioralObservation(unavailable_reason="missing_measurement")
                                      for text in predictions[example.id]]
            rows.append(SimpleNamespace(metric="decoded_text", example_id=example.id, reference=ref,
                                        reference_repeat=repeat, candidate=candidate))
    report = behavioral_accuracy(examples, rows)
    assert (report.total_examples, report.labeled_examples, report.eligible_examples) == (5, 4, 3)
    assert (report.wrong_to_correct, report.correct_to_wrong) == (1, 1)
    assert report.reference_accuracy == report.reference_repeat_accuracy == report.candidate_accuracy == 2 / 3
    assert report.candidate_minus_reference_accuracy == 0.0


@pytest.fixture
def actual_pair(catalog, tmp_path, request):
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    tokenizers = pytest.importorskip("tokenizers")
    project, path, stage, open_client = catalog
    checkpoint = tmp_path / "tiny-comparison"
    alphabet = sorted(tokenizers.pre_tokenizers.ByteLevel.alphabet())
    vocabulary = {item: index for index, item in enumerate(["[UNK]", "<eos>", "<pad>", *alphabet])}
    merges = []
    for word in ("Paris", "Rome", "France", "Italy", "Spain", "Germany", "Japan", "The", "capital", "of", "is"):
        prefix = word[0]
        for letter in word[1:]:
            merges.append((prefix, letter))
            prefix += letter
            vocabulary.setdefault(prefix, len(vocabulary))
        merges.append(("Ġ", word))
        vocabulary.setdefault("Ġ" + word, len(vocabulary))
    raw = tokenizers.Tokenizer(tokenizers.models.BPE(vocabulary, merges, unk_token="[UNK]"))
    raw.pre_tokenizer = tokenizers.pre_tokenizers.ByteLevel(add_prefix_space=False)
    raw.decoder = tokenizers.decoders.ByteLevel()
    raw.post_processor = tokenizers.processors.ByteLevel(trim_offsets=False)
    tokenizer = transformers.PreTrainedTokenizerFast(
        tokenizer_object=raw, unk_token="[UNK]", eos_token="<eos>", pad_token="<pad>",
    )
    tokenizer.save_pretrained(checkpoint)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(19)
        model = transformers.GPT2LMHeadModel(transformers.GPT2Config(
            vocab_size=len(vocabulary), n_embd=8, n_head=2, n_layer=2, n_positions=96,
            eos_token_id=1, bos_token_id=1, pad_token_id=2,
        )).eval()
    variant = getattr(request, "param", None)

    def train(checkpoint_model, texts, rate):
        tokens = torch.tensor([tokenizer.encode(text) for text in texts])
        optimizer = torch.optim.SGD(checkpoint_model.parameters(), lr=rate)
        with torch.random.fork_rng(devices=[]):
            torch.manual_seed(71)
            checkpoint_model.train()
            for _ in range(4):
                optimizer.zero_grad()
                loss = checkpoint_model(tokens, labels=tokens, use_cache=False).loss
                loss.backward()
                optimizer.step()
        checkpoint_model.eval()

    if variant == "trained-ad3":
        train(model, ["The capital of France is Paris", "The capital of Italy is Rome"], 0.08)
    model.save_pretrained(checkpoint)
    files = {file.name: file.read_bytes() for file in checkpoint.iterdir()}
    operations = ["behavioral", "capture", "intervention"]
    changed = variant in {"different", "trained-ad3"}
    revision = ("b" if changed else "a") * 40
    candidate_files = files.copy()
    if changed:
        altered = deepcopy(model)
        if variant == "trained-ad3":
            train(altered, ["The capital of Japan is Rome", "The capital of Germany is Rome"], 0.15)
        else:
            with torch.no_grad(), torch.random.fork_rng(devices=[]):
                torch.manual_seed(43)
                altered.transformer.wte.weight.add_(0.02 * torch.randn_like(altered.transformer.wte.weight))
                altered.transformer.h[0].attn.c_attn.weight.mul_(6)
        destination = tmp_path / "different-comparison"
        altered.save_pretrained(destination)
        candidate_files["model.safetensors"] = (destination / "model.safetensors").read_bytes()
    rights = ["observe", "instrument", "intervene", "export_tensors"] if variant == "trained-ad3" else None
    stage("base", {"kind": "base"}, updates=files, operations=operations, rights=rights)
    with open_client(automatic_registration_dispatch=True) as client:
        reference = body(register(client, "base", project), 202)["model_version"]
        composition = {"kind": "base"}
        if variant == "trained-ad3":
            composition = {"kind": "fine_tune", "base_artifact_digest": reference["artifact_digest"],
                           "recipe_digest": compute_request_hash(["sgd", 0.15, 4, "fixed capital training inputs"])}
            revision = None
        stage("candidate", composition, updates=candidate_files, operations=operations, revision=revision,
              tokenizer_revision=reference["tokenizer_revision"] if variant == "trained-ad3" else revision, rights=rights)
        relation = "derived_from" if changed else "alias_of"
        candidate = body(register(client, "candidate", project, [parent(reference, relation)]), 202)["model_version"]
    return project, path, open_client, reference, candidate, tokenizer, model, torch


def collect(client, payload):
    receipt = body(post(client, URL, payload), 202)
    run = body(client.get(receipt["status_url"]), 200)
    deadline = monotonic() + 180
    while run["status"] in {"queued", "running"} and monotonic() < deadline:
        sleep(4)
        run = body(client.get(receipt["status_url"]), 200)
    endpoint = receipt["status_url"] + "/results"
    rows, after = [], -1
    while after is not None:
        page = body(client.get(endpoint, params={"after": after, "limit": 2}), 200)
        rows.extend(page["rows"])
        after = page["next_after"]
    assert [item["ordinal"] for item in rows] == list(range(len(rows)))
    return run, rows


@pytest.mark.parametrize("database", ["sqlite"], indirect=True)
def test_a08_actual_logits_generation_trajectory_and_teacher_forced_sequences(actual_pair):
    project, _, open_client, reference, candidate, tokenizer, model, torch = actual_pair
    prompt = "Le café de France is"
    ids = tokenizer.encode(prompt)
    target_id, = tokenizer.encode(" Paris", add_special_tokens=False)
    foil_id, = tokenizer.encode(" Rome", add_special_tokens=False)
    assert tokenizer.encode("Paris", add_special_tokens=False) != [target_id]

    def direct(tokens):
        with torch.inference_mode():
            return model(torch.tensor([tokens]), use_cache=False).logits[0].double()

    generated = []
    for _ in range(2):
        generated.append(int(direct(ids + generated)[-1].argmax()))
        if generated[-1] == tokenizer.eos_token_id:
            break
    example = {
        "id": "capital", "group_id": "capital", "prompt": prompt, "target": " Paris", "foil": " Rome",
        "expected_answer": tokenizer.decode(generated, skip_special_tokens=True, clean_up_tokenization_spaces=False),
        "roles": [role(prompt, "France")],
    }
    layers = [RESIDUAL, {**RESIDUAL, "reference_layer": 1, "candidate_layer": 1}]
    requested = [metric(name, required=True) for name in ("decoded_text", "next_token_probability", "token_distribution", "candidate_margin")]
    requested.append({"name": "prediction_trajectory", "sites": layers, "required": True})
    payload = request(project, reference, candidate, requested)
    payload.update(examples=[example], max_new_tokens=2)
    with open_client(inline_checkpoint_comparison_worker=True) as client:
        run, rows = collect(client, payload)
        assert run["status"] == "succeeded", run.get("reason") or run["report"]
        assert {item["status"] for item in run["report"]["metrics"]} == {"measured"}
        by_metric = {row["metric"]: row for row in rows}
        decoded = by_metric["decoded_text"]["candidate"]["values"]
        assert decoded["token_ids"] == generated
        assert decoded["decoding"]["max_new_tokens"] == 2
        assert decoded["expected_answer"] == example["expected_answer"] and decoded["exact_match"]
        assert run["report"]["accuracy"]["candidate_accuracy"] == 1.0
        logits = direct(ids)[-1]
        probability = by_metric["next_token_probability"]["reference"]["values"]
        assert probability["probability"] == pytest.approx(float(logits.softmax(-1)[target_id]), abs=1e-7)
        assert probability["target"]["label"] == " Paris"
        assert probability["target"]["start_byte"] == len(prompt.encode())
        assert probability["target"]["end_byte"] == len((prompt + " Paris").encode())
        margin = by_metric["candidate_margin"]["reference"]["values"]
        assert margin["margin_nats"] == pytest.approx(float(logits[target_id] - logits[foil_id]), abs=1e-7)
        distribution = by_metric["token_distribution"]
        assert distribution["candidate_js_nats"] == distribution["reference_repeat_js_nats"] == 0.0
        assert distribution["reference"]["values"]["coverage"] == "full"
        trajectories = [row for row in rows if row["metric"] == "prediction_trajectory"]
        intermediate, final = (row["reference"]["values"] for row in trajectories)
        for point in (intermediate, final):
            assert point["final_parity"]["valid"]
            assert point["position"]["start_byte"] == len("Le café de ".encode())
        at_site = direct(ids)[final["position"]["index"]]
        assert final["margin_nats"] == pytest.approx(float(at_site[target_id] - at_site[foil_id]), abs=1e-6)
        assert final["target_rank"] == int((at_site > at_site[target_id]).sum()) + 1
        assert run["report"]["rows_digest"] == compute_request_hash([item["row_digest"] for item in rows])
        assert run["report"]["forward_passes"] == dict.fromkeys(("reference", "reference_repeat", "candidate"), len(generated) + 5)

        payload.update(examples=[{**example, "target": " Paris Rome"}], metrics=[
            metric("sequence_log_probability", required=True), {"name": "sequence_contrast", "reduction": "mean", "required": True},
            {"name": "prediction_trajectory", "sites": layers, "required": True}, metric("decoded_text", required=True),
        ])
        seq_run, seq_rows = collect(client, payload)
        assert seq_run["status"] == "inconclusive", seq_run.get("reason") or seq_run["report"]
        assert seq_run["report"]["required_outcome"] == "INSUFFICIENT EVIDENCE"
        assert seq_run["report"]["metrics"][2]["reasons"] == ["scoring_token_boundary_mismatch"]
        assert seq_rows[2]["candidate"]["values"]["text"] == decoded["text"]
        tail = tokenizer.encode(" Paris Rome", add_special_tokens=False)
        assert len(tail) == 2
        independently = [float(direct(ids + tail[:i])[-1].log_softmax(-1)[token]) for i, token in enumerate(tail)]
        combined = seq_rows[0]["reference"]["values"]
        assert combined["target"]["conditional_log_probabilities_nats"] == pytest.approx(independently, abs=1e-6)
        assert combined["log_probability_nats"] == pytest.approx(sum(independently), abs=1e-6)
        contrast = seq_rows[1]["reference"]["values"]["contrast_nats"]
        assert contrast == pytest.approx(sum(independently) / 2 - float(logits.log_softmax(-1)[foil_id]), abs=1e-6)
    with open_client() as reopened:
        persisted = body(reopened.get(f"{URL}/{run['id']}"), 200)
        assert persisted["report"] == run["report"]

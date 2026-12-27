"""Freeze, measure and replay a development-only Neutrino calibration."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import fmean, stdev
from types import SimpleNamespace
from uuid import UUID, uuid4

from backend.core.decision_calibration import CalibrationRequest, calibrate_decision
from backend.core.diagnostic_experiments import DiagnosticMetric, SweepInput
from backend.core.fresh_inference import observe_fresh_forwards
from backend.core.forensics_adapter import TransformerForensicsAdapter
from backend.core.model_registry import read_approved_checkpoints, resolve_approved_checkpoint
from backend.core.paired_inference import _score_cell
from backend.core.paired_inference_results import CapitalArmScores
from backend.core.source_eligibility import CapitalControl


SCOPE = "neutrino-reciprocal-development.v1"
SITE = {"layer": 8, "component": "mlp", "seed": 7}
POLICY = {"D": 0.25, "F_ref": 0.5, "F_candidate": 0.4}
TOLERANCE = 0.001
PLANNED_GROUPS = (20, 10, 15)
DEVELOPMENT_GROUPS = 10
TARGETS = {"reference": "neutrino", "reference_repeat": "neutrino", "candidate": "neutrino-changed"}
ARTIFACTS = {
    "neutrino": "sha256:288a61231d30b6b9fab4864373838c70ef7cd787435a945c7dbd39d85d2a16d4",
    "neutrino-changed": "sha256:357a8f51de4e0f89a9022dd2def3b298059e0bc78b4d586735dc13406d9f3162",
}
# Use new development countries first. Fall back to already exposed development
# countries if the pinned tokenizer cannot supply enough distinct single-token labels.
CAPITALS = dict(line.split("|") for line in """
Albania|Tirana
Algeria|Algiers
Angola|Luanda
Armenia|Yerevan
Azerbaijan|Baku
Bahrain|Manama
Bangladesh|Dhaka
Belarus|Minsk
Botswana|Gaborone
Brazil|Brasilia
Bulgaria|Sofia
Chile|Santiago
Colombia|Bogota
Croatia|Zagreb
Cyprus|Nicosia
Czechia|Prague
Djibouti|Djibouti
Ecuador|Quito
Estonia|Tallinn
Fiji|Suva
Finland|Helsinki
Georgia|Tbilisi
Guinea|Conakry
Guyana|Georgetown
Hungary|Budapest
Iceland|Reykjavik
Ireland|Dublin
Jamaica|Kingston
Kazakhstan|Astana
Latvia|Riga
Libya|Tripoli
Lithuania|Vilnius
Luxembourg|Luxembourg
Malawi|Lilongwe
Mali|Bamako
Monaco|Monaco
Morocco|Rabat
Mozambique|Maputo
Namibia|Windhoek
Nepal|Kathmandu
Netherlands|Amsterdam
Nicaragua|Managua
Nigeria|Abuja
Oman|Muscat
Peru|Lima
Philippines|Manila
Qatar|Doha
Romania|Bucharest
Rwanda|Kigali
Senegal|Dakar
Serbia|Belgrade
Singapore|Singapore
Slovakia|Bratislava
Slovenia|Ljubljana
Somalia|Mogadishu
Switzerland|Bern
Tanzania|Dodoma
Tunisia|Tunis
Uganda|Kampala
Ukraine|Kyiv
Uruguay|Montevideo
Uzbekistan|Tashkent
Venezuela|Caracas
Vietnam|Hanoi
Zambia|Lusaka
Zimbabwe|Harare
""".strip().splitlines())
RETAINED_CAPITALS = dict(line.split("|") for line in """
Australia|Canberra
Austria|Vienna
Canada|Ottawa
China|Beijing
Denmark|Copenhagen
Egypt|Cairo
England|London
Germany|Berlin
Greece|Athens
India|New Delhi
Iran|Tehran
Italy|Rome
Japan|Tokyo
Norway|Oslo
Poland|Warsaw
Portugal|Lisbon
Russia|Moscow
Spain|Madrid
Sweden|Stockholm
Thailand|Bangkok
Turkey|Ankara
""".strip().splitlines())


def digest(data):
    return "sha256:" + sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    data = (json.dumps(value, indent=2, allow_nan=False) + "\n").encode("utf-8")
    with path.open("xb") as stream:
        stream.write(data)


def eligible_groups(tokenizer):
    eligible = {}
    capitals = CAPITALS | RETAINED_CAPITALS
    for country in sorted(capitals, key=lambda name: (name in RETAINED_CAPITALS, digest(f"{SCOPE}:{name}".encode()))):
        prompt = f"The capital of {country} is"
        encoded = tokenizer(prompt, return_offsets_mapping=True, add_special_tokens=False)
        positions = [
            index for index, (start, end) in enumerate(encoded.offset_mapping)
            if prompt[start:end].strip() == country
        ]
        if len(positions) == 1:
            eligible[country] = (prompt, encoded.input_ids, positions[0])

    def continues(country, label):
        prompt, ids, _ = eligible[country]
        tail = tokenizer.encode(label, add_special_tokens=False)
        return len(tail) == 1 and tokenizer.encode(prompt + label, add_special_tokens=False) == ids + tail

    def alignment(country):
        _, ids, position = eligible[country]
        return len(ids), position

    labels = {country: " " + capitals[country] for country in eligible}
    participants = [country for country in eligible if continues(country, labels[country])]
    pairs = []
    for left in participants:
        if any(left in pair for pair in pairs):
            continue
        for right in participants:
            if right == left or any(right in pair for pair in pairs) or alignment(left) != alignment(right):
                continue
            left_token = tokenizer.encode(labels[left], add_special_tokens=False)
            right_token = tokenizer.encode(labels[right], add_special_tokens=False)
            if left_token != right_token and continues(left, labels[right]) and continues(right, labels[left]):
                pairs.append((left, right))
                break
        if len(pairs) == DEVELOPMENT_GROUPS:
            break
    unused = [country for country in eligible if all(country not in pair for pair in pairs)]
    groups = []
    for left, right in pairs:
        control = next((country for country in unused if alignment(country) == alignment(left)), None)
        if control is None:
            raise ValueError("Too few aligned matched controls to freeze the study")
        unused.remove(control)
        length, position = alignment(left)
        groups.append({
            "id": f"{left.lower()}-{right.lower()}", "countries": [left, right, control],
            "prompts": [eligible[country][0] for country in (left, right, control)],
            "labels": [labels[left], labels[right]], "length": length, "position": position,
        })
    if len(groups) != DEVELOPMENT_GROUPS:
        raise ValueError("Too few token-aligned reciprocal groups to freeze the study")
    return groups


def checkpoints(args):
    entries = {entry.target_id: entry for entry in read_approved_checkpoints(str(args.registry))}
    selected = {key: entries[key] for key in ARTIFACTS}
    if {key: entry.artifact_digest for key, entry in selected.items()} != ARTIFACTS:
        raise ValueError("The registry does not match the pinned development checkpoints")
    return selected


def freeze(args):
    from transformers import AutoTokenizer

    entries = checkpoints(args)
    ref = entries["neutrino"]
    snapshot, _ = resolve_approved_checkpoint(ref, args.cache, TransformerForensicsAdapter.adapter_version)
    tokenizer = AutoTokenizer.from_pretrained(snapshot, local_files_only=True, trust_remote_code=False)
    frozen = {
        "scope": SCOPE, "site": SITE, "policy": POLICY, "impact_limit": POLICY["D"],
        "planned_groups": list(PLANNED_GROUPS), "exact_fixture": False,
        "sham_tolerance_nats": TOLERANCE, "artifact_digests": ARTIFACTS,
        "tokenizer_digest": ref.files["tokenizer.json"],
        "selection": "new-development-first-then-retained-development-hash-order-token-alignment-only",
        "groups": eligible_groups(tokenizer),
    }
    write(args.output / "freeze.json", frozen)
    print("Froze development groups before loading model weights", flush=True)


def measure(args):
    from backend.core.neutrino_runtime import cap_worker_memory

    frozen, freeze_digest = open_freeze(args.output)
    entry = checkpoints(args)[TARGETS[args.role]]
    if entry.files["tokenizer.json"] != frozen["tokenizer_digest"]:
        raise ValueError("Checkpoint tokenizer differs from the development freeze")
    _, profile = resolve_approved_checkpoint(
        entry, args.cache, TransformerForensicsAdapter.adapter_version, allow_derived=True,
    )
    cap_worker_memory(entry.caps.max_memory_mb)
    adapter = TransformerForensicsAdapter(
        model_id=entry.model_id, revision=entry.revision, prompt=frozen["groups"][0]["prompts"][0],
        checkpoint=entry, cache=args.cache, runtime_fingerprint=profile["fingerprint"],
        device=entry.device, allow_derived=True,
    )
    rows = []
    try:
        with observe_fresh_forwards(adapter.model) as counter:
            for group in frozen["groups"]:
                a, b, matched = group["prompts"]
                label_a, label_b = group["labels"]
                control = CapitalControl(
                    token_role="country", recipient_prompt_tokens=group["length"],
                    unrelated_donor_digest=digest(matched.encode()),
                    unrelated_donor_token_index=group["position"],
                )
                cell = dict(SITE, token_index=group["position"], donor_token_index=group["position"])
                for direction, (prompt, donor, target, foil) in enumerate(
                    ((a, b, label_b, label_a), (b, a, label_a, label_b)),
                ):
                    example = SweepInput(id=f'{group["id"]}-{direction}', group_id=group["id"],
                                         prompt=prompt, donor_prompt=donor)
                    plan = SimpleNamespace(metric=DiagnosticMetric(
                        name="candidate_margin", units="nats", target_token=target, foil_token=foil,
                    ))
                    before = counter.count
                    scores = _score_cell(adapter, plan, example, cell, control, matched)
                    row = {"input_id": example.id, "scores": scores.model_dump(mode="json"),
                           "fresh_forwards": counter.count - before,
                           "hooks_restored": adapter.verify_cleanup()["forward_hooks_restored"]}
                    validate_row(row)
                    rows.append(row)
                print(f"{args.role}: measured {group['id']}", flush=True)
    finally:
        adapter.clear_hooks()
    write(args.output / f"{args.role}.json", {
        "scope": SCOPE, "role": args.role, "freeze_digest": freeze_digest,
        "execution_id": str(uuid4()), "artifact_digest": entry.artifact_digest,
        "runtime_fingerprint": profile["fingerprint"], "runtime": profile,
        "heldout_scored": False, "rows": rows,
    })
    print(f"{args.role}: {len(rows)} reciprocal inputs and {counter.count} fresh forwards", flush=True)


def open_freeze(output):
    raw = (output / "freeze.json").read_bytes()
    frozen = json.loads(raw)
    groups = frozen["groups"]
    countries = [country for group in groups for country in group["countries"]]
    if (frozen["scope"] != SCOPE or frozen["site"] != SITE or frozen["policy"] != POLICY
            or frozen["impact_limit"] != POLICY["D"] or frozen["exact_fixture"] is not False
            or frozen["planned_groups"] != list(PLANNED_GROUPS) or frozen["sham_tolerance_nats"] != TOLERANCE
            or frozen["artifact_digests"] != ARTIFACTS or len(groups) != DEVELOPMENT_GROUPS
            or len(set(countries)) != DEVELOPMENT_GROUPS * 3
            or len({group["id"] for group in groups}) != DEVELOPMENT_GROUPS):
        raise ValueError("Development freeze does not match the prospective study")
    return frozen, digest(raw)


def validate_row(row):
    scores = CapitalArmScores.model_validate(row["scores"])
    if (row["fresh_forwards"] != 12 or row["hooks_restored"] is not True
            or not scores.shams_pass(TOLERANCE)):
        raise ValueError("Arm measurement failed forward, sham or hook validation")
    return scores


def join(frozen, freeze_digest, records):
    ids = [group["id"] for group in frozen["groups"]]
    expected = {f"{group}-{direction}" for group in ids for direction in range(2)}
    branches = {}
    executions = set()
    for role, target in TARGETS.items():
        record = records[role]
        execution = UUID(record["execution_id"])
        if (record["scope"] != SCOPE or record["role"] != role or record["freeze_digest"] != freeze_digest
                or record["artifact_digest"] != ARTIFACTS[target] or record["heldout_scored"] is not False
                or execution in executions):
            raise ValueError("Branch does not match its unique development execution")
        executions.add(execution)
        rows = {row["input_id"]: validate_row(row) for row in record["rows"]}
        if set(rows) != expected or len(record["rows"]) != len(expected):
            raise ValueError("Missing, duplicate or unexpected reciprocal measurement")
        branches[role] = rows
    if records["reference"]["runtime_fingerprint"] != records["reference_repeat"]["runtime_fingerprint"]:
        raise ValueError("Reference repeat used a different runtime")
    repeat_difference = max(
        abs(value - getattr(branches["reference_repeat"][key], arm))
        for key, scores in branches["reference"].items() for arm, value in scores.model_dump().items()
    )
    if repeat_difference > TOLERANCE:
        raise ValueError("Reference repeat disagreed on an arm")
    groups = []
    for group in ids:
        rows = {role: [branch[f"{group}-{i}"] for i in range(2)] for role, branch in branches.items()}
        groups.append({"group_id": group, **{
            role: fmean(row.patched - row.matched_control for row in arms) for role, arms in rows.items()
        }})
    return groups, repeat_difference


def score(args):
    frozen, freeze_digest = open_freeze(args.output)
    branch_files = {role: (args.output / f"{role}.json").read_bytes() for role in TARGETS}
    groups, repeat_difference = join(frozen, freeze_digest, {k: json.loads(v) for k, v in branch_files.items()})
    studies = []
    for planned in frozen["planned_groups"]:
        request = CalibrationRequest(**POLICY, study={
            "development_dataset_digest": freeze_digest, "groups": groups, "units": "nats",
            "planned_groups": planned, "impact_limit": frozen["impact_limit"],
        })
        evidence = calibrate_decision(request)
        studies.append({"request": request.model_dump(mode="json"), "evidence": evidence.model_dump(mode="json")})
        print(f"{planned} planned groups: {evidence.null_pass_rate:.3%} no-loss pass rate", flush=True)
    write(args.output / "calibration.json", {
        "scope": SCOPE, "heldout_scored": False, "freeze_digest": freeze_digest,
        "branch_digests": {role: digest(raw) for role, raw in branch_files.items()},
        "reference_repeat_compared_arms": len(groups) * 2 * len(CapitalArmScores.model_fields),
        "reference_repeat_max_arm_difference_nats": repeat_difference,
        "mean_loss_nats": fmean(group["reference"] - group["candidate"] for group in groups),
        "loss_sd_nats": stdev(group["reference"] - group["candidate"] for group in groups),
        "candidate_effect_sd_nats": stdev(group["candidate"] for group in groups), "studies": studies,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("freeze", "measure", "score"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--role", choices=TARGETS)
    args = parser.parse_args()
    if args.stage != "score" and (args.cache is None or args.registry is None):
        parser.error("Freeze and measurement require a local checkpoint cache and development registry")
    if args.stage == "measure" and args.role is None:
        parser.error("Measurement requires a branch role")
    {"freeze": freeze, "measure": measure, "score": score}[args.stage](args)


if __name__ == "__main__":
    main()

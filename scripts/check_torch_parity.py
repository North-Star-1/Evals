"""Opt-in offline numerical tests. Run with python -m scripts.check_torch_parity MODEL."""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
PINS = Path(__file__).with_name("parity_checkpoints.json")
SNOW = "The color of snow is"
GRASS = "The color of grass is"
SEED = 7
# Same device, model instance and eager kernels. No cross-dtype comparisons.
LOGITS_ATOL = 1e-5
METRIC_ATOL = 2e-6
PROB_ATOL = 1e-12
RTOL = 2e-5


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def digest(path):
    h = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def source(family, pin):
    if family == "neutrino":
        folder = Path(os.environ.get("EVALS_TEST_NEUTRINO_MODEL", Path(os.environ.get("EVALS_NEUTRINO_HOME") or ROOT.parent / "neutrino-live") / "model"))
    else:
        cache = Path(os.environ.get("EVALS_PARITY_CACHE", ROOT / "data/m3-hf-cache"))
        folder = cache / ("models--" + pin["model"].replace("/", "--")) / "snapshots" / pin["revision"]
    for filename, expected in pin["files"].items():
        path = folder / filename
        require(path.is_file(), f"Missing pinned file {path}")
        require(digest(path) == expected, f"Digest mismatch for {path}")
    return folder


def load(family, folder):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    local = dict(local_files_only=True, trust_remote_code=False)
    if family == "neutrino":
        require(torch.cuda.is_available() and torch.cuda.is_bf16_supported(including_emulation=False),
                "Neutrino requires a CUDA runtime and native BF16 support.")
        import fermion
        loader = fermion.language_model_loader()
        model = loader.TrtcV4ForCausalLM.from_pretrained(
            str(folder), **local, dtype=torch.bfloat16).to("cuda:0").eval()
        model.set_attn_implementation("eager")
    else:
        model = AutoModelForCausalLM.from_pretrained(
            str(folder), **local, dtype=torch.float32, use_safetensors=True, attn_implementation="eager"
        ).to("cpu").eval()
    return model, AutoTokenizer.from_pretrained(str(folder), **local)


def cases(tokenizer, layers, sweep):
    def encode(text):
        return tokenizer.encode(text, add_special_tokens=False)
    ids = encode(SNOW)
    require(len(ids) == len(encode(GRASS)) and
            [i for i, (a,b) in enumerate(zip(ids,encode(GRASS))) if a != b] == [3],
            "Expected exactly one aligned concept replacement at position 3")
    require(layers > 9, "Expected an intermediate layer 8")
    last = len(ids) - 1
    def arm(name, kind="patch", donor=None, prompt=SNOW, layer=8, position=3, source_position=3):
        return name, dict(prompt=prompt, donor=donor, layer=layer, position=position,
                          donor_position=source_position, kind=kind)
    yield arm("changed", "baseline")
    yield arm("clean", "baseline", prompt=GRASS)
    yield arm("sham", "sham")
    yield arm("self_patch", donor=SNOW)
    yield arm("patched", donor=GRASS)
    yield arm("reverse_patch", donor=SNOW, prompt=GRASS)
    yield arm("zero_ablation", "ablate")
    yield arm("unrelated_donor", donor="The sound of rain is")
    pool = ["The shape of ice is", "The price of oil is", "The taste of salt is",
            "The smell of tea is", "The size of wood is"]
    eligible = [x for x in pool if len(encode(x)) == len(ids) and
                encode(x)[3] not in (ids[3], encode(GRASS)[3])]
    require(len(eligible) >= 2, "Insufficient compatible random donor prompts")
    yield arm("random_control", donor=random.Random(SEED).choice(eligible))
    yield arm("wrong_donor_position", donor=GRASS, source_position=1)
    yield arm("unchanged_prefix", donor=GRASS, position=1, source_position=1)
    yield arm("output_state_restoration", donor=GRASS, layer=layers-1, position=last, source_position=last)
    if sweep:
        for layer in range(layers):
            for pos in range(len(ids)):
                if (layer,pos) not in {(8,3),(layers-1,last)}:
                    yield arm(f"sweep_{layer}_{pos}", donor=GRASS, layer=layer, position=pos, source_position=pos)
    yield arm("post_cleanup", "baseline")


def run(family, report, sweep=False):
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    pin = json.loads(PINS.read_text(encoding="utf-8"))[family]
    folder = source(family, pin)
    import torch
    import transformers
    from scripts import torch_parity_reference as reference
    from backend.core.forensics_adapter import TransformerForensicsAdapter, classify_intervention_site
    from backend.core.forensics import TokenAlignmentError
    from backend.core.forensics_scoring import compute_distribution_metrics

    torch.manual_seed(SEED)
    model, tokenizer = load(family, folder)
    device = str(model.device)
    layers = len(model.model.layers)
    require(model.training is False and model.device.type == ("cuda" if family == "neutrino" else "cpu"),
            "Wrong model mode or device")
    require(model.dtype == (torch.bfloat16 if family == "neutrino" else torch.float32),
            f"Unexpected runtime precision: {model.dtype}")
    # Share the immutable weights to fit one GPU. Tokenization, hooks, inference
    # calls and all expected measurements are independent of the adapter.
    second = transformers.AutoTokenizer.from_pretrained(str(folder), local_files_only=True, trust_remote_code=False)
    adapter = TransformerForensicsAdapter(model_id=pin["model"], revision=pin["revision"],
        prompt=SNOW, model=model, tokenizer=second, device=device)
    def emit(**record):
        print(json.dumps(record, allow_nan=False), file=report, flush=True)
    emit(event="manifest", checkpoint=pin, device=device, dtype=str(model.dtype), layers=layers,
         torch=str(torch.__version__), transformers=transformers.__version__,
         python=sys.version, adapter=adapter.adapter_version, seed=SEED, sweep=sweep,
         logits_atol=LOGITS_ATOL, metric_atol=METRIC_ATOL, prob_atol=PROB_ATOL, rtol=RTOL,
         files={str(Path(path).name): digest(Path(path)) for path in
                (__file__, reference.__file__, ROOT/"backend/core/forensics_adapter.py",
                 ROOT/"backend/core/forensics_scoring.py")})
    def encode(text):
        return tokenizer.encode(text, add_special_tokens=False)
    target, foil = " green", " white"
    require(len(encode(target)) == len(encode(foil)) == 1 and encode(target) != encode(foil),
            "Expected distinct one-token continuations")
    tid, fid = encode(target)[0], encode(foil)[0]
    if family == "qwen":
        require((tid, encode("green")) == (6176, [13250]), "Pinned Qwen token IDs changed")
    require(encode("green") != encode(target), "Whitespace boundary collapsed")
    for text in [target, "green", foil, "white", " Green", "green ", ""]:
        ids = encode(text)
        valid = len(ids) == 1 and encode(SNOW + text) == encode(SNOW) + ids
        score = expect = None
        try:
            execute = adapter.executor(target_token=text, metric="next_token_probability")
        except (TokenAlignmentError, ValueError):
            require(not valid, f"Unexpected boundary rejection for {text!r}")
            if len(ids) == 1:
                # A literal token can still be measured outside the text-boundary contract.
                direct = reference.forward(model,tokenizer,SNOW,layer=8,position=3,kind="baseline")
                expect = float(direct.double().softmax(0)[ids[0]])
        else:
            require(valid, f"Unexpected boundary acceptance for {text!r}")
            direct = reference.forward(model,tokenizer,SNOW,layer=8,position=3,kind="baseline")
            score = execute(seed=SEED, intervention=None)["score"]
            expect = float(direct.double().softmax(0)[ids[0]])
            require(math.isclose(score,expect,abs_tol=PROB_ATOL,rel_tol=RTOL),f"Token score mismatch {text!r}")
        emit(event="boundary", text=text, ids=ids, accepted=valid,
             probability=score, reference_probability=expect)

    bases = {}
    count = 0
    for name, spec in cases(tokenizer,layers,sweep):
        prompt, donor = spec["prompt"], spec["donor"]
        adapter.set_inputs(prompt=prompt,patch_prompt=donor)
        require(adapter.tokens[0].tolist() == encode(prompt), f"{name}: recipient token mismatch")
        if donor:
            require(second(donor)["input_ids"] == encode(donor), f"{name}: donor token mismatch")
        ref = reference.forward(model, tokenizer, **spec)
        intervention = None
        if spec["kind"] != "baseline":
            intervention = dict(kind=spec["kind"], layer=spec["layer"], token_index=spec["position"])
            if donor:
                intervention["donor_token_index"] = spec["donor_position"]
        execute = adapter.executor(target_token=target, foil_token=foil, metric="next_token_probability")
        actual = execute(seed=SEED,intervention=intervention)
        require(not adapter.handles and adapter.verify_cleanup()["forward_hooks_restored"], name + ": hook leak")
        require((actual["target_token_id"],actual["foil_token_id"]) == (tid,fid), name + ": token IDs")
        got = torch.tensor(actual["_logits"], dtype=torch.float32)
        require(torch.isfinite(got).all().item() and torch.isfinite(ref).all().item(), name + ": nonfinite logits")
        if spec["kind"] == "baseline" and prompt not in bases:
            bases[prompt] = (ref,actual["_logits"])
        base_ref,base_obs = bases[prompt]
        expected = reference.metrics(base_ref,ref,tid,fid)
        observed = compute_distribution_metrics(base_obs,actual["_logits"],target_token_id=tid,foil_token_id=fid)
        expected.update(score=expected["intervened_prob"],log_prob=float(ref.double().log_softmax(0)[tid]))
        observed.update(score=actual["score"],log_prob=actual["log_prob"])
        mismatch = []
        for key,want in expected.items():
            if "rank" in key:
                matches = observed[key] == want
            else:
                atol = PROB_ATOL if key in {"baseline_prob","intervened_prob","score","prob_diff"} else METRIC_ATOL
                matches = math.isclose(observed[key],want,rel_tol=RTOL,abs_tol=atol)
            if not matches:
                mismatch.append(key)
        if name in {"changed", "patched", "reverse_patch", "zero_ablation"}:
            margin = adapter.executor(target_token=target, foil_token=foil, metric="candidate_margin")
            observed["margin"] = margin(seed=SEED, intervention=intervention)["score"]
            expected["margin"] = float(ref[tid].double() - ref[fid].double())
            if not math.isclose(observed["margin"], expected["margin"], abs_tol=METRIC_ATOL, rel_tol=RTOL):
                mismatch.append("margin")
            require(not adapter.handles and adapter.verify_cleanup()["forward_hooks_restored"], name + ": margin hook leak")
        max_error = float((got-ref).abs().max())
        if max_error > LOGITS_ATOL:
            mismatch.append("vocabulary_logits")
        if name in {"sham","self_patch","unchanged_prefix","post_cleanup","output_state_restoration"}:
            unchanged = bases[GRASS if name=="output_state_restoration" else SNOW][0]
            if not torch.allclose(got,unchanged,rtol=0,atol=LOGITS_ATOL):
                mismatch.append("control_invariant")
        if name == "output_state_restoration":
            site = classify_intervention_site(layer=spec["layer"],num_layers=layers,
                token_index=spec["position"],prompt_len=len(encode(prompt)),component="residual")
            require(site["trivial_output_restoration"], "Final output restoration must not count as localization")
        emit(event="arm",name=name,settings=spec,recipient_ids=encode(prompt),
             donor_ids=encode(donor) if donor else None, target_id=tid, foil_id=fid,
             target_foil_logits=[float(got[tid]),float(got[fid])],
             reference_target_foil_logits=[float(ref[tid]),float(ref[fid])],
             reference=expected,evals=observed,max_logit_error=max_error,mismatch=mismatch)
        require(not mismatch, f"{name}: mismatched {mismatch}. See the JSONL record.")
        count += 1
        print(f"PASS {family} {name}  max logit error {max_error:.4g}",flush=True)
    require(count >= 13, "Incomplete parity matrix")
    emit(event="complete",arms=count,passed=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family",choices=["qwen","neutrino"])
    parser.add_argument("--sweep",action="store_true",help="Also patch every layer and aligned prompt token")
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    path = args.output or ROOT / "data" / "parity" / f"{args.family}-{time.time_ns()}.jsonl"
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x",encoding="utf-8") as report:
        print("Report",path,flush=True)
        try:
            run(args.family,report,args.sweep)
        except Exception as exc:
            print(json.dumps({"event":"failure","error":str(exc)}),file=report)
            raise


if __name__ == "__main__":
    main()

"""Compare persisted EVALS observations and child scores to fresh PyTorch forwards."""
import json
import math
from random import Random

from scripts.check_torch_parity import LOGITS_ATOL, METRIC_ATOL, PROB_ATOL, RTOL, require
from scripts.semantic_protocol import LAYER, SEED, TOL


def expected_arms(row, cell, validation):
    pos, donor_pos = row["recipient_token_index"], row["donor_token_index"]
    if validation:
        mapping = cell["control_mapping"]
        # Fixed prompts differ at exactly one concept, with a single shared suffix.
        pool = [i for i in range(pos+2) if i != pos]
        chosen = Random(f"{SEED}:{row['item_id']}").choice(pool)
        require(mapping["seed"] == SEED and mapping["pool_size"] == len(pool)
                and mapping["recipient"] == mapping["donor"] == chosen, "Unexpected control mapping")
        yield "clean", "baseline", True, pos, donor_pos
        yield "changed", "baseline", False, pos, donor_pos
        yield "sham", "sham", False, pos, donor_pos
        yield "patched", "patch", False, pos, donor_pos
        yield "random_control", "patch", False, chosen, chosen
    else:
        yield "baseline", "baseline", False, pos, donor_pos
        yield "sham", "sham", False, pos, donor_pos
        yield "intervention", row.get("kind","patch"), False, pos, donor_pos


def compare_run(work, run, items, model, tokenizer, log):
    import numpy as np
    import torch
    from scripts import torch_parity_reference as oracle
    from backend.core.forensics_scoring import compute_distribution_metrics

    plan = run["plan"]
    validation = plan.get("mode") == "validation"
    diagnostic = plan["operation"] == "diagnostic"
    folder = work / run["run_id"]
    records = iter(json.loads(x) for x in (folder/"index.jsonl").read_text(encoding="utf8").splitlines())
    attempt = run["attempts"][-1]["attempt_id"]
    def encode(text):
        return tokenizer.encode(text, add_special_tokens=False)
    rows = {r["item_id"]:r for r in items}
    require(len(rows)==len(items), "Duplicate inputs")
    if diagnostic:
        cells = run["diagnostic"]["cells"]
        require(len(cells)==len(items) and {c["input_id"] for c in cells}==set(rows),"Cell coverage mismatch")
    else:
        require(len(run["observations"])==3*len(items) and len(run["pairs"])==len(items),
                "Missing worker observations")
        cells = run["pairs"]
    require([r["id"] for r in plan["inputs"]]==[c["input_id"] for c in cells],"Input order changed")
    summary = []
    effects = []
    for cell in cells:
        key = cell["input_id"]
        row = rows[key]
        require(cell["control_passed"] is True and cell["seed"] == SEED, f"{key}: failed control")
        if diagnostic:
            require(cell["status"]=="completed" and cell["availability"]=="available"
                    and cell["observed_revision"]==run["target"]["requested_revision"]
                    and cell["layer"]==LAYER and cell["component"]=="residual"
                    and cell["group_id"]==row["group_id"] and cell["token_index"]==row["recipient_token_index"]
                    and cell["donor_token_index"]==row["donor_token_index"]
                    and not cell.get("trivial_output_restoration"), f"{key}: incomplete or incorrect site")
            scores = cell["scores"]
        else:
            scores = {}
            for obs in run["observations"]:
                if obs["input_id"] != key:
                    continue
                require(obs["revision_status"]=="matched" and obs["layer"]==LAYER
                        and obs["hook_cleanup"]["forward_hooks_restored"]
                        and obs["output"]["score"]==obs["score"], f"{key}: invalid saved observation")
                scores[obs["condition"]] = obs["score"]
        target,foil = encode(row["target_token"]),encode(row["foil_token"])
        require(len(target)==len(foil)==1 and target!=foil, "Invalid target or foil")
        t,f = target[0],foil[0]
        base = None
        names = set()
        for name,kind,clean,pos,dp in expected_arms(row,cell,validation):
            names.add(name)
            receipt = next(records,None)
            prompt = row["patch_prompt"] if clean else row["prompt"]
            donor = None if clean else row.get("patch_prompt")
            require(receipt and receipt["attempt"]==attempt and receipt["seed"]==SEED and
                    receipt["prompt"]==prompt and receipt["input_ids"]==encode(prompt) and receipt["token"]==t and
                    receipt["foil"]==(f if diagnostic else None), f"{key}/{name}: unmatched child receipt")
            edit = receipt["edit"]
            require(edit.get("kind","baseline")==kind and edit.get("component","residual")=="residual"
                    and edit.get("scale",1)==1, f"{key}/{name}: operation mismatch")
            if kind != "baseline":
                require((edit["layer"],edit["token_index"])==(LAYER,pos),"Wrong layer or recipient")
            if kind=="patch":
                require(receipt["donor"]==donor and edit["donor_token_index"]==dp,"Wrong patch source")
            observed = torch.from_numpy(np.load(folder/receipt["file"],allow_pickle=False))
            ref = oracle.forward(model,tokenizer,prompt,layer=LAYER,position=pos,kind=kind,
                                 donor=donor,donor_position=dp)
            require(ref.shape==observed.shape and torch.isfinite(ref).all() and torch.isfinite(observed).all(),
                    "Non-finite or misaligned vocabulary")
            if name in {"changed","baseline"}:
                base = (ref,observed)
            ref0,obs0 = base or (ref,observed)
            expected = oracle.metrics(ref0,ref,t,f)
            actual = compute_distribution_metrics(obs0.tolist(),observed.tolist(),target_token_id=t,foil_token_id=f)
            expected["log_probability"] = float(ref.double().log_softmax(0)[t])
            actual["log_probability"] = float(observed.double().log_softmax(0)[t])
            expected["saved_score"] = (float(ref[t].double()-ref[f].double()) if diagnostic
                                       else expected["intervened_prob"])
            actual["saved_score"] = scores[name]
            errors = []
            for metric,want in expected.items():
                prob = metric in {"baseline_prob","intervened_prob","prob_diff"} or (not diagnostic and metric=="saved_score")
                match = actual[metric]==want if "rank" in metric else math.isclose(
                    actual[metric],want,rel_tol=RTOL,abs_tol=PROB_ATOL if prob else METRIC_ATOL)
                if not match:
                    errors.append(metric)
            max_error = float((observed-ref).abs().max())
            if max_error > LOGITS_ATOL:
                errors.append("full_logits")
            if name=="sham" and float((observed-obs0).abs().max()) > LOGITS_ATOL:
                errors.append("sham_logits")
            print(json.dumps(dict(run=run["run_id"],attempt=attempt,item=key,arm=name,
                  edit=edit,target=t,foil=f,worker_logits=[float(observed[t]),float(observed[f])],
                  oracle_logits=[float(ref[t]),float(ref[f])],max_logit_error=max_error,
                  reference=expected,worker=actual,mismatches=errors),allow_nan=False),file=log,flush=True)
            require(not errors,f"{key}/{name}: mismatched {errors}")
        require(set(scores)==names,"Unexpected arm set")
        baseline = scores["changed" if validation else "baseline"]
        effect = scores["patched" if validation else "intervention"] - baseline
        effects.append(effect)
        require(abs(scores["sham"]-baseline)<=TOL and
                math.isclose(cell["delta" if diagnostic else "effect"],effect,abs_tol=1e-12),
                "Persisted effect or sham mismatch")
        if not diagnostic:
            status = "inconclusive" if abs(effect)<=TOL else "supported" if effect>0 else "contradicted"
            require(cell["hypothesis_status"]==status, f"{key}: incorrect hypothesis status")
            if key in {"unchanged_prefix","self_patch"}:
                require(abs(effect)<=PROB_ATOL,"Identity control moved the score")
        if validation:
            require(cell["hook_cleanup"]["forward_hooks_restored"]
                    and cell.get("control_causally_reachable") is True, "Invalid matched control")
            summary.append(dict(group=key,position=row["recipient_token_index"],
                                control_position=cell["control_mapping"]["recipient"],**scores))
    require(next(records,None) is None,"Extra inference receipt")
    if validation:
        result=run["validation_result"]
        matched=sum(r["patched"]-r["random_control"] for r in summary)/len(summary)
        require(result["eligible_groups"]==len(items) and
                math.isclose(result["mean_matched_effect"],matched,abs_tol=1e-10),
                "Worker validation aggregate does not match retained scores")
    if not diagnostic:
        require(run["scored_pairs"]==len(items) and
                math.isclose(run["mean_effect"],sum(effects)/len(effects),abs_tol=1e-12),
                "Worker intervention aggregate does not match retained scores")
    return summary

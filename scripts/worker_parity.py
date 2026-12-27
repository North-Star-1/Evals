"""Offline API -> persistent queue -> supervised child -> artifact -> PyTorch checks."""
import argparse
import csv
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from scripts.check_torch_parity import (
    GRASS, SNOW, PINS, ROOT, cases, digest, load, require, LOGITS_ATOL, METRIC_ATOL, PROB_ATOL, RTOL,
)
from scripts.semantic_protocol import heldout, summarize, LAYER, ROLE, SEED, TOL
from scripts.worker_evidence import compare_run
from scripts.worker_observations import record_claim


def save(path, value):
    with path.open("x",encoding="utf8") as output:
        json.dump(value, output, allow_nan=False, indent=2)


def configure(family, pin, work, tenant):
    native = family=="neutrino"
    cache = Path(os.environ.get("EVALS_TEST_NEUTRINO_CACHE", ROOT.parent/"neutrino-runtime-cache") if native
                 else os.environ.get("EVALS_PARITY_CACHE", ROOT/"data/m3-hf-cache")).resolve()
    source = cache/("models--"+pin["model"].replace("/","--"))/"snapshots"/pin["revision"]
    for name, checksum in pin["files"].items():
        require(digest(source/name)==checksum, f"Checkpoint mismatch: {source/name}")
    registry = work/"registry.json"
    save(registry,[dict(target_id=family,tenant_id=str(tenant),family_id=str(uuid4()),model_id=pin["model"],
        revision=pin["revision"],tokenizer_revision=pin["revision"],files=pin["files"],
        adapter="neutrino-trtc-v4" if native else "transformer",device="cuda" if native else "cpu",
        dtype="bfloat16" if native else "float32",operations=["behavioral","capture","intervention"],
        rights=["observe","instrument","intervene"])])
    # This command owns a fresh database and one local test tenant, never a workspace queue.
    for key in tuple(os.environ):
        if key.startswith("EVALS_"):
            del os.environ[key]
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_CACHE=str(cache),
        EVALS_INVESTIGATION_ARTIFACT_STORE="sqlite",EVALS_MODEL_REGISTRY_PATH=str(registry),
        EVALS_DB_PATH=str(work/"test.db"),EVALS_INVESTIGATION_WORKER="external",
        EVALS_TOKEN_SIGNING_SECRET=secrets.token_hex(32))
    return source


def api(client, path, payload=None, status=201):
    response = (client.get(path) if payload is None else
                client.post(path,json=payload,headers={"Idempotency-Key":str(uuid4())}))
    require(response.status_code == (200 if payload is None else status),
            f"{path}: HTTP {response.status_code} {response.text[:900]}")
    return response.json()


def settings(name):
    return dict(input_set_version=name,expected_direction="increase",seeds=[SEED],repetitions=1,
                resource_limit=dict(max_runtime_seconds=300,max_activation_elements=1000000),
                absolute_tolerance=TOL)


def worker_examples(tokenizer, layers):
    patches,ablate=[],[]
    for name,spec in cases(tokenizer, layers, False):
        if name=="output_state_restoration" or spec["kind"] not in {"patch","ablate"}:
            continue
        row=dict(item_id=name,kind=spec["kind"],prompt=spec["prompt"],patch_prompt=spec["donor"],
                 recipient_token_index=spec["position"],donor_token_index=spec["donor_position"],
                 target_token=" green",foil_token=" white")
        (ablate if row["kind"]=="ablate" else patches).append(row)
    require(len(patches)==7 and len(ablate)==1,"Unexpected worker test matrix")
    return patches,ablate


def intervention(rows):
    inputs=[]
    for row in rows:
        mapping = dict(rule="explicit_token_indices",recipient_token_index=row["recipient_token_index"])
        if row["patch_prompt"]:
            mapping["donor_token_index"]=row["donor_token_index"]
        inputs.append(dict(id=row["item_id"],group="repeatability",prompt=row["prompt"],
                           donor_prompt=row["patch_prompt"],token_alignment=mapping))
    return dict(**settings("worker-v1"),operation="intervention",inputs=inputs,
                metric=dict(name="next_token_probability",units="probability",target_token=" green"),
                intervention=dict(kind=rows[0]["kind"],layer=LAYER))


def discovery():
    return dict(**settings("discovery-v1"),operation="diagnostic",protocol_version="diagnostic-v2",
        mode="sweep",inputs=[dict(id="discovery",group_id="discovery",prompt=SNOW,donor_prompt=GRASS)],
        metric=dict(name="candidate_margin",units="nats",target_token=" green",foil_token=" white"),
        selection=dict(kind="patch",layers=[LAYER],positions=[3],components=["residual"],donor_positions={"3":3}))


def queue(client,family,pin,report,control,hold):
    from backend.core.investigation_worker import main as supervise
    runs=[]
    def investigation(question):
        return "/investigations/"+api(client,"/investigations",dict(target_id=family,question=question))["id"]

    def submit(label, base, saved, rows, source=None):
        payload = {"plan_version":saved["version"]}
        if source:
            payload["source_run_id"]=source["run_id"]
        launch=api(client,base+"/runs",payload,202)
        print(f"{family} · {label} · {launch['run_id']}",flush=True)
        supervise(once=True,child_target=record_claim)
        done=api(client,launch["status_url"])
        save(report/(label+".json"),done)
        require(done["run_id"]==launch["run_id"] and done["status"]=="succeeded",
                f"{label}: worker failed. Inspect {report}/{label}.json")
        require(done["target"]["requested_revision"]==pin["revision"] and
                done["plan_version"]==saved["version"] and done["plan"].get("runtime_fingerprint")
                and done["plan"]["runtime_fingerprint"]==saved["plan"]["runtime_fingerprint"],
                "Revision, plan or runtime drift")
        require(len(done["attempts"])==1 and done["attempts"][0]["status"]=="succeeded","Missing successful attempt")
        if source:
            require(done["source_run_id"]==source["run_id"] and done["reproduction"]["within_tolerance"]
                    and done["run_id"]!=source["run_id"],"Linked replay mismatch")
        runs.append((label,done,rows))
        return done

    if control:
        base=investigation("Do controlled edits reproduce reference next-token scores?")
        patches,ablation=control
        saved=api(client,base+"/plans",intervention(patches))
        original=submit("patch",base,saved,patches)
        submit("replay",base,saved,patches,original)
        submit("ablation",base,api(client,base+"/plans",intervention(ablation)),ablation)
    if hold:
        base=investigation("Does a layer-8 concept patch increase donor answer margin over a matched control?")
        datasets=[]
        # Smaller GPU batches fit the same worker deadline. Freeze all groups
        # before the first validation and aggregate all 30 by original ID.
        batch_size = 3 if family == "neutrino" else 15
        for i, offset in enumerate(range(0, len(hold), batch_size)):
            data=dict(dataset_id=f"opposites-{i+1}",version=1,name=f"Untouched antonyms {i+1}",
                      items=hold[offset:offset+batch_size])
            api(client,"/datasets",data)
            datasets.append(data)
        saved=api(client,base+"/plans",discovery())
        pilot=dict(item_id="discovery",group_id="discovery",prompt=SNOW,patch_prompt=GRASS,
                   recipient_token_index=3,donor_token_index=3,target_token=" green",foil_token=" white")
        result=submit("discovery",base,saved,[pilot])
        site,=result["diagnostic"]["cells"]
        require(site["control_passed"] and site["layer"]==LAYER and site["token_index"]==3,"Invalid discovery")
        plans=[]
        for data in datasets:
            frozen=api(client,result["status_url"]+"/follow-ups",dict(cell_id=site["cell_id"],token_role=ROLE,
                       dataset_id=data["dataset_id"],dataset_version=1,sample_seed=SEED,limit=len(data["items"])))
            plan=frozen["plan"]
            require(set(plan["dataset"]["sample_ids"])=={r["item_id"] for r in data["items"]}
                    and plan["discovery"]["artifact_digest"]==site["artifact_digest"],"Follow-up provenance mismatch")
            plans.append((data,frozen))
        for data,frozen in plans:
            submit(data["dataset_id"],base,frozen,data["items"])
    return runs


def study(args, work, report):
    tenant=uuid4()
    pin=json.loads(PINS.read_text(encoding="utf8"))[args.family]
    source=configure(args.family,pin,work,tenant)
    from fastapi.testclient import TestClient
    from backend.api.app import create_app, configured_forensics
    from backend.core.auth import Role, TokenService
    import torch
    import transformers
    tokenizer=transformers.AutoTokenizer.from_pretrained(str(source),local_files_only=True,trust_remote_code=False)
    hold=heldout(lambda s:tokenizer.encode(s,add_special_tokens=False)) if args.held_out else []
    service=configured_forensics()
    target=service.targets[args.family]
    require(target.runtime_profile and not target.unavailable_reason, str(target.unavailable_reason))
    layers=target.runtime_profile["architecture"]["layers"]
    require(layers > LAYER+1, "Study requires an intermediate layer")
    control=worker_examples(tokenizer,layers) if args.worker else None
    save(report/"manifest.json",dict(checkpoint=pin,holdout=hold,controls=control,site=LAYER,seed=SEED,
         torch=str(torch.__version__),transformers=transformers.__version__,tolerance=TOL,
         runtime=target.runtime_profile,
         logits_atol=LOGITS_ATOL,prob_atol=PROB_ATOL,metric_atol=METRIC_ATOL,rtol=RTOL,
         primary="patched minus random_control in target-minus-foil logits",bootstrap_resamples=10000,
         files={f:digest(ROOT/f) for f in [
            "scripts/worker_parity.py","scripts/worker_observations.py","scripts/worker_evidence.py",
            "scripts/semantic_protocol.py","scripts/torch_parity_reference.py","scripts/check_torch_parity.py",
            "backend/core/investigation_worker.py","backend/core/forensics_adapter.py","backend/api/app.py",
            "backend/core/diagnostic_experiments.py","backend/core/forensics_scoring.py"]}))
    tokens=TokenService(signing_secret=os.environ["EVALS_TOKEN_SIGNING_SECRET"])
    headers={"Authorization":"Bearer "+tokens.issue_actor_token(tenant,uuid4(),Role.DEVELOPER)}
    app=create_app(db_path=work/"test.db",token_service=tokens,forensics_service=service,
                   inline_investigation_worker=False,inline_checkpoint_comparison_worker=False,
                   automatic_registration_dispatch=False)
    with TestClient(app,headers=headers) as client:
        runs=queue(client,args.family,pin,report,control,hold)

    print("Comparing saved artifacts and worker logits against independent PyTorch forwards",flush=True)
    model,oracle_tokenizer=load(args.family,source)
    results=[]
    with (report/"parity.jsonl").open("x",encoding="utf8") as log:
        for label,run,items in runs:
            results.extend(compare_run(work,run,items,model,oracle_tokenizer,log))
            print("PASS",label,flush=True)
    with (report/"parity.jsonl").open(encoding="utf8") as records:
        errors=[json.loads(row)["max_logit_error"] for row in records]
    require(len(errors)==45*int(args.worker)+153*int(args.held_out),"Incomplete arm matrix")
    require(len({r["attempts"][0]["attempt_id"] for _,r,_ in runs})==len(runs),"Repeated worker attempt")
    summary=dict(numerical_parity="passed",model=pin["model"],arms=len(errors),max_logit_error=max(errors),
                 runs=[r["run_id"] for _,r,_ in runs])
    if args.held_out:
        summary["held_out"]=summarize(results)
        with (report/"semantic.csv").open("x",encoding="utf8",newline="") as stream:
            writer=csv.DictWriter(stream,fieldnames=list(results[0]))
            writer.writeheader()
            writer.writerows(results)
    save(report/"summary.json",summary)
    print(json.dumps(summary,indent=2))


def isolated_study(args, work, report):
    # A spawned process releases SQLite handles before the parent removes the
    # temporary database on Windows, even when an assertion keeps a traceback.
    try:
        study(args, work, report)
    except Exception as exc:
        save(report/"failure.json", dict(error=str(exc), completed=False))
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family",choices=["qwen","neutrino"])
    parser.add_argument("--worker",action="store_true")
    parser.add_argument("--held-out",action="store_true")
    parser.add_argument('--output-dir',type=Path)
    args=parser.parse_args()
    if not (args.worker or args.held_out):
        parser.error("Choose --worker, --held-out, or both")
    report=args.output_dir or ROOT/"data"/"parity"/f"{args.family}-worker-{time.time_ns()}"
    report.mkdir(parents=True)
    print("Report",report,flush=True)
    try:
        with TemporaryDirectory(prefix="evals-parity-") as scratch:
            from multiprocessing import get_context
            child = get_context("spawn").Process(target=isolated_study, args=(args, Path(scratch), report))
            child.start()
            try:
                child.join()
                if child.exitcode:
                    raise RuntimeError(f"Study process exited with code {child.exitcode}. See runner output.")
            finally:
                if child.is_alive():
                    child.terminate()
                    child.join()
                child.close()
    except Exception as exc:
        if not (report/"failure.json").exists():
            save(report/"failure.json",dict(error=str(exc),completed=False))
        raise
    finally:
        save(report/"checksums.json",{f.name:digest(f) for f in report.iterdir() if f.is_file()})


if __name__=="__main__":
    main()

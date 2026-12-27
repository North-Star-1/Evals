"""Local desktop P0 controls. Only fixed commands can be submitted."""
import asyncio
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from uuid import UUID, uuid4
import xml.etree.ElementTree as ET

import psutil
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from backend.api.model_connections import local_request
from backend.core.auth import Role

ROOT = Path(__file__).resolve().parents[2]
MODELS = ("qwen", "neutrino")
SUITES = ("checks", "adapter", "sweep", "worker", "heldout")
TESTS = ("hypothesis_status", "intervention_protocol", "intervention_reproduction",
         "investigation_interventions", "investigations_api", "multi_model_forensics",
         "model_forensics", "worker_semantics", "score_precision", "validation_ui")
GPU = Path(os.environ.get("NEUTRINO_PYTHON") or Path.home()/"miniconda3/envs/torch-gpu/python.exe")
CPU = Path(os.environ.get("EVALS_PARITY_PYTHON") or sys.executable)
NATIVE = Path(os.environ.get("EVALS_NEUTRINO_HOME") or ROOT.parent / "neutrino-live")
DEPS = Path(os.environ.get("EVALS_NEUTRINO_DEPS") or ROOT.parent / "neutrino-runtime-deps")


def now():
    return datetime.now(timezone.utc).isoformat()


def parse_selection(data):
    if not isinstance(data, dict) or set(data) != {"models","suites"}:
        raise ValueError("Choose models and checks")
    def selected(key, allowed):
        value = data[key]
        if (not isinstance(value,list) or not value or len(value)>len(allowed)
                or any(item not in allowed for item in value) or len(value)!=len(set(value))):
            raise ValueError("Invalid validation selection")
        return [item for item in allowed if item in value]
    return selected("models",MODELS),selected("suites",SUITES)


def steps(models,suites):
    if "checks" in suites:
        yield "shared","protocol"
        yield "shared","frontend"
    for model in models:
        if "sweep" in suites or "adapter" in suites:
            yield model,"sweep" if "sweep" in suites else "adapter"
        if "worker" in suites or "heldout" in suites:
            yield model,"+".join(s for s in ("worker","heldout") if s in suites)


def command(model, suite, folder):
    if suite=="frontend":
        node=shutil.which("node.exe" if os.name=="nt" else "node")
        if not node:
            raise FileNotFoundError("Node.js is missing from PATH")
        return [node,"--test",*map(str,sorted((ROOT/"frontend/tests").glob("*.test.mjs")))]
    args=[str(GPU if model=="neutrino" else CPU),"-B","-u","-m"]
    if suite=="protocol":
        return args+["pytest","-q","-p","no:cacheprovider","--junitxml",str(folder/"tests.xml"),
                     *[f"backend/tests/test_{test}.py" for test in TESTS]]
    if suite in {"adapter","sweep"}:
        return args+["scripts.check_torch_parity",model,"--output",str(folder/"arms.jsonl")]+(
            ["--sweep"] if suite=="sweep" else [])
    return args+["scripts.worker_parity",model,"--output-dir",str(folder/"worker")]+(
        ["--worker"] if "worker" in suite else [])+(["--held-out"] if "heldout" in suite else [])


def environment(model,suite):
    env={k:v for k,v in os.environ.items() if k.upper() in {
        "PATH","PATHEXT","SYSTEMROOT","WINDIR","USERPROFILE","HOME","TEMP","TMP","LOCALAPPDATA",
        "APPDATA","SYSTEMDRIVE","PROGRAMFILES","COMSPEC","LANG","CUDA_PATH","CUDA_VISIBLE_DEVICES",
        "EVALS_NEUTRINO_HOME","EVALS_PARITY_CACHE","EVALS_TEST_NEUTRINO_CACHE","EVALS_TEST_NEUTRINO_MODEL"}}
    env.update(PYTHONUTF8="1",PYTHONNOUSERSITE="1",HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",
               HF_HUB_DISABLE_TELEMETRY="1",HF_HUB_DISABLE_IMPLICIT_TOKEN="1")
    if model=="neutrino":
        deps=NATIVE/"gpu-deps" if suite in {"sweep","adapter"} else DEPS
        env["PYTHONPATH"]=os.pathsep.join(map(str,[NATIVE/"vendor",deps,ROOT]))
    return env


def inventory():
    pins=json.loads((ROOT/"scripts/parity_checkpoints.json").read_text(encoding="utf8"))
    result={}
    for name in MODELS:
        pin=pins[name]
        native=name=="neutrino"
        env=environment(name,"worker")
        cache=Path(env.get("EVALS_TEST_NEUTRINO_CACHE",ROOT.parent/"neutrino-runtime-cache") if native
                   else env.get("EVALS_PARITY_CACHE",ROOT/"data/m3-hf-cache"))
        path=cache/("models--"+pin["model"].replace("/","--"))/"snapshots"/pin["revision"]
        adapter=Path(env.get("EVALS_TEST_NEUTRINO_MODEL",NATIVE/"model")) if native else path
        def ok(root):
            return all((root/f).is_file() for f in pin["files"])
        result[name]={"model":pin["model"],"device":"CUDA · BF16" if native else "CPU · FP32",
                      "python":(GPU if native else CPU).is_file(),
                      "adapter":ok(adapter) and (not native or (NATIVE/"vendor/fermion").is_dir()),
                      "worker":ok(path) and (not native or (DEPS.is_dir() and (NATIVE/"vendor/fermion").is_dir()))}
    return result


def read_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def extract(folder,suite):
    if suite=="protocol":
        root=ET.parse(folder/"tests.xml").getroot()
        return {"cases":[{"name":case.get("name"),"status":next(
            (k for k in ("failure","error","skipped") if case.find(k) is not None),"passed")}
            for case in root.iter("testcase")]}
    if suite=="frontend":
        lines=(folder/"runner.log").read_text(encoding="utf8",errors="replace").splitlines()
        return {"counts":[l for l in lines if l.startswith(("# tests ","# pass ","# fail ","# skipped "))]}
    if suite in {"adapter","sweep"}:
        rows=[json.loads(l) for l in (folder/"arms.jsonl").read_text(encoding="utf8").splitlines()]
        return {"manifest":next((r for r in rows if r.get("event")=="manifest"),None),
                "arms":[r for r in rows if r["event"]=="arm"],
                "tokens":[r for r in rows if r["event"]=="boundary"],
                "complete":bool(rows and rows[-1].get("passed") and rows[-1].get("event")=="complete")}
    base=folder/"worker"
    result={}
    for key in ("summary","checksums","manifest"):
        if (base/(key+".json")).exists():
            result[key]=read_json(base/(key+".json"))
    if (base/"parity.jsonl").exists():
        result["arms"]=[json.loads(l) for l in (base/"parity.jsonl").read_text(encoding="utf8").splitlines()]
    if (base/"semantic.csv").exists():
        items={r["group_id"]:r for r in read_json(base/"manifest.json")["holdout"]}
        with (base/"semantic.csv").open(encoding="utf8",newline="") as stream:
            result["pairs"]=[{**items[r["group"]],**{k:float(v) for k,v in r.items() if k!="group"}} for r in csv.DictReader(stream)]
    return result


def terminate(process):
    try:
        root=psutil.Process(process.pid)
        children=root.children(recursive=True)
        for child in [root,*children]:
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        _,alive=psutil.wait_procs([root,*children],timeout=4)
        for child in alive:
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
    except psutil.NoSuchProcess:
        pass


class Validation:
    def __init__(self,root):
        self.root=root
        self.current=None
        self.task=None
        self.stop=threading.Event()

    def save(self):
        job=self.current
        path=self.root/job["id"]/"job.json"
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(job,allow_nan=False),encoding="utf8")
        tmp.replace(path)

    def history(self):
        jobs=[]
        for path in self.root.glob("*/job.json"):
            try:
                job=read_json(path)
                if job["id"]!=path.parent.name:
                    continue
                if job["status"]=="running" and (not self.current or job["id"]!=self.current["id"]):
                    job["status"]="interrupted"
                    for item in job["steps"]:
                        if item["status"] in {"queued","running"}:
                            item["status"]="interrupted"
                jobs.append(job)
            except (ValueError,KeyError,OSError):
                continue
        return sorted(jobs,key=lambda x:x["started"],reverse=True)[:40]

    def start(self,models,suites):
        if self.task and not self.task.done():
            raise HTTPException(409,"A validation is already running.")
        identifier=str(uuid4())
        (self.root/identifier).mkdir(parents=True)
        self.stop.clear()
        self.current=dict(id=identifier,models=models,suites=suites,started=now(),status="running",
                          steps=[dict(model=m,suite=s,status="queued") for m,s in steps(models,suites)])
        self.save()
        self.task=asyncio.create_task(self.run())
        return self.current

    def launch(self,folder,step):
        suite,model=step["suite"],step["model"]
        args=command(model,suite,folder)
        if not Path(args[0]).is_file():
            raise FileNotFoundError("Missing Python interpreter for "+model)
        started=time.monotonic()
        with (folder/"runner.log").open("xb") as log:
            process=subprocess.Popen(args,cwd=ROOT,env=environment(model,suite),stdin=subprocess.DEVNULL,
                stdout=log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            try:
                while process.poll() is None:
                    if self.stop.wait(0.5):
                        return "cancelled"
                    if time.monotonic()-started > 10800:
                        raise TimeoutError("Three-hour stage time limit reached")
                    stream=folder/("arms.jsonl" if suite in {"adapter","sweep"} else "worker/parity.jsonl")
                    if stream.is_file():
                        with stream.open("rb") as records:
                            step["records"]=sum(1 for _ in records)
                    elif (folder/"worker").is_dir():
                        step["runs"]=sum((folder/"worker"/(name+".json")).exists() for name in
                            ("patch","replay","ablation","discovery","opposites-1","opposites-2"))
            finally:
                if process.poll() is None:
                    terminate(process)
        if process.returncode:
            raise RuntimeError("Check failed")
        return "passed"

    async def run(self):
        job=self.current
        try:
            for i,step in enumerate(job["steps"]):
                if self.stop.is_set():
                    step["status"]="cancelled"
                    continue
                folder=self.root/job["id"]/str(i)
                folder.mkdir()
                step.update(status="running",started=now())
                self.save()
                try:
                    step["status"]=await asyncio.to_thread(self.launch,folder,step)
                    if step["status"]=="passed":
                        result=await asyncio.to_thread(extract,folder,step["suite"])
                        if step["suite"] in {"adapter","sweep"} and not result.get("complete"):
                            raise ValueError("No completion record")
                        if step["model"]!="shared" and "complete" not in result and result.get("summary",{}).get("numerical_parity")!="passed":
                            raise ValueError("No verified worker summary")
                except Exception as exc:
                    step.update(status="failed",error=str(exc)[:300])
                    path=folder/"runner.log"
                    if path.is_file():
                        with path.open("rb") as log:
                            log.seek(max(0,path.stat().st_size-2000))
                            step["diagnostic"]=log.read().decode("utf8","replace")
                step["ended"]=now()
                self.save()
            job["status"]="cancelled" if self.stop.is_set() else (
                "passed" if all(s["status"]=="passed" for s in job["steps"]) else "failed")
        except Exception as exc:
            job.update(status="failed",error=str(exc)[:300])
        finally:
            job["ended"]=now()
            self.save()

    async def shutdown(self):
        self.stop.set()
        if self.task:
            await self.task


def mount_validation(app,authenticate,identity,root=None):
    owner=sha256(str(identity).encode()).hexdigest()
    manager=Validation(root or ROOT/"data/parity/ui"/owner)

    def guard(request):
        auth=authenticate(request)
        if (not identity or (auth.tenant_id, auth.actor_id) != identity
                or auth.role != Role.DEVELOPER or not local_request(request)):
            raise HTTPException(403,"Local desktop access required.")

    def response(body,code=200):
        return JSONResponse(body,status_code=code,headers={"Cache-Control":"no-store"})

    @app.get("/workspace/validation",include_in_schema=False)
    async def status(request:Request):
        guard(request)
        jobs=manager.history()
        if manager.current:
            jobs=[manager.current]+[j for j in jobs if j["id"]!=manager.current["id"]]
        return response(dict(models=inventory(),jobs=jobs))

    @app.post("/workspace/validation",include_in_schema=False)
    async def start(request:Request):
        guard(request)
        try:
            models,suites=parse_selection(await request.json())
        except (ValueError,TypeError):
            raise HTTPException(400,"Choose valid models and checks.") from None
        return response(manager.start(models,suites),202)

    @app.post("/workspace/validation/{identifier}/cancel",include_in_schema=False)
    async def cancel(identifier:UUID,request:Request):
        guard(request)
        if not manager.current or manager.current["id"]!=str(identifier) or manager.current["status"]!="running":
            raise HTTPException(409,"This validation is no longer active.")
        manager.stop.set()
        return response({"stopping":True})

    @app.get("/workspace/validation/{identifier}",include_in_schema=False)
    async def report(identifier:UUID,request:Request):
        guard(request)
        path=manager.root/str(identifier)
        if not (path/"job.json").is_file():
            raise HTTPException(404,"Validation unavailable")
        job=read_json(path/"job.json")
        for i,step in enumerate(job["steps"]):
            if step["status"] in {"passed","failed"}:
                try:
                    step["result"]=await asyncio.to_thread(extract,path/str(i),step["suite"])
                except (OSError,ValueError,KeyError,ET.ParseError):
                    step["result"]={}
        return response(job)
    return manager

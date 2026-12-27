"""Same-origin local sign-in and operator-authorized private model imports."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from backend.core.auth import Role



def local_request(request):
    server = request.scope.get("server")
    if not server or not request.client or request.client.host != "127.0.0.1":
        return False
    host = request.headers.get("host")
    port = server[1]
    if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
        return False
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return False
    origin = request.headers.get("origin")
    return request.headers.get("x-evals-local") == "1" and (
        origin == "http://" + host or (request.method == "GET" and origin is None)
    )


def download(link, key, tenant):
    # Keep inference offline. Only this subprocess may resolve the repository.
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        "PATH","SYSTEMROOT","WINDIR","USERPROFILE","HOME","TEMP","TMP","LOCALAPPDATA","APPDATA",
        "HF_HUB_CACHE","EVALS_MODEL_REGISTRY_PATH","VIRTUAL_ENV","LANG","SYSTEMDRIVE",
    }}
    env.update(HF_HUB_DISABLE_TELEMETRY="1", HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
               HF_HUB_DISABLE_PROGRESS_BARS="1", HF_HUB_DISABLE_XET="1", PYTHONUTF8="1")
    for name in ("HF_HUB_CACHE", "EVALS_MODEL_REGISTRY_PATH"):
        if env.get(name):
            env[name] = str(Path(env[name]).resolve())
    child = subprocess.run(
        [sys.executable, "-m", "scripts.web_import"], cwd=Path(__file__).resolve().parents[2],
        input=json.dumps({"link":link,"key":key,"tenant":str(tenant)}), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf8", timeout=3600, check=True,
    )
    return json.loads(child.stdout.strip().splitlines()[-1])


ERRORS = {
    "access": "Check the link, read permission and gated-model access. GitHub needs published release assets.",
    "rate": "Provider rate limit reached. Retry later.",
    "storage": "The model cache could not be written. Check space and permissions.",
    "files": "Missing model.safetensors, tokenizer.json or config.json. GitHub needs individual release assets.",
    "unsupported": "Could not verify this checkpoint. Check its architecture, file format, size and revision.",
}


def mount_connections(app, authenticate, tokens, local_identity, refresh):
    jobs = {}
    tasks = set()
    operator_tenant = os.environ.get("EVALS_UI_IMPORT_TENANT")

    def permitted(auth):
        if local_identity:
            return (auth.tenant_id, auth.actor_id) == local_identity and auth.role == Role.DEVELOPER
        return bool(operator_tenant and operator_tenant == str(auth.tenant_id) and auth.role == Role.ADMIN)

    @app.get("/workspace/config", include_in_schema=False)
    async def config():
        return JSONResponse({"local": bool(local_identity)}, headers={"Cache-Control":"no-store"})

    @app.post("/workspace/local-session", include_in_schema=False)
    async def local_session(request: Request):
        if not local_identity or not local_request(request):
            raise HTTPException(403, "Local access requires the same loopback origin.")
        bearer = tokens.issue_actor_token(*local_identity, Role.DEVELOPER, ttl_seconds=3600)
        return JSONResponse({"token":bearer}, headers={"Cache-Control":"no-store"})

    async def run(job, link, key, tenant):
        try:
            result = await asyncio.to_thread(download, link, key, tenant)
            key = None
            if "error" in result:
                job.update(status="failed", message=ERRORS[result["error"]])
                return
            job.update(status="verifying")
            target = await asyncio.to_thread(refresh, result["target"], tenant)
            job.update(status="ready", target=target)
        except subprocess.TimeoutExpired:
            job.update(status="failed", message="Download timed out. Check the connection and retry.")
        except Exception:
            job.update(status="failed", message="Model import failed. Check dependencies, network and registry access.")

    @app.post("/workspace/imports", include_in_schema=False)
    async def start(request: Request):
        auth = authenticate(request)
        if not permitted(auth):
            raise HTTPException(403, "Only the configured model operator can add checkpoints.")
        if local_identity and not local_request(request):
            raise HTTPException(403, "Use the local workspace origin.")
        if not local_identity and request.url.scheme != "https":
            raise HTTPException(403, "HTTPS required.")
        if tasks:
            raise HTTPException(409, "Another import is in progress. Wait for it to finish.")
        if request.headers.get("content-type","").split(";")[0] != "application/json":
            raise HTTPException(415, "JSON required.")
        body = bytearray()
        async for block in request.stream():
            if len(body) + len(block) > 8192:
                raise HTTPException(413, "Repository details are too long.")
            body.extend(block)
        from scripts.web_import import parse_link
        try:
            data = json.loads(body)
            parse_link(data["link"])
            key = data["key"].strip()
            if not key or len(key) > 4096 or not key.isascii() or any(c.isspace() for c in key):
                raise ValueError()
        except (ValueError, TypeError, AttributeError, KeyError):
            raise HTTPException(400, "Enter a Hugging Face or GitHub repository link and a read token.") from None
        if tasks:
            raise HTTPException(409, "Another import is in progress.")
        if len(jobs) >= 25:
            del jobs[next(iter(jobs))]
        identifier = str(uuid4())
        job = {"status":"downloading"}
        jobs[identifier] = (auth.tenant_id, auth.actor_id, job)
        task = asyncio.create_task(run(job, data["link"], key, auth.tenant_id))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return JSONResponse({"id":identifier}, status_code=202, headers={"Cache-Control":"no-store"})

    @app.get("/workspace/imports/{identifier}", include_in_schema=False)
    async def progress(identifier: str, request: Request):
        auth = authenticate(request)
        item = jobs.get(identifier)
        if not permitted(auth) or not item or item[:2] != (auth.tenant_id, auth.actor_id):
            raise HTTPException(404, "Import not found. Refresh your model list.")
        return JSONResponse(item[2], headers={"Cache-Control":"no-store"})

    return permitted

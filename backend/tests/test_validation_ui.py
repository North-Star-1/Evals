"""Local route and report tests. No real inference subprocess is launched."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from backend.api.validation import Validation, command, extract, mount_validation, parse_selection, steps
from backend.core.auth import Role


@pytest.mark.parametrize("data", [
    {}, {"models":[],"suites":["worker"]}, {"models":["qwen","qwen"],"suites":["worker"]},
    {"models":["qwen"],"suites":["pytest","--help"]}, {"models":["../qwen"],"suites":["checks"]},
    {"models":["neutrino"],"suites":["worker"],"path":"elsewhere"},
])
def test_fixed_validation_inputs(data):
    with pytest.raises(ValueError):
        parse_selection(data)


def test_both_models_run_once_per_selected_suite(tmp_path):
    selection=parse_selection({"models":["neutrino","qwen"],"suites":["heldout","worker","sweep","checks","adapter"]})
    assert list(steps(*selection)) == [
        ("shared","protocol"),("shared","frontend"),("qwen","sweep"),("qwen","worker+heldout"),
        ("neutrino","sweep"),("neutrino","worker+heldout")]
    assert command("neutrino","worker+heldout",tmp_path)[-2:]==["--worker","--held-out"]
    assert command("qwen","sweep",tmp_path)[-1]=="--sweep"


def test_desktop_scope_and_cancel(tmp_path):
    async def exercise():
        app=FastAPI()
        owner=(uuid4(),uuid4())
        who=SimpleNamespace(tenant_id=owner[0],actor_id=owner[1],role=Role.DEVELOPER)
        manager=mount_validation(app,lambda request:who,owner,tmp_path)
        host="http://127.0.0.1:8000"
        transport=httpx.ASGITransport(app=app,client=("127.0.0.1",4100))
        route="/workspace/validation"
        payload={"models":["qwen"],"suites":["checks"]}
        async with httpx.AsyncClient(transport=transport,base_url=host) as client:
            assert (await client.get(route)).status_code==403
            client.headers["X-Evals-Local"]="1"
            assert (await client.post(route,json=payload)).status_code==403
            client.headers["origin"]=host
            who.actor_id=uuid4()
            assert (await client.get(route)).status_code==403
            who.actor_id=owner[1]
            def block(*args):
                manager.stop.wait(5)
                return "cancelled"
            with patch.object(manager,"launch",block):
                response=await client.post(route,json=payload)
                assert response.status_code==202
                job=route+"/"+response.json()["id"]
                assert (await client.post(route,json=payload)).status_code==409
                assert (await client.post(job+"/cancel",json={})).status_code==200
                await manager.shutdown()
                assert (await client.get(job)).json()["status"]=="cancelled"
                assert Validation(tmp_path).history()[0]["status"]=="cancelled"
    asyncio.run(exercise())


def test_worker_results_attach_the_right_prompt(tmp_path):
    root=tmp_path/"worker"
    root.mkdir()
    (root/"manifest.json").write_text(json.dumps({"holdout":[{"group_id":"a","prompt":"Example"}]}))
    (root/"semantic.csv").write_text("group,patched,random_control\na,0.3,-0.2\n")
    result=extract(tmp_path,"heldout")
    assert result["pairs"]==[{"group_id":"a","prompt":"Example","patched":0.3,"random_control":-0.2}]


def test_interrupted_stage_cannot_look_successful(tmp_path):
    folder=tmp_path/str(uuid4())
    folder.mkdir()
    (folder/"job.json").write_text(json.dumps(dict(id=folder.name,started="2026",status="running",
                                                steps=[dict(status="running"),dict(status="queued")])))
    job=Validation(tmp_path).history()[0]
    assert job["status"]=="interrupted"
    assert all(s["status"]=="interrupted" for s in job["steps"])

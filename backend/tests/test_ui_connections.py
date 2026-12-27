"""In-memory route tests. No socket, external provider, model or worker is used."""
import asyncio
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from backend.api.model_connections import mount_connections
from backend.core.auth import Role, TokenService
from scripts.web_import import parse_link, resolve

ORIGIN = "http://127.0.0.1:8000"
HEADERS = {"Origin": ORIGIN, "X-Evals-Local": "1", "Sec-Fetch-Site": "same-origin"}


def fixture(local=True):
    api = FastAPI()
    tokens = TokenService(signing_secret="only-a-temporary-unit-test-key")
    owner = uuid4(),uuid4()
    def authenticate(request):
        if not request.headers.get("Authorization"):
            raise HTTPException(401)
        return tokens.verify_token(request.headers["Authorization"].removeprefix("Bearer "))
    def refresh(target,tenant):
        assert tenant == owner[0]
        return target
    mount_connections(api,authenticate,tokens,owner if local else None,refresh)
    return api, tokens, owner


@pytest.mark.parametrize("url", [
    "http://github.com/a/b", "https://github.com.bad.invalid/a/b", "https://user@github.com/a/b",
    "https://huggingface.co/a/b?token=private", "https://github.com/a/b/../../config",
    "https://127.0.0.1:8000/a/b", "https://huggingface.co/a/b/tree/../x",
])
def test_only_exact_provider_hosts_and_repository_paths(url):
    with pytest.raises(ValueError):
        parse_link(url)


def test_revisions_and_release_tags():
    assert parse_link("https://github.com/lab/model/releases/tag/v2") == ("github","lab/model","v2")
    assert parse_link("https://huggingface.co/lab/model/tree/main") == ("hf","lab/model","main")
    with patch("huggingface_hub.HfApi") as provider:
        provider.return_value.model_info.return_value.sha = "a"*40
        spec = resolve("https://huggingface.co/lab/model", "test-token")
        assert spec.revision == "a"*40
        assert spec.target == "hf-lab-model-aaaaaaaaaaaa"


def test_local_sign_in_requires_launcher_loopback_browser_origin():
    async def check():
        for local, peer in [(True,"127.0.0.1"),(False,"127.0.0.1"),(True,"10.0.0.2")]:
            api, tokens, owner = fixture(local)
            mock = httpx.ASGITransport(app=api,client=(peer,12345))
            async with httpx.AsyncClient(transport=mock,base_url=ORIGIN) as browser:
                for bad in [{},{"Origin":"https://other.invalid"},{"Host":"other.invalid"},{"Sec-Fetch-Site":"cross-site"}]:
                    r = await browser.post("/workspace/local-session",headers={**HEADERS,**bad} if bad else {})
                    assert r.status_code == 403
                r = await browser.post("/workspace/local-session",headers=HEADERS)
                if local and peer == "127.0.0.1":
                    assert r.headers["cache-control"] == "no-store"
                    context = tokens.verify_token(r.json()["token"])
                    assert context.role == Role.DEVELOPER
                    assert (context.tenant_id,context.actor_id) == owner
                else:
                    assert r.status_code == 403
    asyncio.run(check())


def test_local_session_uses_the_bound_port():
    async def check():
        api, _, _ = fixture()
        transport = httpx.ASGITransport(app=api, client=("127.0.0.1", 4100))
        origin = "http://127.0.0.1:8100"
        async with httpx.AsyncClient(transport=transport, base_url=origin) as browser:
            route = "/workspace/local-session"
            wrong_port = {**HEADERS, "Host": "127.0.0.1:8000"}
            assert (await browser.post(route, headers=wrong_port)).status_code == 403
            assert (await browser.post(route, headers={**HEADERS, "Origin": origin})).status_code == 200

    asyncio.run(check())


def test_import_is_scoped_and_does_not_echo_credentials():
    async def check():
        api, tokens, owner = fixture()
        mock = httpx.ASGITransport(app=api,client=("127.0.0.1",12345))
        async with httpx.AsyncClient(transport=mock,base_url=ORIGIN) as browser:
            auth = {**HEADERS, "Authorization":"Bearer "+tokens.issue_actor_token(*owner,Role.DEVELOPER)}
            other = {**HEADERS, "Authorization":"Bearer "+tokens.issue_actor_token(owner[0],uuid4(),Role.DEVELOPER)}
            data = {"link":"https://huggingface.co/lab/model","key":"read-key-fixture"}
            url = "/workspace/imports"
            assert (await browser.post(url,headers=other,json=data)).status_code == 403
            assert (await browser.post(url,headers=auth,json={**data,"link":"https://bad.invalid/a/b"})).status_code == 400
            with patch("backend.api.model_connections.download", return_value={"target":"demo"}):
                response = await browser.post(url,headers=auth,json=data)
                assert response.status_code == 202
                job = url+"/"+response.json()["id"]
                assert (await browser.get(job,headers=other)).status_code == 404
                for _ in range(50):
                    r = await browser.get(job,headers=auth)
                    assert data["key"] not in r.text
                    if r.json()["status"] == "ready":
                        break
                    await asyncio.sleep(.01)
                assert r.json() == {"status":"ready","target":"demo"}
    asyncio.run(check())

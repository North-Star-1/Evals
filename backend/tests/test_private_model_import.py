"""Offline tests for the operator-only importer. No HTTP server or model inference."""
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from scripts import private_models as models


PIN = "a" * 40
ARGS = Namespace(repo="lab/private", revision=PIN, tag="v1", target="lab-1")
FILES = ["config.json", "tokenizer.json", "model.safetensors"]


@pytest.mark.parametrize("repo,revision,target", [
    ("../repo", PIN, "lab"), ("lab/private", "main", "lab"),
    ("lab/private", PIN, "gray-box"), ("https://example.org/a", PIN, "test"),
])
def test_reject_invalid_sources(repo,revision,target):
    with pytest.raises(ValueError):
        models.validate_source(repo,revision,target)


def test_inventory():
    files = {name:10 for name in FILES}
    assert models.inventory({**files, "model.py":2, "README.md":1}) == files
    for invalid in [{}, {**files,"model.safetensors":models.MAX_BYTES}, {**files,"tokenizer.json":None}]:
        with pytest.raises(ValueError):
            models.inventory(invalid)


def test_hub_pins_and_ignores_code(tmp_path):
    model = SimpleNamespace(sha=PIN, siblings=[SimpleNamespace(rfilename=n,size=1) for n in FILES+["model.py"]])
    def fake_download(repo, name, **options):
        assert repo == ARGS.repo and options["revision"] == PIN
        assert options["token"] == "private"
        src = Path(options["cache_dir"]) / name
        src.write_bytes(b"x")
        return str(src)
    with patch("huggingface_hub.HfApi") as api, patch("huggingface_hub.hf_hub_download", fake_download):
        api.return_value.model_info.return_value = model
        models.stage_hub(tmp_path,ARGS,"private")
        assert sorted(x.name for x in tmp_path.iterdir()) == sorted(FILES)
        model.sha = "b" * 40
        with pytest.raises(ValueError,match="pin"):
            models.stage_hub(tmp_path,ARGS,"private")


def test_github_token_stays_on_origin(tmp_path):
    def dispatch(req):
        if req.url.host == "release-assets.githubusercontent.com":
            assert "Authorization" not in req.headers
            return httpx.Response(200,content=b"X")
        assert req.url.host == "api.github.com"
        assert req.headers["Authorization"] == "Bearer private"
        if "/commits/" in req.url.path:
            return httpx.Response(200,json={"sha":PIN})
        if "/releases/tags/" in req.url.path:
            return httpx.Response(200,json={"assets":[dict(name=n,size=1,id=i) for i,n in enumerate(FILES)]})
        return httpx.Response(302,headers={"Location":"https://release-assets.githubusercontent.com/sample"})
    client = httpx.Client(transport=httpx.MockTransport(dispatch))
    with patch.object(models.httpx,"Client",return_value=client):
        models.stage_github(tmp_path,ARGS,"private")
    assert all((tmp_path/n).read_bytes()==b"X" for n in FILES)

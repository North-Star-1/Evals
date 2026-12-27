"""Isolated, short-lived downloader. The provider credential arrives only on stdin."""
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx

from scripts.private_models import register, validate_source


def parse_link(link):
    if not isinstance(link, str) or len(link) > 350:
        raise ValueError("Invalid link")
    url = urlsplit(link.strip().rstrip("/"))
    if url.scheme != "https" or url.netloc not in {"huggingface.co", "github.com"} or url.query or url.fragment:
        raise ValueError("Use the HTTPS repository link without query parameters.")
    parts = url.path.lstrip("/").split("/")
    if len(parts) < 2:
        raise ValueError("Missing repository name")
    repo = "/".join(parts[:2]).removesuffix(".git")
    validate_source(repo, "a"*40, "check")
    source = "hf" if url.netloc == "huggingface.co" else "github"
    extra = parts[2:]
    if extra:
        prefix = ["tree"] if source == "hf" else ["releases", "tag"]
        if extra[:-1] != prefix or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}", extra[-1]):
            raise ValueError("Use a repository root, Hub tree or GitHub release link.")
    return source, repo, extra[-1] if extra else None


def resolve(link, token):
    source, repo, ref = parse_link(link)
    tag = None
    if source == "hf":
        from huggingface_hub import HfApi
        info = HfApi(endpoint="https://huggingface.co", token=token).model_info(
            repo, revision=ref or "main", timeout=30)
        revision = info.sha
    else:
        base = "https://api.github.com/repos/" + repo
        with httpx.Client(headers={"Authorization": "Bearer " + token}, timeout=30,
                          trust_env=False, follow_redirects=False) as client:
            tag = ref or client.get(base + "/releases/latest").raise_for_status().json()["tag_name"]
            if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}", tag):
                raise ValueError("Invalid release tag")
            revision = client.get(base + "/commits/" + quote(tag, safe="")).raise_for_status().json()["sha"]
    slug = re.sub("[^A-Za-z0-9_-]", "-", repo)[:37]
    target = f"{source}-{slug}-{revision[:12]}"
    validate_source(repo, revision, target)
    return SimpleNamespace(source=source, repo=repo, tag=tag, revision=revision, target=target)


def import_one(payload):
    args = resolve(payload["link"], payload["key"])
    registry = Path(os.environ["EVALS_MODEL_REGISTRY_PATH"])
    cache = Path(os.environ["HF_HUB_CACHE"])
    tenant = UUID(payload["tenant"])
    from backend.core.model_registry import read_approved_checkpoints
    for entry in read_approved_checkpoints(str(registry)):
        if entry.tenant_id == tenant and entry.model_id == args.repo and entry.revision == args.revision:
            return entry.target_id
    register(args, cache, registry, tenant, token=payload["key"])
    return args.target


def main():
    # Do not forward upstream exceptions. They can contain signed URLs or private identifiers.
    try:
        target = import_one(json.load(sys.stdin))
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in {401,403,404}:
            code = "access"
        elif status == 429:
            code = "rate"
        elif isinstance(exc, OSError):
            code = "storage"
        elif isinstance(exc, ValueError) and str(exc).startswith("Missing required files"):
            code = "files"
        else:
            code = "unsupported"
        print(json.dumps({"error":code}))
        return
    print(json.dumps({"target":target}))


if __name__ == "__main__":
    main()

"""Operator-only staging of pinned, single-file safetensors checkpoints."""
import argparse
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import quote, urlsplit

import httpx

from backend.core.model_registry import (
    ApprovedCheckpoint, _CHECKPOINT_FILES, _REQUIRED_FILES, file_digest,
    read_approved_checkpoints, resolve_approved_checkpoint,
)

MAX_BYTES = 8 * 1024**3


def validate_source(repo, revision, target):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", repo):
        raise ValueError("Supply owner/repository, not a URL or a filesystem path.")
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("Supply the complete 40-character lowercase commit SHA.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", target) or target in {"gray-box","gpt2","qwen-reference"}:
        raise ValueError("Choose a unique target name using letters, numbers, underscores or dashes.")


def inventory(sizes):
    missing = _REQUIRED_FILES - sizes.keys()
    if missing:
        raise ValueError("Missing required files: " + ", ".join(sorted(missing)))
    selected = {name: sizes[name] for name in sorted(_CHECKPOINT_FILES & sizes.keys())}
    if any(type(size) is not int or size <= 0 for size in selected.values()) or sum(selected.values()) > MAX_BYTES:
        raise ValueError("Unknown, empty or oversized checkpoint (8 GiB staging limit).")
    return selected


def stage_hub(folder, args, token):
    from huggingface_hub import HfApi, hf_hub_download
    endpoint = "https://huggingface.co"
    info = HfApi(endpoint=endpoint, token=token).model_info(
        args.repo, revision=args.revision, files_metadata=True
    )
    if info.sha != args.revision:
        raise ValueError("Hub revision differs from the pin.")
    sizes = inventory({item.rfilename: item.size for item in info.siblings})
    with tempfile.TemporaryDirectory(dir=folder.parent) as scratch:
        for name, size in sizes.items():
            src = hf_hub_download(args.repo, name, revision=args.revision, endpoint=endpoint,
                                  cache_dir=scratch, token=token)
            if Path(src).stat().st_size != size:
                raise ValueError("Incomplete Hub asset.")
            shutil.copyfile(src, folder / name)


def stage_github(folder, args, token):
    # Release assets can hold full weights. Never execute code or unpack archives.
    base = "https://api.github.com/repos/" + args.repo
    tag = quote(args.tag, safe="")
    auth = {"Authorization": "Bearer " + token}
    with httpx.Client(timeout=90, trust_env=False, follow_redirects=False) as client:
        def metadata(path):
            return client.get(base + path, headers=auth).raise_for_status().json()

        if metadata("/commits/" + tag)["sha"] != args.revision:
            raise ValueError("Release tag does not resolve to the requested commit.")
        release = metadata("/releases/tags/" + tag)
        assets = {a["name"]: a for a in release["assets"]}
        sizes = inventory({name: item["size"] for name, item in assets.items()})
        for name, size in sizes.items():
            asset = assets[name]
            url = base + "/releases/assets/" + str(int(asset["id"]))
            headers = {**auth, "Accept": "application/octet-stream"}
            for _ in range(3):
                with client.stream("GET", url, headers=headers) as response:
                    if response.is_redirect:
                        url = response.headers["location"]
                        dest = urlsplit(url)
                        if dest.scheme != "https" or not (dest.hostname or "").endswith(".githubusercontent.com"):
                            raise ValueError("Unexpected release download destination.")
                        headers = {}  # Never forward the GitHub token to the asset host.
                        continue
                    response.raise_for_status()
                    total = 0
                    with (folder / name).open("xb") as out:
                        for block in response.iter_bytes():
                            total += len(block)
                            if total > size:
                                raise ValueError("Unexpected asset size.")
                            out.write(block)
                    if total != size or (asset.get("digest") and file_digest(folder / name) != asset["digest"]):
                        raise ValueError("Incomplete or changed release asset.")
                    break
            else:
                raise ValueError("Too many release redirects.")


def register(args, cache, registry, tenant, *, token=None):
    from backend.core.forensics_adapter import TransformerForensicsAdapter
    from safetensors import safe_open
    validate_source(args.repo, args.revision, args.target)
    if args.source == "github" and (not args.tag or not re.fullmatch(r"[\w.-]+",args.tag) or args.tag in {".",".."}):
        raise ValueError("GitHub requires a simple release tag.")
    entries = read_approved_checkpoints(str(registry))
    if any(item.target_id == args.target for item in entries):
        raise ValueError("This target name already exists.")
    root = cache.resolve()
    dest = root / ("models--" + args.repo.replace("/", "--")) / "snapshots" / args.revision
    if not dest.resolve().is_relative_to(root) or dest.exists():
        raise ValueError("Snapshot path already exists or is outside the cache. Existing files were left intact.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        stage = Path(scratch)
        folder = stage / dest.relative_to(root)
        folder.mkdir(parents=True)
        if token is None:
            token = getpass.getpass("Repository read token (hidden): ").strip()
        if not token:
            raise ValueError("A read token is required.")
        if args.source == "hf":
            stage_hub(folder, args, token)
        else:
            stage_github(folder, args, token)
        with safe_open(str(folder / "model.safetensors"), framework="pt", device="cpu") as tensors:
            if not tensors.keys():
                raise ValueError("No tensor entries in model.safetensors.")
        entry = ApprovedCheckpoint(
            tenant_id=tenant, target_id=args.target, model_id=args.repo,
            revision=args.revision, tokenizer_revision=args.revision,
            rights=frozenset({"observe", "instrument", "intervene"}),
            operations=frozenset({"behavioral", "capture", "intervention"}),
            files={f.name:file_digest(f) for f in folder.iterdir()},
        )
        _, profile = resolve_approved_checkpoint(entry, stage, TransformerForensicsAdapter.adapter_version)
        if read_approved_checkpoints(str(registry)) != entries:
            raise ValueError("Registry changed while downloading. Retry with services stopped.")
        payload = json.loads(registry.read_text(encoding="utf8"))
        payload.append(entry.model_dump(mode="json"))
        with tempfile.NamedTemporaryFile("w",dir=registry.parent,delete=False,encoding="utf8") as output:
            json.dump(payload, output, indent=2)
            pending = Path(output.name)
        try:
            read_approved_checkpoints(str(pending))
            folder.rename(dest)
            try:
                os.replace(pending, registry)
            except OSError:
                dest.rename(folder)
                raise
        finally:
            pending.unlink(missing_ok=True)
    return profile


def main():
    from scripts.setup_review_env import REVIEW_TENANT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=["hf","github"])
    parser.add_argument("repo")
    parser.add_argument("revision")
    parser.add_argument("target")
    parser.add_argument("--tag")
    args = parser.parse_args()
    registry = Path("data/review-env/model_registry.json")
    if not registry.exists():
        parser.error("Run preview.py setup --empty or preview.py setup first.")
    cache = Path(os.environ.get("HF_HUB_CACHE") or "data/m3-hf-cache").resolve()
    try:
        profile = register(args, cache, registry, REVIEW_TENANT)
        print("Registered", args.target, profile["architecture"]["family"], "for local review. Runtime testing is still required.")
    except (ValueError, OSError, RuntimeError, httpx.HTTPError, KeyError) as exc:
        # HTTP exceptions may contain provider URLs with signed query parameters.
        if type(exc) is ValueError and str(exc).startswith(("Supply ", "Missing required", "Choose ", "This target", "Snapshot path", "GitHub requires", "Release tag")):
            parser.error(str(exc))
        parser.error("Import failed. Check access, pin, asset inventory, disk space and architecture. No new target was approved.")


if __name__ == "__main__":
    main()

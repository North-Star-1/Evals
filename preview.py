"""Local EVALS commands. Importing this module does not launch anything."""
import argparse
import getpass
import json
import os
from pathlib import Path
import secrets

ROOT = Path(__file__).resolve().parent
REVIEW = ROOT / "data" / "review-env"


def configure():
    os.chdir(ROOT)
    cache = Path(os.environ.get("HF_HUB_CACHE") or ROOT / "data" / "m3-hf-cache").resolve()
    os.environ.update(
        HF_HUB_CACHE=str(cache), HF_HUB_OFFLINE="1",
        EVALS_DB_PATH=str(REVIEW / "evals_review.db"),
        EVALS_MODEL_REGISTRY_PATH=str(REVIEW / "model_registry.json"),
        EVALS_INVESTIGATION_WORKER="external",
        EVALS_INVESTIGATION_ARTIFACT_STORE="sqlite",
    )
    return cache


def setup(cache, empty):
    from backend.core.model_registry import (
        ApprovedCheckpoint, _CHECKPOINT_FILES, file_digest, read_approved_checkpoints,
        resolve_approved_checkpoint,
    )
    from backend.core.forensics_adapter import TransformerForensicsAdapter
    from scripts.setup_review_env import CHECKPOINTS, REVIEW_TENANT

    REVIEW.mkdir(parents=True, exist_ok=True)
    registry = REVIEW / "model_registry.json"
    if registry.exists():
        print("Existing registry retained:", len(read_approved_checkpoints(str(registry))), "target(s).")
    else:
        entries = []
        if not empty:
            target, model, revision = next(x for x in CHECKPOINTS if x[0] == "qwen-reference")
            location = cache / ("models--" + model.replace("/", "--")) / "snapshots" / revision
            if not location.is_dir():
                raise SystemExit("Qwen snapshot missing. Set HF_HUB_CACHE or use setup --empty to import another checkpoint.")
            files = {name: file_digest(location / name) for name in _CHECKPOINT_FILES if (location / name).is_file()}
            target_entry = ApprovedCheckpoint(
                target_id=target, tenant_id=REVIEW_TENANT, model_id=model, revision=revision,
                tokenizer_revision=revision, rights=frozenset({"observe", "instrument", "intervene"}),
                operations=frozenset({"behavioral", "capture", "intervention"}), files=files,
            )
            resolve_approved_checkpoint(target_entry, cache, TransformerForensicsAdapter.adapter_version)
            entries.append(target_entry.model_dump(mode="json"))
        with registry.open("x", encoding="utf8") as handle:
            json.dump(entries, handle, indent=2)
        print("Created local registry:", len(entries), "target(s).")
    key = REVIEW / "local.key"
    if not key.exists():
        with key.open("x", encoding="ascii") as handle:
            handle.write(secrets.token_urlsafe(48))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["setup", "api", "worker", "token", "desktop"])
    parser.add_argument("--empty", action="store_true", help="Initialize without a reference checkpoint")
    parser.add_argument("--role", choices=["author", "reviewer"], default="author")
    parser.add_argument("--hosted", action="store_true", help="Prompt for an approved chat API endpoint and key")
    parser.add_argument("--require-token", action="store_true", help="Disable automatic local developer sign-in")
    parser.add_argument("--port", type=int, default=8000, help="Local API and desktop port")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")
    cache = configure()
    if args.command == "setup":
        setup(cache, args.empty)
        return
    if args.command == "desktop":
        from scripts.setup_review_env import CHECKPOINTS
        ready = any(
            (cache / ("models--" + model.replace("/", "--")) / "snapshots" / sha / "model.safetensors").is_file()
            for target,model,sha in CHECKPOINTS if target == "qwen-reference"
        )
        setup(cache, not ready or args.empty)
    if not all((REVIEW / name).is_file() for name in ("local.key", "model_registry.json")):
        raise SystemExit("Run preview.py setup first.")
    os.environ["EVALS_TOKEN_SIGNING_SECRET"] = (REVIEW / "local.key").read_text(encoding="ascii").strip()
    from scripts.setup_review_env import REVIEW_TENANT, AUTHOR_ACTOR, REVIEWER_ACTOR
    if args.command == "token":
        from backend.core.auth import Role, TokenService
        actor, role = ((AUTHOR_ACTOR, Role.DEVELOPER) if args.role == "author"
                       else (REVIEWER_ACTOR, Role.REVIEWER))
        print(TokenService().issue_actor_token(REVIEW_TENANT, actor, role, ttl_seconds=3600))
        return
    if args.hosted:
        from backend.core.gray_box import GrayBoxConfiguration
        base = input("Trusted HTTPS base URL, including /v1 where required (no /chat/completions): ").strip()
        model = input("Provider model ID: ").strip()
        revision = input("Expected provider revision (blank if unknown): ").strip()
        key = getpass.getpass("Provider key (hidden): ").strip()
        if not model or not key:
            raise SystemExit("Model ID and provider key are required.")
        GrayBoxConfiguration(base, model, key, revision)
        os.environ.update(EVALS_GRAY_BOX_BASE_URL=base, EVALS_GRAY_BOX_MODEL=model,
                          EVALS_GRAY_BOX_REVISION=revision, EVALS_GRAY_BOX_API_KEY=key,
                          EVALS_GRAY_BOX_TENANT_ID=str(REVIEW_TENANT))
    if args.command == "worker":
        from backend.core.investigation_worker import main as run_worker
        run_worker()
    else:
        import uvicorn
        if not Path("node_modules/yaml/browser/index.js").is_file():
            raise SystemExit("Run npm ci from the project root first.")
        from backend.api.app import get_app
        identity = None if args.require_token else (REVIEW_TENANT, AUTHOR_ACTOR)
        if identity:
            print("Local developer access enabled for this computer. Do not tunnel or proxy this port.")
        config = uvicorn.Config(get_app(local_identity=identity), host="127.0.0.1", port=args.port, proxy_headers=False)
        if args.command != "desktop":
            uvicorn.Server(config).run()
            return

        import subprocess
        import sys
        import webbrowser

        class DesktopServer(uvicorn.Server):
            worker = None

            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    self.worker = subprocess.Popen([sys.executable, str(ROOT / "preview.py"), "worker"])
                    webbrowser.open(f"http://127.0.0.1:{args.port}/app/")

            async def on_tick(self, counter):
                if self.worker is not None and self.worker.poll() is not None:
                    print("Investigation worker exited. Restart the launcher after checking the error above.")
                    return True
                return await super().on_tick(counter)

        server = DesktopServer(config)
        try:
            server.run()
        finally:
            if server.worker is not None and server.worker.poll() is None:
                server.worker.terminate()
                server.worker.wait()


if __name__ == "__main__":
    main()

"""Portable investigation bundle export and offline integrity verification."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import hmac
from io import BytesIO
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Any
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

import yaml

from backend.core.evidence import _canonical_json_bytes
from backend.core.investigation_redaction import redact_investigation


_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + sha256(data).hexdigest()


def sign_bundle_manifest(manifest: dict, signing_secret: str) -> str:
    """Compute an HMAC-SHA256 signature over canonical manifest JSON (excluding signature)."""
    if not signing_secret or len(signing_secret) < 16:
        raise ValueError("Bundle signing secret must be at least 16 characters")
    unsigned = {key: value for key, value in manifest.items() if key != "signature"}
    digest = hmac.new(signing_secret.encode("utf-8"), _canonical_json_bytes(unsigned), sha256).hexdigest()
    return f"hmac-sha256:{digest}"


def verify_manifest_signature(manifest: dict, signing_secret: str) -> bool:
    """Verify HMAC-SHA256 signature of a bundle manifest in constant time."""
    provided = manifest.get("signature")
    if not isinstance(provided, str) or not provided.startswith("hmac-sha256:"):
        return False
    expected = sign_bundle_manifest(manifest, signing_secret)
    return hmac.compare_digest(expected, provided)


BUNDLE_SCHEMA = "evals-bundle-v2"


def build_investigation_bundle(record, run, *, assessment, trace, evidence, omissions, replay_reasons, reviews=None):
    """Build one canonical manifest and its payload files for either representation."""
    files = {}

    def add_json(name, value):
        files[name] = _canonical_json_bytes(redact_investigation(value))

    target = (run or record).get("target", {})
    observed = sorted({row["observed_revision"] for row in (
        (run or {}).get("observations", []) + assessment.get("measurements", [])
    ) if row.get("observed_revision")})
    model = {
        "target_id": target.get("target_id", record.get("target_id")), "model_id": target.get("model_id"),
        "requested_revision": target.get("requested_revision"), "observed_revisions": observed,
        "observed_revision": observed[0] if len(observed) == 1 else None, "access_mode": target.get("access_mode"),
    }
    add_json("model_identity.json", model)
    add_json("investigation.json", {key: record.get(key) for key in ("id", "project_id", "question", "created_at")})
    profile = {}
    plan_digest = None
    if run:
        plan = {key: value for key, value in run["plan"].items() if not key.startswith("_")}
        add_json("plan.json", plan)
        plan_digest = _sha256_bytes(files["plan.json"])
        profile = {key: plan.get(key) for key in (
            "adapter_version", "tokenizer_version", "model_config_version", "generation_settings",
        )}
        for key in ("device", "dtype", "dependency_versions", "runtime_fingerprint"):
            profile[key] = (run.get("execution") or {}).get(key)
        add_json("run.json", {key: run.get(key) for key in (
            "run_id", "plan_version", "status", "outcome", "operation", "source_run_id", "created_at",
            "observations", "pairs", "execution", "attempts", "benchmark", "benchmark_result", "resource_estimate",
            "diagnostic",
            "validation_result",
        )})
        if trace is not None:
            add_json("trace.json", trace)
        if reviews:
            add_json("findings.json", reviews)
        for entry, content in evidence:
            if content is not None:
                path = f"artifacts/{entry['id']}.json"
                if not _SAFE_ID.fullmatch(entry["id"]):
                    raise ValueError("Invalid artifact ID in bundle source")
                files[path] = _canonical_json_bytes(redact_investigation(json.loads(content)))
                entry["path"] = path
        add_json("artifact_manifests.json", [entry for entry, _ in evidence])
    manifest = redact_investigation({
        "schema_version": BUNDLE_SCHEMA, "investigation_id": record["id"],
        "run_id": run["run_id"] if run else None, "plan_version": run["plan_version"] if run else None,
        "status": "complete" if run and not omissions else "incomplete",
        "plan_digest": plan_digest, "protected_plan_digest": run["plan"].get("_private_inputs_digest") if run else None,
        "model": model, "profile": profile, "evidence_level": assessment["level"], "evidence_assessment": assessment,
        "files": {path: {"size_bytes": len(raw), "sha256": _sha256_bytes(raw)} for path, raw in sorted(files.items())},
        "omissions": omissions, "replay": {"eligible": not replay_reasons, "reasons": replay_reasons},
    })
    return manifest, files


def bundle_archive(manifest: dict, files: dict[str, bytes], *, signing_secret: str | None = None) -> bytes:
    payload = dict(manifest)
    if signing_secret:
        payload["signature"] = sign_bundle_manifest(payload, signing_secret)
    stream = BytesIO()
    with ZipFile(stream, mode="w", compression=ZIP_DEFLATED) as archive:
        for name, raw in sorted(files.items()):
            archive.writestr(name, raw)
        archive.writestr("manifest.json", _canonical_json_bytes(payload))
    return stream.getvalue()


def verify_bundle_archive(
    source,
    *,
    expected_manifest_digest: str | None = None,
    signing_secret: str | None = None,
) -> dict:
    """Verify a saved ZIP without extracting files or executing archive contents."""
    try:
        with ZipFile(source) as archive:
            entries = archive.infolist()
            names = set()
            for entry in entries:
                name = entry.filename
                parts = name.split("/")
                if (entry.is_dir() or "\\" in name or PurePosixPath(name).is_absolute() or PureWindowsPath(name).drive
                        or any(part in {"", ".", ".."} or ":" in part for part in parts)
                        or name.casefold() in names or entry.orig_filename != name):
                    raise ValueError("Unsafe or duplicate ZIP path")
                names.add(name.casefold())
            actual = {entry.filename: entry for entry in entries}
            manifest_entry = actual.pop("manifest.json", None)
            if manifest_entry is None or manifest_entry.file_size > 1_048_576:
                raise ValueError("Bundle manifest is missing or exceeds its size limit")
            raw = archive.read(manifest_entry)
            if expected_manifest_digest and _sha256_bytes(raw) != expected_manifest_digest:
                raise ValueError("Bundle manifest digest mismatch")
            manifest = json.loads(raw)
            if not isinstance(manifest, dict) or manifest.get("schema_version") != BUNDLE_SCHEMA:
                raise ValueError("Unknown bundle schema")
            files = manifest.get("files")
            if not isinstance(files, dict) or files.keys() != actual.keys() or {"model_identity.json", "investigation.json"} - files.keys():
                raise ValueError("Bundle contents do not match the manifest")
            if manifest.get("run_id") and {"plan.json", "run.json", "artifact_manifests.json"} - files.keys():
                raise ValueError("Bundle is missing required run evidence files")
            for name, entry in actual.items():
                metadata = files[name]
                if not isinstance(metadata, dict) or metadata.get("size_bytes") != entry.file_size:
                    raise ValueError(f"Bundle file length mismatch: {name}")
                digest = sha256()
                with archive.open(entry) as content:
                    for chunk in iter(lambda: content.read(65536), b""):
                        digest.update(chunk)
                if "sha256:" + digest.hexdigest() != metadata.get("sha256"):
                    raise ValueError(f"Bundle file digest mismatch: {name}")
            if manifest.get("run_id") and manifest.get("plan_digest") != files["plan.json"].get("sha256"):
                raise ValueError("Bundle plan digest mismatch")
            if signing_secret is not None and not verify_manifest_signature(manifest, signing_secret):
                raise ValueError("Bundle manifest signature invalid or missing")
            return manifest
    except (BadZipFile, UnicodeError, json.JSONDecodeError, RuntimeError) as exc:
        raise ValueError("Invalid investigation bundle ZIP") from exc


def export_reproducibility_bundle(
    output_root: str | Path,
    *,
    investigation_id: str,
    model_identity: dict[str, Any],
    experiment_plan: dict[str, Any],
    traces: list[dict[str, Any]] | None = None,
    interventions: list[dict[str, Any]] | None = None,
    evidence_digests: dict[str, str] | None = None,
    regression_tests: dict[str, str] | None = None,
    evidence_level: str = "L3",
) -> Path:
    """Export a self-contained investigation-<id>/ reproducibility bundle."""
    if not _SAFE_ID.fullmatch(investigation_id):
        raise ValueError("Invalid investigation_id for bundle export")

    root = Path(output_root).resolve()
    bundle_dir = (root / f"investigation-{investigation_id}").resolve()
    if not str(bundle_dir).startswith(str(root)):
        raise ValueError("Unsafe bundle output path")

    (bundle_dir / "traces").mkdir(parents=True, exist_ok=True)
    (bundle_dir / "interventions").mkdir(parents=True, exist_ok=True)
    (bundle_dir / "regression_tests").mkdir(parents=True, exist_ok=True)

    written_files: dict[str, str] = {}

    def _write_text(rel_path: str, content: str) -> None:
        target = (bundle_dir / rel_path).resolve()
        if not str(target).startswith(str(bundle_dir)):
            raise ValueError(f"Unsafe relative path: {rel_path}")
        raw = content.encode("utf-8")
        target.write_bytes(raw)
        written_files[rel_path] = _sha256_bytes(raw)

    _write_text("model_identity.json", json.dumps(model_identity, indent=2, sort_keys=True))
    _write_text("experiment_plan.yaml", yaml.safe_dump(experiment_plan, sort_keys=True))
    _write_text("evidence_digests.json", json.dumps(evidence_digests or {}, indent=2, sort_keys=True))

    for idx, trace in enumerate(traces or []):
        _write_text(f"traces/trace_{idx:03d}.json", json.dumps(trace, indent=2, sort_keys=True))

    for idx, intervention in enumerate(interventions or []):
        _write_text(
            f"interventions/intervention_{idx:03d}.json",
            json.dumps(intervention, indent=2, sort_keys=True),
        )

    for name, source in (regression_tests or {}).items():
        if not _SAFE_ID.fullmatch(name.removesuffix(".py")):
            raise ValueError(f"Invalid regression test filename: {name}")
        filename = name if name.endswith(".py") else f"{name}.py"
        _write_text(f"regression_tests/{filename}", source)

    repro_script = (
        '"""Auto-generated EVALS reproduction script."""\n'
        "import json\n"
        "from pathlib import Path\n"
        "import yaml\n\n"
        "BUNDLE = Path(__file__).resolve().parent\n"
        'plan = yaml.safe_load((BUNDLE / "experiment_plan.yaml").read_text(encoding="utf-8"))\n'
        'identity = json.loads((BUNDLE / "model_identity.json").read_text(encoding="utf-8"))\n'
        'print("Loaded investigation bundle for:", identity.get("model_id"), identity.get("revision"))\n'
    )
    _write_text("reproduction.py", repro_script)

    manifest = {
        "schema_version": "evals-bundle-v1",
        "investigation_id": investigation_id,
        "evidence_level": evidence_level,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "files": written_files,
    }
    (bundle_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return bundle_dir


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Verify an EVALS investigation ZIP without extracting it.")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--manifest-digest", help="Trusted SHA-256 from the authorized export response")
    args = parser.parse_args()
    try:
        verified = verify_bundle_archive(args.archive, expected_manifest_digest=args.manifest_digest)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Bundle verification failed: {exc}\n")
    print(json.dumps(verified, indent=2, sort_keys=True))

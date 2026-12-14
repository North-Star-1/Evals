"""Portable reproducibility bundle exporter (v0.5)."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

import yaml


_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + sha256(data).hexdigest()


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

"""Optional local hardware tests. Explicit model requests must pass or fail, never skip."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("family", ["qwen", "neutrino"])
def test_adapter_matches_independent_torch(family, tmp_path):
    enabled = os.environ.get("EVALS_LIVE_PARITY", "")
    if enabled not in {"", "qwen", "neutrino", "both"}:
        pytest.fail("EVALS_LIVE_PARITY must be qwen, neutrino or both")
    if enabled not in {family, "both"}:
        pytest.skip("Opt in with EVALS_LIVE_PARITY")
    root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    python = sys.executable
    if family == "neutrino":
        python = env.get("NEUTRINO_PYTHON", str(Path.home() / "miniconda3/envs/torch-gpu/python.exe"))
        native = Path(env.get("EVALS_NEUTRINO_HOME") or root.parent / "neutrino-live")
        env["PYTHONPATH"] = os.pathsep.join(map(str, [native / "vendor", native / "gpu-deps", root]))
    output = tmp_path / (family + ".jsonl")
    subprocess.run([python, "-B", "-m", "scripts.check_torch_parity", family, "--output", str(output)],
                   check=True, cwd=root, env=env)
    records = [json.loads(line) for line in output.read_text(encoding="utf8").splitlines()]
    assert records[-1] == {"event": "complete", "arms": 13, "passed": True}
    assert {r["name"] for r in records if r["event"] == "arm"} == {
        "changed", "clean", "sham", "self_patch", "patched", "reverse_patch", "zero_ablation",
        "unrelated_donor", "random_control", "wrong_donor_position", "unchanged_prefix",
        "output_state_restoration", "post_cleanup",
    }
    assert all(not r["mismatch"] for r in records if r["event"] == "arm")

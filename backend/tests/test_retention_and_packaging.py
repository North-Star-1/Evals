"""Part 20 retention and installed-distribution acceptance contracts.

Packaging checks require the future EVALS distribution to be installed in the
test interpreter. They currently fail while installable metadata is missing.
"""
from datetime import datetime, timedelta, timezone
from importlib.metadata import entry_points
from pathlib import Path
import subprocess
import sys
import sysconfig
import os
from uuid import uuid4

import pytest

from backend.core.evidence import ArtifactNotFoundError, ArtifactStore
from backend.core.simulator import TenantIsolationError


@pytest.mark.parametrize("elapsed", [timedelta(days=30) - timedelta(microseconds=1), timedelta(days=30), timedelta(days=31)])
def test_artifact_read_enforces_exact_thirty_day_retention(monkeypatch, elapsed):
    import backend.core.evidence as module
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return start
    monkeypatch.setattr(module, "datetime", Clock)
    store, tenant = ArtifactStore(), uuid4()
    stored = store.put_artifact(tenant, "synthetic/trace.json", {"value": "synthetic"})
    assert stored.retention_days == 30
    monkeypatch.setattr(Clock, "now", classmethod(lambda cls, tz=None: start + elapsed))
    if elapsed < timedelta(days=30):
        assert store.get_artifact(tenant, stored.ref) == {"value": "synthetic"}
    else:
        with pytest.raises(ArtifactNotFoundError):
            store.get_artifact(tenant, stored.ref)


def test_expiry_sweep_removes_expired_payloads_and_preserves_recent_artifacts(monkeypatch):
    import backend.core.evidence as module
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return start
    monkeypatch.setattr(module, "datetime", Clock)
    tenant, store = uuid4(), ArtifactStore()
    expired = store.put_artifact(tenant, "old/trace.json", {"value": "expired"})
    monkeypatch.setattr(Clock, "now", classmethod(lambda cls, tz=None: start + timedelta(days=29)))
    recent = store.put_artifact(tenant, "new/trace.json", {"value": "recent"})
    # Proposed public maintenance operation; no internal dict mutation in the test.
    store.purge_expired(now=start + timedelta(days=30))
    with pytest.raises(ArtifactNotFoundError):
        store.get_artifact(tenant, expired.ref)
    assert store.get_artifact(tenant, recent.ref) == {"value": "recent"}


def test_retention_does_not_weaken_tenant_access():
    store, tenant = ArtifactStore(), uuid4()
    artifact = store.put_artifact(tenant, "synthetic/trace.json", {"value": "synthetic"})
    with pytest.raises(TenantIsolationError):
        store.get_artifact(uuid4(), artifact.ref)


def test_cli_module_help_remains_runnable_from_checkout():
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-m", "backend.cli.main", "--help"], cwd=root,
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert all(command in result.stdout for command in ["init", "validate", "run", "replay", "gate"])


def test_installed_distribution_exposes_cli_and_local_simulator(tmp_path):
    commands = list(entry_points(group="console_scripts", name="evals"))
    assert len(commands) == 1, "Install the EVALS distribution before packaging acceptance"
    command = commands[0]
    assert callable(command.load())
    files = {str(path).replace("\\", "/") for path in command.dist.files}
    assert "backend/cli/main.py" in files
    assert "backend/core/simulator.py" in files
    assert {"scripts/web_import.py", "scripts/private_models.py", "scripts/parity_checkpoints.json"} <= files
    executable = Path(sysconfig.get_path("scripts")) / ("evals.exe" if os.name == "nt" else "evals")
    result = subprocess.run([str(executable), "--help"], cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert "replay" in result.stdout


def test_installed_distribution_imports_outside_checkout(tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", "-c",
         "from backend.cli.main import main; from backend.core.simulator import RefundCrmSimulator, SimulatorFixture; "
         "from scripts.web_import import parse_link; assert callable(parse_link); "
         "from uuid import uuid4; assert callable(main); "
         "assert RefundCrmSimulator(tenant_id=uuid4(), trial_id=uuid4(), "
         "fixture=SimulatorFixture(fixture_id='wheel-smoke@1', customers=[], orders=[])).snapshot().state_hash.startswith('sha256:')"],
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_returned_metadata_cannot_extend_internal_artifact_retention():
    store, tenant = ArtifactStore(), uuid4()
    metadata = store.put_artifact(tenant, "synthetic/trace.json", {"value": "synthetic"})
    created = metadata.created_at
    metadata.retention_days = 3650
    assert store.purge_expired(now=created + timedelta(days=30)) == 1


def test_api_lifespan_purges_expired_artifacts_without_reads(monkeypatch):
    import asyncio
    import backend.core.evidence as module
    from backend.api.app import create_app
    from backend.core.auth import TokenService
    old = datetime.now(timezone.utc) - timedelta(days=31)
    class OldClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return old
    store, tenant = ArtifactStore(), uuid4()
    with monkeypatch.context() as clock:
        clock.setattr(module, "datetime", OldClock)
        stored = store.put_artifact(tenant, "old/trace.json", {"value": "expired"})
    app = create_app(token_service=TokenService(signing_secret="retention-lifespan-test-secret"), artifact_store=store)
    async def check():
        async with app.router.lifespan_context(app):
            await asyncio.sleep(0)
            assert store.purge_expired() == 0
            with pytest.raises(ArtifactNotFoundError):
                store.get_artifact(tenant, stored.ref)
    asyncio.run(check())

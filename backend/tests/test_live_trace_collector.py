"""Opt-in restart check against the official Collector file archive pipeline.

Set EVALS_TEST_OTELCOL to an installed v0.166.0 otelcol-contrib executable.
No binary is downloaded by the test. All listeners and files belong to this
test. This verifies process restart and append behavior, not host-crash fsync.
"""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
from time import monotonic, sleep

import httpx
import pytest

from backend.core.investigation_telemetry import export_investigation_traces
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_traces import (
    SYNTHETIC_SECRET, deployment, retained, wire_spans,
)
from backend.tests.test_investigation_findings import body
from backend.tests.test_investigations_api import comparison, submit_run, wait_for_run


@contextmanager
def start_collector(executable, port, archive, log_path):
    environment = {
        **os.environ, "EVALS_COLLECTOR_LISTEN": f"127.0.0.1:{port}",
        "EVALS_COLLECTOR_ARCHIVE": archive.as_posix(),
    }
    config = Path(__file__).resolve().parents[2] / "deploy/otel-collector.yaml"
    with log_path.open("ab") as log:
        child = subprocess.Popen(
            [executable, "--config", str(config)], env=environment, stdout=log, stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            deadline = monotonic() + 20
            while True:
                assert child.poll() is None, log_path.read_text(errors="replace")[-3000:]
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    assert monotonic() < deadline, "Collector did not open its local OTLP listener"
                    sleep(0.1)
            yield
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


def retained_trace_ids(path, wanted):
    deadline = monotonic() + 10
    while True:
        try:
            # Accept adjacent JSON documents as well as newline-delimited JSON;
            # a forced process stop need not preserve a line separator.
            remaining = path.read_text(encoding="utf-8").lstrip()
            payloads = []
            decoder = json.JSONDecoder()
            while remaining:
                payload, consumed = decoder.raw_decode(remaining)
                payloads.append(payload)
                remaining = remaining[consumed:].lstrip()
            identifiers = {span["traceId"].lower() for payload in payloads for span in wire_spans(payload)}
            if wanted <= identifiers:
                return identifiers
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        assert monotonic() < deadline, "Collector did not retain the expected trace IDs"
        sleep(0.1)


def test_official_collector_preserves_redacted_traces_across_restart(retained, deployment, tmp_path):
    executable = os.environ.get("EVALS_TEST_OTELCOL")
    if not executable:
        pytest.skip("Set EVALS_TEST_OTELCOL to verify the official collector restart path")
    assert Path(executable).is_file(), "EVALS_TEST_OTELCOL must identify an installed executable"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    endpoint = f"http://127.0.0.1:{port}/v1/traces"
    archive, log = tmp_path / "collector/traces.json", tmp_path / "collector.log"
    database = tmp_path / "observability.db"
    with start_collector(executable, port, archive, log):
        with closing(ControlPlaneStore(database)) as store, httpx.Client() as client:
            export_investigation_traces(client, endpoint, store)
        retained_trace_ids(archive, {retained["trace_id"]})
        before_restart = archive.read_bytes()

    with deployment() as (client, _):
        rerun = wait_for_run(client, body(submit_run(
            client, retained["investigation_id"], retained["plan_version"], key="collector-restart-rerun",
            source_run_id=retained["run_id"],
        ), 202)["status_url"])
    with start_collector(executable, port, archive, log):
        with closing(ControlPlaneStore(database)) as store, httpx.Client() as client:
            export_investigation_traces(client, endpoint, store)
            assert store.pending_investigation_trace_exports(now=datetime.now(timezone.utc)) == []
        assert retained_trace_ids(archive, {retained["trace_id"], rerun["trace_id"]}) == {
            retained["trace_id"], rerun["trace_id"],
        }
    archived = archive.read_bytes()
    assert archived.startswith(before_restart), "Collector restart must append rather than truncate retained traces"
    assert SYNTHETIC_SECRET.encode() not in archived

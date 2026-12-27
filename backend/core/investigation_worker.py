"""Lease-based execution and retained evidence for investigation runs."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from multiprocessing import get_context
import os
import logging
from threading import Event, Thread
from time import sleep
from uuid import UUID, uuid4

import psutil

from backend.core.benchmarks import BenchmarkSpec, score_paired_run, validate_run_protocol
from backend.core.diagnostic_experiments import DiagnosticPlan, collect_sweep, validation_result

from backend.core.evidence import (
    ArtifactNotFoundError, ArtifactStore, EvidenceError, EvidenceTamperError,
    S3ArtifactStore, SqliteArtifactStore, _canonical_json_bytes,
)
from backend.core.forensics_service import ForensicsService
from backend.core.idempotency import compute_request_hash
from backend.core.investigation_redaction import redact_investigation
from backend.core.investigations import ComparisonPlan, compare
from backend.core.intervention_experiments import (
    CONDITIONS, InterventionPlan, reproduce_intervention, run_intervention_experiment,
)
from backend.core.storage import ControlPlaneStore, PlanInputUnavailableError
from backend.core.control_database import is_postgres


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def retention_days() -> int:
    days = int(os.environ.get("RAW_TRACE_RETENTION_DAYS", "30"))
    if not 1 <= days <= 3650:
        raise ValueError("RAW_TRACE_RETENTION_DAYS must be between 1 and 3650")
    return days


def investigation_artifacts(db_path, supplied=None) -> ArtifactStore:
    if supplied is not None:
        return supplied
    if os.environ.get("EVALS_INVESTIGATION_ARTIFACT_STORE") == "s3":
        import boto3

        return S3ArtifactStore(
            boto3.client(
                "s3", endpoint_url=os.environ.get("S3_ENDPOINT_URL"),
                aws_access_key_id=os.environ.get("S3_ACCESS_KEY_ID"),
                aws_secret_access_key=os.environ.get("S3_SECRET_ACCESS_KEY"),
            ),
            bucket=os.environ.get("S3_BUCKET", "evals-artifacts"),
        )
    if is_postgres(db_path):
        raise ValueError("PostgreSQL workers require a shared S3 artifact store")
    return ArtifactStore() if str(db_path) == ":memory:" else SqliteArtifactStore(db_path)


def new_span(trace_id, operation, started_at, *, parent=None, ended_at=None, **fields):
    return {
        "span_id": uuid4().hex[:16], "trace_id": trace_id, "operation": operation,
        "parent_span_id": parent, "started_at": started_at.isoformat(),
        "ended_at": ended_at.isoformat() if ended_at else None,
        "duration_ms": (ended_at - started_at).total_seconds() * 1000 if ended_at else None,
        **fields,
    }


def run_trace(status_url: str, plan_version: int, expires_in_days: int, now: datetime) -> dict:
    trace_id = uuid4().hex
    root = new_span(trace_id, "submission", now, ended_at=now, service_name="evals-api",
                    plan_version=plan_version, status="accepted")
    return {
        "trace_id": trace_id, "trace_url": status_url + "/trace",
        "_trace": {
            "spans": [root], "root_span_id": root["span_id"], "links": [],
            "retention_until": (now + timedelta(days=expires_in_days)).isoformat(),
        },
    }


def artifact_content(store: ArtifactStore, tenant_id: UUID, reference: dict, now: datetime) -> bytes:
    if datetime.fromisoformat(reference["retention_until"]) <= now:
        raise ArtifactNotFoundError("Artifact retention expired")
    payload = store.get_artifact(tenant_id, reference["_ref"], expected_digest=reference["digest"])
    raw = _canonical_json_bytes(payload)
    if "sha256:" + sha256(raw).hexdigest() != reference["digest"]:
        raise EvidenceTamperError("Artifact digest mismatch")
    return raw


def upload_key(scope, attempt_id, artifact_id):
    return f"investigations/{scope[1]}/{scope[2]}/{attempt_id}/{artifact_id}.json"


class InvestigationWorker:
    def __init__(
        self, store: ControlPlaneStore, artifacts: ArtifactStore, forensics: ForensicsService,
        *, expires_in_days: int,
    ) -> None:
        self.store, self.artifacts, self.forensics = store, artifacts, forensics
        self.forensics.signal_check_lookup = store.forensics_signal_check
        self.expires_in_days = expires_in_days
        self._stop, self._wake = Event(), Event()
        self._thread = Thread(target=self.run, name="investigation-worker", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def close(self) -> bool:
        self._stop.set()
        self.wake()
        if self._thread.ident is not None:
            self._thread.join(timeout=1)
        return not self._thread.is_alive()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.run_once()
            except Exception:
                logging.getLogger(__name__).exception("Investigation worker iteration failed")
                worked = False
            if not worked:
                self._wake.wait(timeout=0.5)
                self._wake.clear()

    def run_once(self) -> bool:
        claim = self.claim()
        if claim is None:
            return False
        self.execute(*claim)
        return True

    def claim(self):
        self.store.reconcile_expired_investigation_leases(now=utcnow())
        for upload in self.store.abandoned_uploads(self.artifacts.namespace):
            scope = upload[:3]
            attempt_id, artifact_id = upload[3:]
            try:
                self.artifacts.discard_upload(UUID(scope[0]), upload_key(scope, attempt_id, artifact_id))
            except Exception:
                logging.getLogger(__name__).warning("Artifact cleanup failed, leaving upload pending")
                continue
            self.store.acknowledge_discard(scope, attempt_id, artifact_id)
        targets = tuple(
            (str(target.tenant_id), key) for key, target in self.forensics.targets.items()
            if target.approved
        )
        return self.store.claim_investigation_run(targets, now=utcnow())

    def execute(self, scope, run) -> None:
        tenant = UUID(scope[0])
        attempt_id = run["attempts"][0]["attempt_id"]
        started = datetime.fromisoformat(run["started_at"])
        legacy_trace = not run.get("_trace")
        if legacy_trace:
            run.update(run_trace(
                run["status_url"], run["plan_version"], self.expires_in_days,
                datetime.fromisoformat(run["created_at"]),
            ))
        trace_id = run["trace_id"]
        worker = new_span(
            trace_id, "worker", started, parent=run["_trace"]["root_span_id"],
            attempt_id=attempt_id, service_name="evals-worker", status="running",
        )

        def start(data):
            if legacy_trace:
                data.update(trace_id=trace_id, trace_url=run["trace_url"], _trace=run["_trace"])
            data["_trace"]["spans"].append(worker)

        if not self.store.advance_investigation_attempt(scope, attempt_id, start):
            return

        recorded = []
        benchmark = run.get("benchmark")
        benchmark_validated = False
        internal = run.get("operation") == "intervention"
        diagnostic = run.get("operation") == "diagnostic"
        final_save, final_ids = None, ()

        def record(observation):
            nonlocal final_save, final_ids
            if utcnow() >= datetime.fromisoformat(run["attempts"][0]["lease_expires_at"]):
                raise LeaseExpired
            evidence = redact_investigation(observation)
            if evidence != observation:
                evidence["redaction_reason"] = "Sensitive values were masked before evidence publication."
            save, ids = self._prepare_observation(scope, run, worker, evidence)
            recorded.append(evidence)
            # Preserve partial progress, but commit the last arm and terminal
            # outcome together so a crash cannot expose a complete, unfinished run.
            if len(recorded) == expected_arms:
                final_save, final_ids = save, ids
            elif not self.store.advance_investigation_attempt(scope, attempt_id, save, published_ids=ids):
                raise LeaseExpired

        try:
            if benchmark:
                validate_run_protocol(benchmark, run["operation"])
                saved = self.store.get_benchmark(scope[0], benchmark["id"], benchmark["version"])
                if saved is None:
                    raise ValueError("The registered benchmark version is unavailable")
                spec = BenchmarkSpec.model_validate({field: saved[field] for field in BenchmarkSpec.model_fields})
                if spec.run_snapshot() != benchmark:
                    raise ValueError("The registered benchmark version differs from the frozen run")
                benchmark_validated = True
            target = self.forensics.target(tenant, run["target"]["target_id"])
            if (not run.get("capital_reference_freeze")
                    and run["plan"].get("runtime_fingerprint") != (target.runtime_profile or {}).get("fingerprint")):
                raise PlanInputUnavailableError("Worker runtime fingerprint differs from the frozen plan.")
            frozen_plan = self.store.execution_plan(*scope[:2], run["plan_version"], run["plan"])
            if target.resource_preflight:
                estimate = target.resource_preflight(frozen_plan)
                if run.get("capital_reference_freeze"):
                    from backend.core.capital_reference import capital_reference_estimate

                    estimate = capital_reference_estimate(frozen_plan, estimate)
                if estimate != run.get("resource_estimate"):
                    raise PlanInputUnavailableError("Worker resource estimate differs from the frozen run.")
            expected_arms = len(frozen_plan["inputs"]) * len(frozen_plan["seeds"]) * (len(CONDITIONS) if internal else 2)
            if diagnostic:
                diagnostic_plan = DiagnosticPlan.model_validate(frozen_plan)
                completed = []

                def record_cell(measurement):
                    self._record_diagnostic_cell(scope, run, worker, measurement)
                    completed.append(measurement)

                if run.get("capital_reference_freeze"):
                    from backend.core.capital_reference import (
                        FREEZE_DIGEST, PLAN_DIGEST, collect_capital_reference, load_capital_freeze,
                    )

                    if (run["capital_reference_freeze"] != FREEZE_DIGEST
                            or compute_request_hash(frozen_plan) != PLAN_DIGEST):
                        raise PlanInputUnavailableError("The capital reference's exact plan is unavailable.")
                    freeze = load_capital_freeze(tenant, UUID(run["capital_reference_project_id"]))
                    if run["target"]["target_id"] != freeze.reference.target_id:
                        raise PlanInputUnavailableError("The capital reference checkpoint changed.")
                    for measurement in collect_capital_reference(freeze):
                        record_cell(measurement)
                else:
                    collect_sweep(self.forensics, tenant, run, diagnostic_plan, record_cell)
                eligible = any(item.get("scores") or item.get("activation_summary") or item.get("overhead")
                               for item in completed)
                result = {"status": "succeeded" if eligible else "failed", "outcome": "inconclusive",
                          "execution": {**(target.runtime_profile or {}), "model_id": target.model_id,
                                        "model_revision": target.revision}}
                if diagnostic_plan.mode == "validation":
                    summary = validation_result(diagnostic_plan, completed)
                    result["validation_result"] = {key: value for key, value in summary.items() if key != "measurements"}
                    result["outcome"] = summary["outcome"]
                    if run.get("capital_reference_freeze") and any(not row["control_passed"] for row in completed):
                        result["status"] = "failed"
            elif internal:
                plan = InterventionPlan.model_validate(frozen_plan)
                result = run_intervention_experiment(self.forensics, tenant, run["target"], plan, record)
                if source_id := run.get("source_run_id"):
                    source = self.store.get_investigation_run(scope[0], scope[1], source_id)
                    if source is not None:
                        reproducibility = reproduce_intervention(
                            source, {**run, **result, "observations": recorded}, plan.absolute_tolerance,
                        )
                        source_data = [item for item in source.get("artifacts", [])
                                       if item["redaction_class"] == "intervention_score"]
                        try:
                            for reference in source_data:
                                artifact_content(self.artifacts, tenant, reference, utcnow())
                        except EvidenceError:
                            reproducibility["limitations"].append("Source evidence is no longer verifiable.")
                            reproducibility["within_tolerance"] = False
                        result["reproduction"] = reproducibility
            else:
                target = self.forensics.behavioral_target(tenant, run["target"]["target_id"])
                if run.get("_collector_configuration") != target.gray_box_configuration:
                    raise ValueError("The approved collector configuration changed")
                if benchmark and target.adapter_version != benchmark["adapter_version"]:
                    raise ValueError("The pinned benchmark adapter is unavailable")
                settings = frozen_plan.get("generation_settings")
                if settings is not None and target.plan_metadata("behavioral")["generation_settings"] != settings:
                    raise ValueError("The frozen generation settings are unavailable")
                result = compare(
                    self.forensics, tenant, run["target"], ComparisonPlan.model_validate(frozen_plan), record,
                )
                if benchmark:
                    result["benchmark_result"] = score_paired_run(benchmark, recorded, result["pairs"])
        except LeaseExpired:
            return
        except Exception as exc:
            result = {
                "status": "failed", "outcome": "inconclusive",
                "error": str(exc) if isinstance(exc, PlanInputUnavailableError) else
                "The approved target or evidence storage was unavailable during execution.",
            }
            if internal:
                result.update(scored_pairs=0, mean_effect=None)
            if benchmark_validated:
                result["benchmark_result"] = score_paired_run(benchmark, [], [])
            elif benchmark:
                result["benchmark_result"] = {
                    "status": "unavailable_collector", "eligible_pairs": 0,
                    "excluded_pairs": benchmark.get("planned_pairs"), "evidence_refs": [],
                    "reason": "The frozen benchmark protocol could not be verified.",
                }
        status = result.pop("status")

        def finish(data):
            if final_save is not None:
                final_save(data)
            now = utcnow()
            span = next(item for item in data["_trace"]["spans"] if item["span_id"] == worker["span_id"])
            span.update(
                status=status, ended_at=now.isoformat(),
                duration_ms=(now - started).total_seconds() * 1000,
            )
            unavailable = result.get("unavailable_signals", {})
            for signal in ("usage", "cost"):
                if any(arm.get(signal) is not None for arm in data["observations"]):
                    unavailable.pop(signal, None)
            data.update(result)

        self.store.advance_investigation_attempt(scope, attempt_id, finish, status=status, published_ids=final_ids)

    def _record_diagnostic_cell(self, scope, run, worker, measurement):
        attempt_id = worker["attempt_id"]
        end = utcnow()
        reference = self._publish(scope, run, attempt_id, measurement, "diagnostic_cell")
        cell = new_span(run["trace_id"], "diagnostic_cell", end, parent=worker["span_id"],
                        attempt_id=attempt_id, service_name="evals-worker", ended_at=end,
                        cell_id=measurement["cell_id"], status=measurement["status"])
        publication = new_span(run["trace_id"], "artifact_publication", end, parent=cell["span_id"],
                               attempt_id=attempt_id, service_name="evals-worker", ended_at=utcnow(),
                               artifact_id=reference["id"], digest=reference["digest"], status="succeeded")

        def save(data):
            data["diagnostic"]["results"].append({
                "cell_id": measurement["cell_id"], "status": measurement["status"], "artifact_id": reference["id"],
                "artifact_digest": reference["digest"], "span_id": cell["span_id"], "attempt_id": attempt_id,
            })
            data.setdefault("artifacts", []).append(reference)
            data["_trace"]["spans"].extend((cell, publication))

        if not self.store.advance_investigation_attempt(scope, attempt_id, save, published_ids=(reference["id"],)):
            raise LeaseExpired

    def _prepare_observation(self, scope, run, worker, observation):
        attempt_id = worker["attempt_id"]
        end = utcnow()
        duration = observation["duration_ms"] or 0
        capture_timing = observation.get("capture")
        inference_started = end - timedelta(milliseconds=duration)
        if capture_timing:
            inference_started = min(inference_started, datetime.fromisoformat(capture_timing["started_at"]))
        inference = new_span(
            run["trace_id"], "inference", inference_started,
            parent=worker["span_id"], ended_at=end, attempt_id=attempt_id, service_name="evals-worker",
            condition=observation["condition"], input_id=observation["input_id"],
            repetition=observation["repetition"], observed_revision=observation["observed_revision"],
            status=observation["collection_status"], missing_reason=observation["missing_reason"],
            usage=observation["usage"], cost=observation["cost"],
        )
        output = observation.pop("output")
        raw_tensors = observation.pop("raw_tensors", None)
        summaries = observation.get("activation_summaries")
        signals = observation.get("signals")
        references = []
        if output is not None or signals:
            payload = {"output": output}
            if signals:
                payload["signals"] = signals
            if run.get("benchmark"):
                case = next(item for item in run["plan"]["inputs"] if item["id"] == observation["input_id"])
                observation["metric_input"] = payload["metric_input"] = {
                    "case_id": case["id"], "expected_output": redact_investigation(case["expected_output"]),
                    "observed_text": output["text"] if output else None,
                }
            if summaries:
                payload["activation_summaries"] = summaries
            reference = self._publish(
                scope, run, attempt_id, payload,
                "intervention_score" if run.get("operation") == "intervention" else "model_text",
            )
            references.append(reference)
            observation["artifact_id"] = reference["id"]
            if run.get("benchmark"):
                observation["artifact_digest"] = reference["digest"]
        if raw_tensors is not None:
            references.append(self._publish(scope, run, attempt_id, {"tensors": raw_tensors}, "raw_tensors"))
        observation.update(attempt_id=attempt_id, span_id=inference["span_id"])

        def save(data):
            data["observations"].append({
                key: value for key, value in observation.items()
                if key not in {"signals", "metric_input"}
            })
            data["_trace"]["spans"].append(inference)
            if observation["condition"] == "intervention" or summaries or capture_timing:
                operation_started = datetime.fromisoformat(
                    capture_timing["started_at"] if capture_timing else inference["started_at"],
                )
                operation_ended = datetime.fromisoformat(capture_timing["ended_at"]) if capture_timing else end
                data["_trace"]["spans"].append(new_span(
                    run["trace_id"], "intervention" if observation["condition"] == "intervention" else "capture",
                    operation_started, parent=inference["span_id"], ended_at=operation_ended,
                    attempt_id=attempt_id, service_name="evals-worker", input_id=observation["input_id"],
                    condition=observation["condition"], layer=observation["layer"],
                    token_index=observation["token_alignment"]["recipient_token_index"],
                    status=capture_timing["status"] if capture_timing else observation["collection_status"],
                    missing_reason=capture_timing["missing_reason"] if capture_timing else observation["missing_reason"],
                ))
            for reference in references:
                data.setdefault("artifacts", []).append(reference)
                data["_trace"]["spans"].append(new_span(
                    run["trace_id"], "artifact_publication", end, parent=inference["span_id"],
                    ended_at=utcnow(), attempt_id=attempt_id, service_name="evals-worker",
                    artifact_id=reference["id"], digest=reference["digest"], status="succeeded",
                ))

        return save, tuple(item["id"] for item in references)

    def _publish(self, scope, run, attempt_id, payload, redaction_class) -> dict:
        artifact_id = uuid4().hex
        if not self.store.reserve_upload(scope, attempt_id, artifact_id, self.artifacts.namespace):
            raise LeaseExpired
        tenant = UUID(scope[0])
        artifact = self.artifacts.put_artifact(
            tenant, upload_key(scope, attempt_id, artifact_id),
            payload, retention_days=self.expires_in_days,
            retention_until=datetime.fromisoformat(run["_trace"]["retention_until"]),
        )
        url = f"{run['status_url']}/artifacts/{artifact_id}"
        reference = {
            "id": artifact_id, "url": url, "export_url": url + "/export", "_ref": artifact.ref,
            "digest": artifact.digest, "content_type": "application/json", "redaction_class": redaction_class,
            "retention_until": run["_trace"]["retention_until"], "availability": "available",
        }
        artifact_content(self.artifacts, tenant, reference, utcnow())
        return reference


class LeaseExpired(Exception):
    """Stop recording when a worker no longer owns the accepted attempt."""


def supervise_inference(child, deadline, limits, *, cancelled=None, wait_for_activity=None):
    """Enforce wall time, process-tree CPU and RSS outside adapter execution."""
    processes = {}
    cpu = {}
    peak_memory = 0
    reason = None
    try:
        root = psutil.Process(child.pid)
    except psutil.NoSuchProcess:
        root = None
    while child.is_alive():
        if cancelled and cancelled():
            reason = "cancelled"
            break
        remaining = (deadline - utcnow()).total_seconds()
        if remaining <= 0:
            reason = "runtime_budget_exhausted"
            break
        try:
            if root is not None:
                for process in [root, *root.children(recursive=True)]:
                    processes[process.pid] = process
            resident = 0
            for pid, process in processes.items():
                try:
                    times = process.cpu_times()
                    cpu[pid] = times.user + times.system
                    resident += process.memory_info().rss
                except psutil.NoSuchProcess:
                    continue
            peak_memory = max(peak_memory, resident)
            if limits.get("max_cpu_seconds") is not None and sum(cpu.values()) >= limits["max_cpu_seconds"]:
                reason = "cpu_budget_exhausted"
                break
            if limits.get("max_memory_mb") is not None and resident >= limits["max_memory_mb"] * 1024 * 1024:
                reason = "memory_budget_exhausted"
                break
        except psutil.AccessDenied:
            reason = "resource_monitor_unavailable"
            break
        except psutil.NoSuchProcess:
            root = None
        if wait_for_activity is None:
            child.join(timeout=min(0.1, remaining))
        else:
            wait_for_activity(min(0.1, remaining))
    for process in reversed(list(processes.values())):
        if process.pid == child.pid:
            continue
        try:
            if process.is_running():
                process.kill()
        except psutil.NoSuchProcess:
            pass
    if child.is_alive():
        child.kill()
    child.join()
    return reason, {
        "cpu_seconds": sum(cpu.values()) if cpu else None,
        "peak_memory_bytes": peak_memory if cpu else None,
        "measurement": "sampled_process_tree" if cpu else "unavailable",
        "sampling_interval_seconds": 0.1,
    }


def registry_stamp():
    path = os.environ.get("EVALS_MODEL_REGISTRY_PATH")
    if not path:
        return None
    try:
        info = os.stat(path)
        return info.st_mtime_ns, info.st_size, info.st_ino
    except OSError:
        return None


def main(*, once=False, child_target=None) -> None:
    db_path = os.environ.get("EVALS_DB_PATH", "data/evals.db")
    if db_path == ":memory:":
        raise ValueError("The separate worker requires a file-backed EVALS_DB_PATH")
    loaded = registry_stamp()
    worker = configured_worker(db_path)
    processes = get_context("spawn")
    try:
        while True:
            current = registry_stamp()
            if current != loaded:
                from backend.api.app import configured_forensics
                try:
                    updated = configured_forensics()
                except (OSError, ValueError):
                    logging.getLogger(__name__).warning("Waiting for a valid model registry")
                    sleep(2)
                    continue
                previous, worker.forensics = worker.forensics, updated
                previous.close()
                loaded = current
            claim = worker.claim()
            if claim is None:
                if once:
                    raise RuntimeError("Expected a queued investigation for the configured target")
                sleep(0.5)
                continue
            scope, run = claim
            attempt = run["attempts"][-1]
            deadline = datetime.fromisoformat(attempt["lease_expires_at"])
            child = None
            reason, usage = "worker_process_failed", {}
            try:
                child = processes.Process(target=child_target or execute_claim, args=(db_path, scope, attempt["attempt_id"]))
                child.start()
                limits = run["plan"]["resource_limit"].copy()
                if caps := run.get("_runtime_caps"):
                    cap = caps["max_memory_mb"]
                    limits["max_memory_mb"] = min(limits.get("max_memory_mb", cap), cap)
                reason, usage = supervise_inference(
                    child, deadline, limits,
                    cancelled=(lambda: worker.store.investigation_attempt_cancelled(scope))
                    if run.get("operation") == "diagnostic" else None,
                )
                if reason is None and child.exitcode != 0:
                    reason = "worker_process_failed"
            except Exception:
                logging.getLogger(__name__).exception("Investigation inference process failed")
            finally:
                if child is not None and child.pid is not None and child.is_alive():
                    child.kill()
                    child.join()
                worker.store.interrupt_investigation_attempt(scope, attempt["attempt_id"], now=utcnow())
                worker.store.record_investigation_process(scope, attempt["attempt_id"], usage, reason=reason)
                if child is not None:
                    child.close()
            if once:
                if reason is not None:
                    raise RuntimeError(f"Worker supervision failed: {reason}")
                return
    except KeyboardInterrupt:
        if once:
            raise
    finally:
        worker.forensics.close()
        worker.store.close()


def configured_worker(db_path) -> InvestigationWorker:
    from backend.api.app import configured_forensics

    store = ControlPlaneStore(db_path)
    try:
        return InvestigationWorker(
            store, investigation_artifacts(db_path), configured_forensics(), expires_in_days=retention_days(),
        )
    except Exception:
        store.close()
        raise


def execute_claim(db_path, scope, attempt_id) -> None:
    worker = configured_worker(db_path)
    try:
        run = worker.store.get_investigation_run(*scope)
        if run and run["status"] == "running" and run["attempts"][-1]["attempt_id"] == attempt_id:
            worker.execute(scope, run)
    finally:
        worker.forensics.close()
        worker.store.close()


if __name__ == "__main__":
    main()

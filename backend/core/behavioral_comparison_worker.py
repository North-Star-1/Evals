"""Execute frozen checkpoint comparisons in a supervised local process."""

import json
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.core.behavioral_comparison import (
    BehavioralCheckpoint, BehavioralMeasurementError, ROLES, cka_slots, measure_checkpoint_comparison, planned_comparison_slots,
    summarize_comparison,
)
from backend.core.behavioral_comparison_models import COMPARISON_METRICS, BehavioralComparisonReport, BehavioralComparisonRow
from backend.core.checkpoint_compatibility import prepare_registered_pair
from backend.core.fresh_inference import CacheUseError
from backend.core.idempotency import compute_request_hash
from backend.core.investigation_worker import supervise_inference, utcnow
from backend.core.model_registry import configured_checkpoint_cache
from backend.core.paired_inference import _watch_verification_parent
from backend.core.registration_dispatch import RegistrationError
from backend.core.representation_comparison import cka_subsets, shuffled_indices


_MAX_REPORT_BYTES = 64 * 1024 ** 2


def _comparison_child(path, payload, preflight, checkpoints, retain_cka_vectors):
    finished = _watch_verification_parent()
    try:
        report, rows = measure_checkpoint_comparison(payload, preflight, checkpoints, retain_cka_vectors=retain_cka_vectors)
        data = {"report": report.model_dump(mode="json"), "rows": [row.model_dump(mode="json") for row in rows]}
    except CacheUseError:
        data = {"error": "measurement_cache_reuse"}
    except BehavioralMeasurementError as exc:
        data = {"error": str(exc)}
    except Exception:
        data = {"error": "comparison_measurement_failed"}
    try:
        path.write_text(json.dumps(data, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    finally:
        finished.set()


def _measure_in_process(payload, preflight, checkpoints, deadline, stopping, *, retain_cka_vectors=False):
    with TemporaryDirectory(prefix="evals-comparison-") as directory:
        path = Path(directory) / "result.json"
        child = get_context("spawn").Process(
            target=_comparison_child, args=(path, payload, preflight, checkpoints, retain_cka_vectors),
        )
        child.start()
        try:
            reason, _ = supervise_inference(
                child, deadline, {"max_memory_mb": preflight.limits.max_memory_mb}, cancelled=stopping,
            )
            if reason:
                raise BehavioralMeasurementError(reason)
            if child.exitcode or not path.is_file():
                raise BehavioralMeasurementError("comparison_worker_unavailable")
            with path.open("rb") as stream:
                data = stream.read(_MAX_REPORT_BYTES + 1)
            if len(data) > _MAX_REPORT_BYTES:
                raise BehavioralMeasurementError("comparison_result_too_large")
            body = json.loads(data)
            if "error" in body:
                raise BehavioralMeasurementError(body["error"])
            report = BehavioralComparisonReport.model_validate(body["report"])
            rows = [BehavioralComparisonRow.model_validate(row) for row in body["rows"]]
            return report, rows
        finally:
            if child.is_alive():
                child.kill()
                child.join()
            child.close()


def validate_comparison_output(payload, preflight, report, rows):
    slots = planned_comparison_slots(payload, preflight)
    if len(slots) != len(rows) or report.row_count != len(rows) or report.preflight_digest != preflight.preflight_digest:
        raise BehavioralMeasurementError("comparison_result_mismatch")
    for index, (slot, row) in enumerate(zip(slots, rows, strict=True)):
        if ((row.ordinal, row.metric, row.example_id, row.group_id, row.seed, row.repetition,
             row.site_index, row.input_digest, row.alignment_digest)
                != (index, slot.metric, slot.example.id, slot.example.group_id, slot.seed, slot.repetition,
                    slot.site_index, slot.input_digest, slot.alignment_digest)
                or row.row_digest != compute_request_hash(row.model_dump(mode="json", exclude={"row_digest"}))):
            raise BehavioralMeasurementError("comparison_result_mismatch")
    if report.forward_passes.keys() != set(ROLES):
        raise BehavioralMeasurementError("comparison_result_mismatch")
    forwards = tuple(report.forward_passes[role] for role in ROLES)
    if preflight.aggregate and any(count > getattr(preflight.aggregate, role).forward_passes for role, count in report.forward_passes.items()):
        raise BehavioralMeasurementError("comparison_forward_budget_exceeded")
    _validate_cka_outputs(slots, rows, report.cka_sites)
    if report != summarize_comparison(payload, preflight, rows, forwards, cka_sites=report.cka_sites):
        raise BehavioralMeasurementError("comparison_result_mismatch")


def _validate_cka_outputs(slots, rows, results):
    expected = cka_slots(slots)
    if [site.site_index for site in results] != list(expected):
        raise BehavioralMeasurementError("cka_site_result_mismatch")
    for site in results:
        samples = expected[site.site_index]
        first = samples[0][1]
        keys = tuple(slot.sample_key for _, slot in samples)
        if (site.alignment_digest != first.alignment_digest or site.sample_order_digest != compute_request_hash(keys)
                or any(getattr(site, field) != first.site[field]
                       for field in ("reference_layer", "candidate_layer", "token_role", "component"))):
            raise BehavioralMeasurementError("cka_site_result_mismatch")
        widths = [{(getattr(rows[index], role).values or {}).get("width") for index, _ in samples} for role in ROLES]
        if site.feature_widths is None:
            if site.points or not site.unavailable_reason or site.usable_group_range is not None:
                raise BehavioralMeasurementError("cka_site_result_mismatch")
            continue
        if widths != [{width} for width in site.feature_widths]:
            raise BehavioralMeasurementError("cka_site_result_mismatch")
        expected_points = [(count, len(indices), shuffled_indices(len(indices))) for count, indices in cka_subsets(keys)]
        if [(point.independent_groups, point.samples, point.shuffle_indices) for point in site.points] != expected_points:
            raise BehavioralMeasurementError("cka_site_result_mismatch")
        usable = [point.independent_groups for point in site.points if point.independent_groups >= 3 and not point.unavailable_reason]
        if (site.unavailable_reason != site.points[-1].unavailable_reason
                or site.usable_group_range != ((min(usable), max(usable)) if usable else None)):
            raise BehavioralMeasurementError("cka_site_result_mismatch")


class CheckpointComparisonWorker:
    def __init__(self, store, *, stopping=lambda: False):
        self.store = store
        self.stopping = stopping

    def run_once(self) -> bool:
        claim = self.store.claim_checkpoint_comparison(now=utcnow())
        if claim is None:
            return False
        tenant, attempt, deadline, run, payload = claim
        try:
            report, rows = self._execute(tenant, run.preflight, payload, deadline,
                                         retain_cka_vectors=run.benchmark is not None and run.benchmark.id == "AD3")
        except (BehavioralMeasurementError, RegistrationError) as exc:
            reason = exc.code if isinstance(exc, RegistrationError) else str(exc)
            self.store.finish_checkpoint_comparison(tenant, run.id, attempt, now=utcnow(), reason=reason)
        except (OSError, LookupError, RuntimeError, TypeError, ValueError):
            self.store.finish_checkpoint_comparison(tenant, run.id, attempt, now=utcnow(), reason="comparison_execution_failed")
        else:
            self.store.finish_checkpoint_comparison(tenant, run.id, attempt, now=utcnow(), report=report, rows=rows)
        return True

    def _execute(self, tenant, frozen, payload, deadline, *, retain_cka_vectors=False):
        if self.stopping():
            raise BehavioralMeasurementError("comparison_worker_stopped")
        if (compute_request_hash(frozen.model_dump(mode="json", exclude={"preflight_digest"})) != frozen.preflight_digest
                or compute_request_hash(payload.model_dump(mode="json")) != frozen.protocol_digest):
            raise BehavioralMeasurementError("comparison_plan_mismatch")
        if not COMPARISON_METRICS.intersection(frozen.runnable_metrics):
            return summarize_comparison(payload, frozen, [], (0, 0, 0)), []
        current, facts = prepare_registered_pair(self.store, tenant, payload)
        if current.preflight_digest != frozen.preflight_digest:
            raise BehavioralMeasurementError("comparison_preflight_changed")
        if retain_cka_vectors and any("export_tensors" not in fact.entry.rights for fact in facts):
            raise BehavioralMeasurementError("ad3_tensor_rights_unavailable")
        checkpoints = tuple(BehavioralCheckpoint(
            fact.entry, configured_checkpoint_cache(), fact.profile["fingerprint"], fact.profile["architecture"]["vocab_size"],
        ) for fact in facts)
        if utcnow() >= deadline:
            raise BehavioralMeasurementError("runtime_budget_exhausted")
        report, rows = _measure_in_process(
            payload, frozen, checkpoints, deadline, self.stopping, retain_cka_vectors=retain_cka_vectors,
        )
        validate_comparison_output(payload, frozen, report, rows)
        current, _ = prepare_registered_pair(self.store, tenant, payload)
        if current.preflight_digest != frozen.preflight_digest:
            raise BehavioralMeasurementError("comparison_preflight_changed")
        return report, rows

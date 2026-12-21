"""Dedicated bounded execution pool for operator-approved forensics targets."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from os import getpid
from socket import gethostname
from threading import Event, Lock, Thread
import time
from typing import TYPE_CHECKING, Any, Callable
from uuid import UUID, uuid4

import psutil

from backend.core.forensics import CapturePlan, resolve_capabilities
from backend.core.forensics_worker import execute_job, run_isolated
from backend.core.gray_box import SIGNAL, GrayBoxAdapter
from backend.core.tenancy import TenantIsolationError

if TYPE_CHECKING:
    from backend.core.storage import ControlPlaneStore


@dataclass(frozen=True)
class ForensicsTarget:
    tenant_id: UUID
    model_id: str
    revision: str
    rights: tuple[str, ...]
    available_signals: tuple[str, ...]
    adapter_factory: Callable[..., Any]
    approved: bool = True
    behavioral_enabled: bool | None = None
    intervention_enabled: bool | None = None
    adapter_type: type | None = None
    gray_box_configuration: str | None = None
    tokenizer_version: str | None = None
    model_config_version: str | None = None
    isolated: bool = False
    runtime_profile: dict | None = None
    unavailable_reason: str | None = None
    operations: frozenset[str] | None = None
    resource_preflight: Callable[[dict], dict] | None = None

    @property
    def adapter_version(self) -> str | None:
        return getattr(self.adapter_type or self.adapter_factory, "adapter_version", None)

    def plan_metadata(self, operation: str) -> dict:
        adapter = self.adapter_type or self.adapter_factory
        return {
            "adapter_version": self.adapter_version,
            "tokenizer_version": self.tokenizer_version,
            "model_config_version": self.model_config_version,
            "generation_settings": getattr(adapter, "generation_settings", None)
            if operation == "behavioral" else None,
        }

    @property
    def collectable_signals(self) -> tuple[str, ...]:
        """Signals backed by an adapter method, not only an operator declaration."""
        if self.unavailable_reason:
            return ()
        adapter = self.adapter_type or self.adapter_factory
        supported = set()
        if callable(getattr(adapter, "generate", None)):
            supported.add("text")
        if callable(getattr(adapter, "capture", None)) or callable(getattr(adapter, "executor", None)):
            supported.add("activations")
        return tuple(sorted(supported.intersection(self.available_signals)))

    @property
    def supports_behavioral(self) -> bool:
        enabled = self.behavioral_enabled
        if enabled is None:
            enabled = callable(getattr(self.adapter_type or self.adapter_factory, "generate", None))
        return enabled and "observe" in self.rights and "text" in self.collectable_signals

    @property
    def supports_intervention(self) -> bool:
        enabled = self.intervention_enabled
        if enabled is None:
            enabled = callable(getattr(self.adapter_type or self.adapter_factory, "executor", None))
        return enabled and "activations" in self.collectable_signals and {
            "observe", "instrument", "intervene",
        }.issubset(self.rights)

    @property
    def supports_capture(self) -> bool:
        return (
            (self.operations is None or "capture" in self.operations)
            and callable(getattr(self.adapter_type or self.adapter_factory, "capture", None))
            and "activations" in self.collectable_signals
            and {"observe", "instrument"}.issubset(self.rights)
        )


class ForensicsService:
    """One model execution at a time, separate from campaign worker execution.

    The queue serializes jobs. Configured GPT-2 jobs run in disposable child processes.
    """

    def __init__(
        self,
        targets: dict[str, ForensicsTarget] | None = None,
        *,
        store: ControlPlaneStore | None = None,
    ):
        self.targets = dict(targets or {})
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="forensics_gpu")
        self._lock = Lock()
        self._shutdown_lock = Lock()
        self._closed = False
        self._store_explicit = store is not None
        self._store = store
        if self._store is None:
            from backend.core.storage import ControlPlaneStore

            self._store = ControlPlaneStore(":memory:")
        self._stop = Event()
        self._sweeper = None
        self.signal_check_lookup = None
        self._owner = {"id": str(uuid4()), "host": gethostname(), "pid": getpid(), "started": psutil.Process().create_time()}

    @property
    def _jobs(self) -> dict[str, dict]:
        """Return persisted jobs keyed by job_id (compatibility view)."""
        return self._store.list_forensics_jobs()

    def attach_store(self, store: ControlPlaneStore) -> None:
        """Attach a shared ControlPlaneStore if none was explicitly provided."""
        with self._lock:
            if not self._store_explicit:
                self._store = store
                self._store_explicit = True

    def target(self, tenant_id: UUID, target_id: str) -> ForensicsTarget:
        target = self.targets.get(target_id)
        if target is None:
            raise KeyError("Forensics target not configured")
        if target.tenant_id != tenant_id:
            raise TenantIsolationError("Cross-tenant forensics target denied")
        if not target.approved:
            raise PermissionError("Target is not approved")
        return target

    def capabilities(self, tenant_id: UUID, target_id: str, mode: str):
        target = self.target(tenant_id, target_id)
        signals = set(target.collectable_signals)
        signal_reason = None
        if target.gray_box_configuration and SIGNAL in target.available_signals:
            if mode == "gray_box":
                checked = self.signal_check_lookup(
                    str(tenant_id), target_id, target.gray_box_configuration, SIGNAL,
                ) if self.signal_check_lookup else None
                if checked and checked["status"] == "available":
                    signals.add(SIGNAL)
                else:
                    signal_reason = checked["reason"] if checked else "A provider reference check is required."
            else:
                signal_reason = "Provider metadata is available only in gray-box mode."
        capability = resolve_capabilities(
            mode=mode, rights=list(target.rights), available_signals=list(signals),
        )
        unavailable = {
            signal: "The approved adapter cannot collect this signal."
            for signal in target.available_signals if signal not in signals
        }
        unavailable.update({
            signal: "This access mode or operator permission does not allow this signal."
            for signal in signals if signal not in capability.allowed_signals
        })
        if signal_reason:
            unavailable[SIGNAL] = signal_reason
        return capability.model_copy(update={"unavailable_signals": unavailable})

    def comparison_target(self, tenant_id: UUID, target_id: str, mode: str, signals: list[str]):
        target = self.behavioral_target(tenant_id, target_id)
        capability = self.capabilities(tenant_id, target_id, mode)
        missing = set(signals).difference(capability.allowed_signals)
        if missing:
            raise PermissionError("Unavailable comparison signals: " + ", ".join(sorted(missing)))
        return target

    def signal_check_target(self, tenant_id: UUID, target_id: str) -> ForensicsTarget:
        target = self.behavioral_target(tenant_id, target_id)
        if (
            target.adapter_type is not GrayBoxAdapter or not target.gray_box_configuration
            or SIGNAL not in target.available_signals
        ):
            raise PermissionError("This target has no approved gray-box collector")
        return target

    def behavioral_target(self, tenant_id: UUID, target_id: str) -> ForensicsTarget:
        target = self.target(tenant_id, target_id)
        if not target.supports_behavioral:
            raise PermissionError(target.unavailable_reason or "The target does not allow behavioral text comparisons")
        return target

    def intervention_target(
        self, tenant_id: UUID, target_id: str, *, retain_raw_tensors: bool = False,
    ) -> ForensicsTarget:
        target = self.target(tenant_id, target_id)
        if not target.supports_intervention:
            raise PermissionError(target.unavailable_reason or "Approved white-box intervention rights are required")
        if retain_raw_tensors and "export_tensors" not in target.rights:
            raise PermissionError("Raw tensor export permission is required")
        return target

    def _purge_expired(self):
        for identifier, job in self._store.list_forensics_jobs().items():
            owner = job.get("_owner")
            if not owner or owner["host"] != self._owner["host"] or job["status"] not in {"queued", "running"}:
                continue
            try:
                live = psutil.Process(owner["pid"]).create_time() == owner["started"]
            except psutil.NoSuchProcess:
                live = False
            except psutil.AccessDenied:
                continue
            if not live:
                self._store.interrupt_standalone_job(identifier, owner["id"], expires_at=time.time() + owner["retention_seconds"])
        self._store.purge_expired_forensics_jobs(now=time.time())

    def submit(self, *, tenant_id: UUID, target_id: str, mode: str, kind: str,
               plan: CapturePlan, prompt: str, intervention: dict | None = None,
               seeds: list[int] | None = None, target_token: str = "", patch_prompt: str | None = None) -> str:
        target = self.target(tenant_id, target_id)
        if kind not in {"capture", "intervention"}:
            raise ValueError("Unknown forensics job type")
        if target.unavailable_reason or (target.operations is not None and kind not in target.operations):
            raise PermissionError(target.unavailable_reason or "This operation is disabled for the approved target")
        if not callable(getattr(
            target.adapter_type or target.adapter_factory, "capture" if kind == "capture" else "executor", None,
        )):
            raise PermissionError("The approved adapter cannot execute this operation")
        capability = self.capabilities(tenant_id, target_id, mode)
        if plan.tenant_id != tenant_id:
            raise TenantIsolationError("Cross-tenant capture scope denied")
        if (plan.model_id, plan.model_revision) != (target.model_id, target.revision):
            raise ValueError("Capture scope differs from configured target")
        if "activations" not in capability.allowed_signals:
            raise PermissionError("Activations are unavailable in this access mode")
        if kind == "intervention" and not capability.can_intervene:
            raise PermissionError("Intervention permission required")
        if plan.retain_raw_tensors and not capability.can_export_tensors:
            raise PermissionError("Tensor export permission required")
        plan = plan.model_copy(update={"approved": target.approved})
        job_id = str(uuid4())
        with self._lock:
            if self._sweeper is None:
                def expire():
                    while not self._stop.wait(1):
                        with self._lock:
                            self._purge_expired()
                self._sweeper = Thread(target=expire, daemon=True, name="forensics-retention")
                self._sweeper.start()
            self._purge_expired()
            total_jobs, active_jobs = self._store.count_forensics_jobs()
            if total_jobs >= 32 or active_jobs >= 8:
                raise ValueError("Forensics pool is full")
            initial_record = {
                "capabilities": capability.model_dump(mode="json"),
                "capture": None,
                "intervention": None,
                "error": None,
                "_owner": {**self._owner, "retention_seconds": plan.retention_seconds},
            }
            self._store.save_forensics_job(
                job_id,
                tenant_id,
                target_id,
                "queued",
                None,
                initial_record,
            )

        def execute():
            with self._lock:
                current_job = self._store.get_forensics_job(job_id) or {
                    "capabilities": capability.model_dump(mode="json"),
                    "capture": None,
                    "intervention": None,
                    "error": None,
                }
                self._store.save_forensics_job(
                    job_id,
                    tenant_id,
                    target_id,
                    "running",
                    current_job.get("expires_at"),
                    {
                        k: v
                        for k, v in current_job.items()
                        if k not in {"tenant_id", "target_id", "status", "expires_at"}
                    },
                )
            try:
                current = self.target(tenant_id, target_id)
                if current != target or "activations" not in self.capabilities(
                    tenant_id, target_id, mode,
                ).allowed_signals:
                    raise PermissionError("Approved target scope changed before execution")
                run = run_isolated if target.isolated else execute_job
                update = run(
                    factory=target.adapter_factory, plan=plan, capabilities=capability, kind=kind,
                    prompt=prompt, patch_prompt=patch_prompt, target_token=target_token,
                    seeds=seeds or [], intervention=intervention,
                )
            except TimeoutError:
                update = {"status": "failed", "stop_reason": "runtime_budget_exhausted",
                          "error": "The forensics job exceeded its runtime budget."}
            except Exception:
                # Model loaders may include local paths or credential details in errors.
                update = {"status": "failed", "error": "Forensics execution failed. Check worker configuration and approved scope."}
            with self._lock:
                latest = self._store.get_forensics_job(job_id) or initial_record
                merged = {
                    k: v
                    for k, v in latest.items()
                    if k not in {"tenant_id", "target_id", "status", "expires_at"}
                }
                new_status = update.get("status", "failed")
                for k, v in update.items():
                    if k not in {"tenant_id", "target_id", "status", "expires_at"}:
                        merged[k] = v
                self._store.save_forensics_job(
                    job_id,
                    tenant_id,
                    target_id,
                    new_status,
                    time.time() + plan.retention_seconds,
                    merged,
                )
        self._pool.submit(execute)
        return job_id

    def get(self, tenant_id: UUID, job_id: str, *, include_raw: bool = False) -> dict:
        with self._lock:
            self._purge_expired()
            job = self._store.get_forensics_job(job_id)
            if job is None:
                raise KeyError("Forensics job not found or expired")
            if job["tenant_id"] != tenant_id:
                raise TenantIsolationError("Cross-tenant forensics job denied")
            from copy import deepcopy
            result = {key: value for key, value in job.items() if key not in {"tenant_id", "target_id", "_owner"}}
            capture = job["capture"]
            if capture is not None:
                if capture["raw_tensors"] is None:
                    result["raw_omission_reason"] = "Raw tensors were not retained."
                elif not include_raw:
                    result["capture"] = {**capture, "raw_tensors": None}
                    result["raw_omission_reason"] = "Raw tensors require an explicit authorized export."
                else:
                    try:
                        target = self.target(tenant_id, job["target_id"])
                        capability = self.capabilities(tenant_id, job["target_id"], "white_box")
                    except (KeyError, PermissionError) as exc:
                        raise PermissionError("Raw tensor export denied") from exc
                    if (not capability.can_export_tensors or target.model_id != capture["model_id"]
                            or target.revision != capture["model_revision"]):
                        raise PermissionError("Raw tensor export denied")
            return deepcopy(result)

    def close(self):
        with self._shutdown_lock:
            if self._closed:
                return
            self._stop.set()
            self._pool.shutdown(wait=True, cancel_futures=True)
            if self._sweeper is not None:
                self._sweeper.join()
            for identifier, job in self._store.list_forensics_jobs().items():
                owner = job.get("_owner", {})
                if owner.get("id") == self._owner["id"] and job["status"] in {"queued", "running"}:
                    self._store.interrupt_standalone_job(
                        identifier, owner["id"], expires_at=time.time() + owner["retention_seconds"],
                    )
            self._closed = True

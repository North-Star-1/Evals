"""
FastAPI control plane application with auth, RBAC, rate limiting, and OWASP headers.

Module: backend.api.app
"""

from __future__ import annotations

from datetime import datetime, timezone
from contextlib import asynccontextmanager
from functools import partial
import asyncio
from pathlib import Path
import base64
import os
import hashlib
import json
import logging
from time import monotonic, sleep
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

import httpx
from fastapi import BackgroundTasks, FastAPI, Path as ApiPath, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError

from backend.core.auth import (
    AuthContext,
    AuthenticationError,
    AuthorizationError,
    Permission,
    Role,
    TokenService,
    assert_permission,
)
from backend.core.behavioral_comparison_models import (
    CheckpointComparisonRun, ComparisonBenchmarkBinding, ComparisonReceipt, ComparisonRowsPage,
)
from backend.core.behavioral_comparison_worker import CheckpointComparisonWorker
from backend.core.ci_adapter import CiPolicyViolationError, GitHubCiAdapter
from backend.core.contracts import (
    ContractImmutabilityError,
    ContractLifecycleError,
    ContractParseError,
    InvariantValidationError,
    approve_contract,
    compile_contract,
    parse_contract_spec,
    submit_contract_for_review,
)
from backend.core.evidence import (
    ArtifactNotFoundError,
    ArtifactStore,
    ArtifactUnavailableError,
    DeterministicVerifier,
    EvidenceTamperError,
    EvidenceError,
    MissingEvidenceError,
    SqliteArtifactStore,
)
from backend.core.capital_reference import (
    FREEZE_DIGEST as GPT2_CAPITAL_FREEZE_DIGEST, PLAN_DIGEST as GPT2_CAPITAL_PLAN_DIGEST,
    capital_reference_estimate, export_capital_source, load_capital_freeze, validate_capital_runtime,
)
from backend.core.idempotency import (
    IdempotencyConflictError,
    compute_request_hash,
    validate_idempotency_key,
)
from backend.core.rate_limit import DualLayerRateLimiter, RateLimitConfig
from backend.core.findings import FindingReviewRequest, FindingsRegistry
from backend.core.finding_evidence import FindingEvidenceError, assess_evidence, resolve_claim, resolve_diagnostic_claim
from backend.core.investigation_traces import inspect_run_trace
from backend.core import pilot
from backend.core.reference_suite import run_suite
from backend.core.forensics import CapturePlan, InternalIntervention, validate_revision
from backend.core.forensics_scoring import summarize_discovery
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.drift import compare_model_versions, compute_logit_lens
from backend.core.diagnostic_experiments import (
    DiagnosticPlan, FollowUpRequest, compare_diagnostic_runs, planned_sweep_cells, retained_collector_reports, validation_plan,
)
from backend.core.bundles import build_investigation_bundle, bundle_archive, sign_bundle_manifest
from backend.core.datasets import (
    DatasetSampleRequest,
    DatasetSpec,
    ForensicTemplateSpec,
    SplitName,
    TemplateInstantiateRequest,
    compute_dataset_digest,
    compute_split_counts,
    compute_template_digest,
    instantiate_template,
    sample_dataset,
)
from backend.core.sae import (
    SaeAnalyzeRequest,
    SaeFeatureSearchRequest,
    SaeSteerRequest,
    analyze_sae_activations,
    search_sae_features,
    steer_sae_features,
)
from backend.core.investigations import (
    ComparisonPlan,
    InvestigationRequest,
    InvestigationRunRequest,
    target_snapshot,
)
from backend.core.gray_box import SIGNAL, GrayBoxAdapter, GrayBoxConfiguration, SignalCheckRequest
from backend.core.ad3_benchmark import (
    AD3_COLLECTOR, AD3_VALIDATOR, AD3Spec, approved_preflight, check_export_rights, is_bound_run,
    registered_spec, score_retained_run, verify_reproduction,
)
from backend.core.benchmarks import (
    BenchmarkPromotion,
    BenchmarkRunRequest,
    BenchmarkSpec,
    CheckpointBenchmarkRunRequest,
    DIAGNOSTIC_COLLECTORS,
    method_catalog,
    present_benchmark,
    validate_promotion_evidence,
    validate_run_protocol,
    within_tolerance,
)
from backend.core.diagnostic_collectors import (
    AD1Spec, BE1Spec, BE3Spec, DiagnosticSpec, approved_diagnostic,
    bound_diagnostic, calibration_binding, diagnostic_spec, score_diagnostic, verify_diagnostic_reproduction,
)
from backend.core.paired_verification_worker import PairedVerificationExecutor, PairedVerificationWorker
from backend.core.paired_inference_results import PairedInferenceError
from backend.core.mechanistic_bundle import export_bundle, export_rerun
from backend.core.drift_dashboard import (
    ci_run_has_protected_evidence, comparison_plan, dashboard_url, group_measurements, release_history,
    require_raw_checkpoint_rights,
)
from backend.core.paired_plan import SubmitVerification, VerificationPlanView, VerificationSubmissionReceipt
from backend.core.paired_inference import configured_paired_executor
from backend.core.investigation_worker import (
    InvestigationWorker, artifact_content, investigation_artifacts, redact_investigation,
    retention_days, run_trace,
)
from backend.core.investigation_telemetry import export_investigation_traces
from backend.core.intervention_experiments import InterventionPlan
from backend.core.mechanistic_contracts import (
    CompileMechanisticContract, MechanisticDraft, calibrate_mechanistic_policy, compile_mechanistic_draft, freeze_mechanistic_execution,
    resolve_verified_source,
)
from backend.core.decision_calibration import CalibrationEvidence, CalibrationRequest, calibrate_decision
from backend.core.mechanistic_decisions import (
    DecisionError, MechanisticDecisionView, ReleaseSelection, SignedMechanisticDecision,
)
from backend.core.mechanistic_lifecycle import (
    Action, MechanisticLifecycleError, MechanisticTransition, MechanisticVersion, build_mechanistic_event,
)
from backend.core.release_gate import ReleaseGateEvaluator, StratumSummary
from backend.core.reporting import build_release_report
from backend.core.replay import RecordedToolReplay, ReplayMiss
from backend.core.scheduler import (
    CampaignCancelledError,
    CampaignNotApprovedError,
    CampaignNotFoundError,
    CampaignScheduler,
    IdempotentIngestionConflictError,
    LeaseExpiredError,
    SchedulerConfig,
    SpendCapExceededError,
    TrialResultSubmission,
)
from backend.core.simulator import TenantIsolationError as SimulatorTenantIsolationError
from backend.core.source_eligibility import SourceBinding, SourceEligibilityError
from backend.core.storage import ControlPlaneStore, PlanInputUnavailableError
from backend.core.checkpoint_compatibility import ComparisonPreflight, ComparisonPreflightRequest, preflight_registered_pair
from backend.core.tenancy import TenantIsolationError, assert_tenant_scope
from backend.core.verification_subscriptions import (
    CreateVerificationSubscription, SubscriptionRevision, UpdateVerificationSubscription, VerificationSubscription,
    provision_subscription,
)
from backend.core.verification_triggers import CiTrigger, CiTriggerReceipt, TriggerError, VerificationTriggerEvent, authorize_ci_trigger
from backend.core.verification_holdout import VerificationHoldoutError
from backend.core.verification_recovery import VerificationCancellation, VerificationProgress
from backend.core.registration_dispatch import (
    CreateModelVersion, ModelFamilyHistory, ModelRegistrationReceipt, ModelVersionLineage, RegistrationError,
    RegistrationEvent, VerificationRun, resolve_model_version,
)
from backend.schemas.entities import (
    CandidateManifest,
    CommitSha,
    Evidence,
    Finding,
    FindingSource,
    IsolationPolicy,
    Project,
    ReleaseDecision,
    RiskContract,
    SafeRef,
    Sha256Digest,
    StrictModel,
)

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


class TrialReplayRequest(StrictModel):
    mode: Literal["recorded_tool_replay", "stateful_rerun"]
    requests: list[dict[str, Any]] | None = Field(default=None, min_length=1, max_length=1000)


class ForensicsCapabilityRequest(StrictModel):
    target_id: str
    mode: Literal["black_box", "gray_box", "white_box"]


class ForensicsJobRequest(ForensicsCapabilityRequest):
    kind: Literal["capture", "intervention"]
    plan: CapturePlan
    prompt: Annotated[str, Field(min_length=1, max_length=8192)]
    patch_prompt: Annotated[str, Field(max_length=8192)] | None = None
    target_token: Annotated[str, Field(max_length=128)] = ""
    intervention: InternalIntervention | None = None
    seeds: list[Annotated[int, Field(strict=True, ge=0, le=2**32-1)]] = Field(default_factory=list, max_length=100)


class ForensicsCausalSweepRequest(StrictModel):
    """Validated request body for POST /forensics/causal-sweep."""

    target_id: Annotated[str, Field(min_length=1, max_length=128)]
    mode: Literal["white_box"] = "white_box"
    prompt: Annotated[str, Field(min_length=1, max_length=8192)]
    patch_prompt: Annotated[str, Field(max_length=8192)] | None = None
    target_token: Annotated[str, Field(min_length=1, max_length=128)]
    foil_token: Annotated[str, Field(max_length=128)] | None = None
    layers: list[Annotated[int, Field(strict=True, ge=0, le=512)]] = Field(min_length=1, max_length=64)
    token_indices: list[Annotated[int, Field(strict=True, ge=0, le=8192)]] = Field(min_length=1, max_length=64)
    kind: Literal["ablate", "patch"] = "ablate"
    components: list[Literal["residual", "attn", "mlp"]] = Field(default_factory=lambda: ["residual"], min_length=1, max_length=3)
    seed: Annotated[int, Field(strict=True, ge=0, le=2**32 - 1)] = 0


class ForensicsDriftRequest(StrictModel):
    """Validated request body for POST /forensics/drift."""

    baseline_outputs: list[Annotated[str, Field(max_length=8192)]] = Field(min_length=1, max_length=1000)
    candidate_outputs: list[Annotated[str, Field(max_length=8192)]] = Field(min_length=1, max_length=1000)
    baseline_probs: list[Annotated[float, Field(ge=0.0, le=1.0)]] | None = Field(default=None, max_length=1000)
    candidate_probs: list[Annotated[float, Field(ge=0.0, le=1.0)]] | None = Field(default=None, max_length=1000)
    baseline_activations: list[list[float]] | None = Field(default=None, max_length=500)
    candidate_activations: list[list[float]] | None = Field(default=None, max_length=500)
    baseline_tokenizer_version: Annotated[str, Field(max_length=128)] | None = None
    candidate_tokenizer_version: Annotated[str, Field(max_length=128)] | None = None


class ForensicsLogitLensRequest(StrictModel):
    """Validated request body for POST /forensics/logit-lens."""

    layer_logits: dict[Annotated[int, Field(ge=0, le=512)], list[float]] = Field(min_length=1, max_length=128)
    top_k: Annotated[int, Field(strict=True, ge=1, le=50)] = 5
    target_token_id: Annotated[int, Field(strict=True, ge=0)] | None = None
    vocab: dict[int, Annotated[str, Field(max_length=256)]] | None = None

DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "frame-ancestors 'none'"
)


class CreateProjectRequest(StrictModel):
    """Validated request body for POST /projects."""

    name: Annotated[str, Field(min_length=1, max_length=128)]
    adapter: Annotated[str, Field(min_length=1, max_length=64)]
    isolation_policy: IsolationPolicy
    credential_refs: list[SafeRef] = Field(max_length=100)
    fixture_versions: dict[SafeRef, str]
    tool_inventory: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(default_factory=list, max_length=200)


class CreateCandidateRequest(StrictModel):
    """Validated request body for POST /candidates (full identity required for gating)."""

    project_id: UUID
    commit_sha: CommitSha
    image_digest: Sha256Digest
    model_revision: Annotated[str, Field(min_length=1, max_length=128)]
    prompt_hash: Sha256Digest
    tool_schema_digest: Sha256Digest
    config_hash: Sha256Digest
    dependency_hash: Sha256Digest


class CandidateResponse(CandidateManifest):
    """Response model for registered candidates including gating eligibility."""

    gating_eligible: bool


class CreateContractRequest(StrictModel):
    """Validated request body for POST /contracts."""

    project_id: UUID
    format: Literal["yaml", "json"]
    spec: str | dict[str, Any]


class CreateFindingContractRequest(CreateContractRequest):
    finding_revision: Annotated[int, Field(strict=True, ge=1)] | None = None


class FindingRerunRequest(StrictModel):
    run_id: UUID


class CreateCampaignRequest(StrictModel):
    """Validated request body for POST /campaigns."""

    project_id: UUID
    candidate_manifest_id: UUID
    contract_id: UUID
    baseline_manifest_id: UUID | None = None
    concurrency_cap: Annotated[int, Field(ge=1, le=10000)] = 4
    spend_cap_minor: Annotated[int, Field(ge=0)] = 100_000
    lease_ttl_seconds: Annotated[int, Field(ge=1, le=86400)] = 30
    trial_timeout_seconds: Annotated[int, Field(ge=1, le=86400)] = 300


class AcquireLeaseRequest(StrictModel):
    """Validated request body for POST /campaigns/{id}/lease."""

    worker_id: Annotated[str, Field(min_length=1, max_length=128)]


class GitHubCheckRequest(StrictModel):
    """Validated request body for POST /decisions/{id}/github-check."""

    repository: Annotated[str, Field(min_length=1, max_length=256)]
    head_sha: CommitSha
    manifest_digest: Sha256Digest


def _error_response(
    status_code: int,
    error: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": error,
            "message": message,
            "details": details or {},
        },
    )


def _source_eligibility_response(exc: SourceEligibilityError) -> JSONResponse:
    status = 503 if exc.code in {"source_store_unavailable", "invalid_trust_registry", "source_signing_unavailable"} else 409
    return _error_response(status, exc.code, str(exc))


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _sanitize_validation_errors(errors: list[Any]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for err in errors:
        sanitized.append(
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
        )
    return sanitized


def create_app(
    *,
    token_service: TokenService | None = None,
    local_identity: tuple[UUID, UUID] | None = None,
    rate_limit_config: RateLimitConfig | None = None,
    db_path: str | Path | None = None,
    artifact_store: ArtifactStore | None = None,
    forensics_service: ForensicsService | None = None,
    inline_investigation_worker: bool = True,
    inline_checkpoint_comparison_worker: bool | None = None,
    investigation_trace_endpoint: str | None = None,
    require_external_interventions: bool = False,
    automatic_registration_dispatch: bool = True,
    paired_verification_executor: PairedVerificationExecutor | None = None,
    pause_v05_producers: bool = False,
) -> FastAPI:
    """Create and configure the EVALS control plane FastAPI application."""
    forensics = forensics_service or ForensicsService()
    if inline_checkpoint_comparison_worker is None:
        inline_checkpoint_comparison_worker = inline_investigation_worker
    if pause_v05_producers:
        inline_checkpoint_comparison_worker = False
        automatic_registration_dispatch = False
        paired_verification_executor = None
    @asynccontextmanager
    async def lifespan(_app):
        async def retain_artifacts():
            while True:
                now = datetime.now(timezone.utc)
                artifacts.purge_expired(now=now)
                if run_artifacts is not artifacts:
                    run_artifacts.purge_expired(now=now)
                store.purge_expired_investigation_traces(now=now)
                store.purge_expired_plan_inputs(now=now)
                store.purge_expired_forensics_jobs(now=now.timestamp())
                await asyncio.sleep(60)

        async def export_traces():
            def export():
                with httpx.Client(timeout=3, follow_redirects=False) as client:
                    export_investigation_traces(client, investigation_trace_endpoint, store)
            while True:
                await asyncio.to_thread(export)
                await asyncio.sleep(5)

        async def recover_registrations(stop: asyncio.Event):
            while not stop.is_set():
                for tenant_id, event_id in await asyncio.to_thread(store.pending_registration_events):
                    if stop.is_set():
                        return
                    await asyncio.to_thread(dispatch_registration_safely, tenant_id, event_id)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=5)
                except asyncio.TimeoutError:
                    continue

        async def recover_verification_triggers(stop: asyncio.Event):
            while not stop.is_set():
                try:
                    await asyncio.to_thread(store.collect_due_schedules, clock=lambda: datetime.now(timezone.utc))
                    for tenant_id, event_id in await asyncio.to_thread(store.pending_verification_triggers):
                        if stop.is_set():
                            return
                        await asyncio.to_thread(deliver_verification_trigger_safely, tenant_id, event_id)
                except Exception:
                    logging.getLogger(__name__).exception("Verification trigger recovery failed")
                try:
                    await asyncio.wait_for(stop.wait(), timeout=5)
                except asyncio.TimeoutError:
                    continue

        async def run_control_worker(stop: asyncio.Event, worker):
            while not stop.is_set():
                try:
                    if await asyncio.to_thread(worker.run_once):
                        continue
                except Exception:
                    logging.getLogger(__name__).exception("%s iteration failed", type(worker).__name__)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue

        stop_workers = asyncio.Event()
        control_workers = []
        if inline_checkpoint_comparison_worker:
            comparison_worker = CheckpointComparisonWorker(store, stopping=stop_workers.is_set)
            control_workers.append(asyncio.create_task(run_control_worker(stop_workers, comparison_worker)))
        if paired_verification_executor is not None:
            worker = PairedVerificationWorker(
                store, paired_verification_executor, clock=lambda: datetime.now(timezone.utc),
                memory_review=mechanistic_review_in_memory, stopping=stop_workers.is_set,
            )
            control_workers.append(asyncio.create_task(run_control_worker(stop_workers, worker)))
        registration_recovery = None
        if automatic_registration_dispatch:
            control_workers.append(asyncio.create_task(recover_verification_triggers(stop_workers)))
        if automatic_registration_dispatch and (
            os.environ.get("EVALS_MODEL_REGISTRY_PATH") or store.pending_registration_events(limit=1)
        ):
            registration_recovery = asyncio.create_task(recover_registrations(stop_workers))
        background = [asyncio.create_task(retain_artifacts())]
        if investigation_trace_endpoint:
            background.append(asyncio.create_task(export_traces()))
        if inline_investigation_worker:
            investigation_worker.start()
        try:
            yield
        finally:
            if validation is not None:
                await validation.shutdown()
            stop_workers.set()
            if registration_recovery is not None:
                await registration_recovery
            for task in control_workers:
                await task
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            stopped = not inline_investigation_worker or investigation_worker.close()
            forensics.close()
            if stopped:
                findings.close()
                store.close()
    app = FastAPI(title="EVALS Control Plane", version="0.5.0", lifespan=lifespan)

    class ProducersPausedError(Exception):
        pass

    @app.exception_handler(ProducersPausedError)
    async def handle_paused_producers(_request: Request, _exc: ProducersPausedError):
        return _error_response(503, "v05_producers_paused", "Continuous verification is paused")

    def assert_producers_running():
        if pause_v05_producers:
            raise ProducersPausedError()


    tokens = token_service or TokenService()
    rate_limiter = DualLayerRateLimiter(rate_limit_config)
    resolved_db = db_path if db_path is not None else os.environ.get("EVALS_DB_PATH", ":memory:")
    store = ControlPlaneStore(resolved_db)
    forensics.attach_store(store)
    findings = FindingsRegistry(resolved_db)
    scheduler = CampaignScheduler(token_service=tokens)
    run_artifacts = investigation_artifacts(resolved_db, artifact_store)
    artifacts = artifact_store or run_artifacts
    evidence_retention = retention_days()
    investigation_worker = InvestigationWorker(
        store, run_artifacts, forensics, expires_in_days=evidence_retention,
    )
    verifier = DeterministicVerifier(artifact_store=artifacts)
    gate_evaluator = ReleaseGateEvaluator()
    ci_adapter = GitHubCiAdapter(gate_evaluator=gate_evaluator)

    @app.middleware("http")
    async def security_and_rate_limit_middleware(request: Request, call_next: Any) -> JSONResponse:
        client_ip = request.client.host if request.client else "unknown"
        actor_id: str | None = None
        bearer = _extract_bearer_token(request.headers.get("Authorization"))
        if bearer:
            try:
                auth_ctx = tokens.verify_token(bearer)
                actor_id = str(auth_ctx.actor_id)
            except AuthenticationError:
                actor_id = None

        decision = None if request.url.path.startswith("/app/") else rate_limiter.check(
            ip_address=client_ip, actor_id=actor_id
        )
        rl_headers = decision.to_headers() if decision else {}

        if decision is not None and not decision.allowed:
            resp = _error_response(
                status_code=429,
                error="rate_limit_exceeded",
                message="Rate limit exceeded",
                details={"retry_after_seconds": decision.retry_after_seconds},
            )
            for k, v in {**SECURITY_HEADERS, **rl_headers}.items():
                resp.headers[k] = v
            return resp

        response = await call_next(request)
        headers_to_apply = {**SECURITY_HEADERS, **rl_headers}
        if request.url.path.split("/")[1] in {"investigations", "findings", "forensics", "trials", "benchmarks", "pilot"}:
            headers_to_apply["Cache-Control"] = "no-store"
        if request.url.path in {"/docs", "/docs/oauth2-redirect", "/redoc"}:
            headers_to_apply["Content-Security-Policy"] = DOCS_CSP
        if request.url.path.startswith("/app"):
            headers_to_apply["Cache-Control"] = "no-cache"
            import_map = '{"imports":{"yaml":"/app/vendor/yaml/index.js"}}'
            digest = base64.b64encode(hashlib.sha256(import_map.encode()).digest()).decode()
            headers_to_apply["Content-Security-Policy"] = (
                f"default-src 'self'; script-src 'self' 'sha256-{digest}'; "
                "style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
            )
        for k, v in headers_to_apply.items():
            response.headers[k] = v
        return response

    @app.exception_handler(AuthenticationError)
    async def handle_auth_error(_request: Request, exc: AuthenticationError) -> JSONResponse:
        return _error_response(401, "unauthorized", str(exc))

    @app.exception_handler(AuthorizationError)
    async def handle_authz_error(_request: Request, exc: AuthorizationError) -> JSONResponse:
        return _error_response(403, "forbidden", str(exc))

    @app.exception_handler(TenantIsolationError)
    async def handle_tenant_error(_request: Request, exc: TenantIsolationError) -> JSONResponse:
        return _error_response(403, "tenant_isolation_violation", str(exc))

    @app.exception_handler(IdempotencyConflictError)
    async def handle_idempotency_conflict(
        _request: Request, exc: IdempotencyConflictError
    ) -> JSONResponse:
        return _error_response(409, "idempotency_conflict", str(exc))

    @app.exception_handler(ContractParseError)
    @app.exception_handler(InvariantValidationError)
    async def handle_contract_validation_error(
        _request: Request, exc: ValueError
    ) -> JSONResponse:
        return _error_response(400, "validation_error", str(exc))

    @app.exception_handler(ContractLifecycleError)
    @app.exception_handler(ContractImmutabilityError)
    async def handle_contract_lifecycle_error(
        _request: Request, exc: ValueError
    ) -> JSONResponse:
        return _error_response(409, "contract_lifecycle_conflict", str(exc))

    @app.exception_handler(EvidenceTamperError)
    @app.exception_handler(MissingEvidenceError)
    @app.exception_handler(ArtifactNotFoundError)
    async def handle_evidence_integrity_error(
        _request: Request, exc: ValueError
    ) -> JSONResponse:
        return _error_response(422, "evidence_integrity_error", str(exc))

    @app.exception_handler(CampaignNotApprovedError)
    @app.exception_handler(LeaseExpiredError)
    @app.exception_handler(SpendCapExceededError)
    @app.exception_handler(CampaignCancelledError)
    @app.exception_handler(IdempotentIngestionConflictError)
    async def handle_scheduler_conflict_error(
        _request: Request, exc: Exception
    ) -> JSONResponse:
        return _error_response(409, "scheduler_conflict", str(exc))

    @app.exception_handler(CampaignNotFoundError)
    async def handle_campaign_not_found(
        _request: Request, exc: CampaignNotFoundError
    ) -> JSONResponse:
        return _error_response(404, "not_found", str(exc))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(
            422 if request.url.path == "/benchmarks" else 400,
            "validation_error",
            "Request validation failed",
            {"errors": _sanitize_validation_errors(list(exc.errors()))},
        )

    def _authenticate(request: Request) -> AuthContext:
        token = _extract_bearer_token(request.headers.get("Authorization"))
        if token is None:
            raise AuthenticationError("Missing or invalid Authorization bearer header")
        return tokens.verify_token(token)

    def _require_idempotency_key(request: Request) -> str:
        raw_key = request.headers.get("Idempotency-Key")
        if raw_key is None:
            raise _MissingIdempotencyKeyError("Idempotency-Key header is required")
        try:
            return validate_idempotency_key(raw_key)
        except ValueError as exc:
            raise _MissingIdempotencyKeyError(str(exc)) from exc

    class _MissingIdempotencyKeyError(ValueError):
        pass

    @app.exception_handler(_MissingIdempotencyKeyError)
    async def handle_missing_idem_key(
        _request: Request, exc: _MissingIdempotencyKeyError
    ) -> JSONResponse:
        return _error_response(400, "invalid_idempotency_key", str(exc))

    @app.exception_handler(ValidationError)
    async def handle_pydantic_validation_error(
        _request: Request, exc: ValidationError
    ) -> JSONResponse:
        return _error_response(
            400,
            "validation_error",
            "Request validation failed",
            {"errors": _sanitize_validation_errors(list(exc.errors()))},
        )

    @app.get("/health", status_code=200)
    async def health_check() -> JSONResponse:
        return JSONResponse(status_code=200, content={"status": "ok", "storage": "sqlite"})

    from backend.api.model_connections import mount_connections

    def refresh_import(target_id, tenant):
        fresh = configured_forensics(only=target_id)
        try:
            target = fresh.targets.get(target_id)
            if not target or target.tenant_id != tenant or target.unavailable_reason:
                raise ValueError("Target unavailable")
            previous = forensics.targets.get(target_id)
            if previous and (previous.tenant_id, previous.model_id, previous.revision) != (
                target.tenant_id, target.model_id, target.revision
            ):
                raise ValueError("Target conflict")
            forensics.targets[target_id] = target
            return target_id
        finally:
            fresh.close()

    can_import = mount_connections(app, _authenticate, tokens, local_identity, refresh_import)
    validation = None
    if local_identity:
        from backend.api.validation import mount_validation
        validation = mount_validation(app, _authenticate, local_identity)

    @app.get("/session")
    async def session(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        return JSONResponse(content={"role": auth.role.value, "tenant_id": str(auth.tenant_id),
                                     "actor_id": str(auth.actor_id), "can_import": can_import(auth)})

    @app.get("/forensics/targets")
    async def forensics_targets(
        request: Request, operation: Literal["behavioral", "capture", "intervention"] | None = None
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        items = []
        for key, target in forensics.targets.items():
            if target.tenant_id != auth.tenant_id or not target.approved:
                continue
            operations = [
                name for name in ("behavioral", "capture", "intervention")
                if getattr(target, f"supports_{name}")
            ]
            if not operations and not target.unavailable_reason:
                continue
            if operation is not None and operation not in (operations or target.operations or ()):
                continue
            mode = "white_box" if operation in {"capture", "intervention"} or (
                operation is None and "behavioral" not in (operations or target.operations or ())
            ) else "black_box"
            if mode == "black_box" and target.gray_box_configuration:
                mode = "gray_box"
            capability = forensics.capabilities(auth.tenant_id, key, mode) if operations else None
            items.append({
                "target_id": key, "model_id": target.model_id, "model_revision": target.revision or None,
                "access_mode": mode, "approved_operations": operations,
                "available_signals": capability.allowed_signals if capability else [],
                "unavailable_signals": capability.unavailable_signals if capability else {
                    name: target.unavailable_reason for name in target.available_signals
                },
                **({"runtime_profile": target.runtime_profile} if target.runtime_profile else {}),
                **({"unavailable_reason": target.unavailable_reason} if target.unavailable_reason else {}),
            })
        return JSONResponse(content=items)

    @app.get("/investigations")
    async def investigation_history(
        request: Request, project_id: UUID | None = None, model_revision: str | None = None,
        operation: Literal["behavioral", "capture", "intervention"] | None = None, outcome: str | None = None,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        store.reconcile_expired_investigation_leases(now=datetime.now(timezone.utc))
        return JSONResponse(content=redact_investigation(store.list_investigations(
            str(auth.tenant_id), project_id=str(project_id) if project_id else None,
            model_revision=model_revision, operation=operation, outcome=outcome,
        )))

    @app.post("/investigations", status_code=201)
    async def create_investigation(request: Request, payload: InvestigationRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        data = payload.model_dump(mode="json", exclude_none=True)
        if payload.project_id is not None:
            project = store.get_project(payload.project_id)
            if project is None or project.tenant_id != auth.tenant_id:
                return _error_response(404, "not_found", "Project not found")

        def new_record():
            target = forensics.target(auth.tenant_id, payload.target_id)
            if not (target.supports_behavioral or target.supports_intervention or target.supports_capture):
                raise PermissionError(target.unavailable_reason or "The target does not allow investigation comparisons")
            return {
                **redact_investigation(data), "id": str(uuid4()), "creator_id": str(auth.actor_id),
                **({"worker_rate_per_second": pilot.worker_rate()} if payload.pilot_cohort else {}),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "target": target_snapshot(payload.target_id, target),
            }

        try:
            body = store.create_investigation(str(auth.tenant_id), key, data, new_record)
        except KeyError:
            return _error_response(404, "not_found", "Approved target not found")
        except PermissionError as exc:
            return _error_response(403, "forensics_scope_denied", str(exc))
        return JSONResponse(status_code=201, content=redact_investigation(body))

    @app.get("/investigations/{investigation_id}")
    async def investigation_detail(request: Request, investigation_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        record = store.get_investigation(str(auth.tenant_id), str(investigation_id))
        if record is None:
            return _error_response(404, "not_found", "Investigation not found")
        return JSONResponse(content=redact_investigation(record))

    def freeze_comparison_plan(auth: AuthContext, record: dict, plan: dict) -> dict:
        target = forensics.target(auth.tenant_id, record["target_id"])
        metadata = target.plan_metadata(plan.get("operation", "behavioral"))
        return {
            **plan, "question": redact_investigation(record["question"]),
            **({"runtime_fingerprint": target.runtime_profile["fingerprint"]} if target.runtime_profile else {}),
            **{field: value if value is not None or field == "generation_settings" else plan.get(field)
               for field, value in metadata.items()},
        }

    @app.post("/investigations/{investigation_id}/plans", status_code=201)
    async def save_investigation_plan(
        request: Request, investigation_id: UUID, payload: ComparisonPlan | InterventionPlan | DiagnosticPlan
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        if isinstance(payload, ComparisonPlan):
            try:
                payload.validate_repeatability()
            except ValueError as exc:
                return _error_response(400, "validation_error", str(exc))
        try:
            body = store.save_investigation_plan(
                str(auth.tenant_id), str(investigation_id), key,
                payload.model_dump(mode="json", exclude={"question", "generation_settings", "runtime_fingerprint"}),
                lambda record, plan: freeze_comparison_plan(auth, record, plan), retention_days=evidence_retention,
            )
        except KeyError:
            return _error_response(404, "not_found", "Investigation not found")
        return JSONResponse(status_code=201, content=redact_investigation(body))

    @app.post("/investigations/{investigation_id}/runs", status_code=202)
    async def submit_investigation_run(
        request: Request, investigation_id: UUID, payload: InvestigationRunRequest
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        return queue_investigation_run(auth, investigation_id, payload, _require_idempotency_key(request))

    @app.post("/investigations/{investigation_id}/capital-reference/plans", status_code=201)
    def save_capital_reference_plan(request: Request, investigation_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)

        def freeze_plan(record, _):
            if record["creator_id"] != str(auth.actor_id) or not record.get("project_id"):
                raise PermissionError("The investigation author and an authorized project are required")
            freeze = load_capital_freeze(auth.tenant_id, UUID(record["project_id"]))
            if (record["target_id"] != freeze.reference.target_id or record["question"] != freeze.plan.question
                    or record["target"]["requested_revision"] != freeze.reference.revision):
                raise ValueError("Investigation scope differs from the frozen GPT-2 reference")
            return freeze.plan.model_dump(mode="json")

        try:
            record = store.get_investigation(str(auth.tenant_id), str(investigation_id))
            if record is None:
                return _error_response(404, "not_found", "Investigation not found")
            # Recheck the tenant and author even when the request key already has a response.
            frozen = freeze_plan(record, None)
            body = store.save_investigation_plan(
                str(auth.tenant_id), str(investigation_id), key,
                {"capital_reference_freeze": GPT2_CAPITAL_FREEZE_DIGEST, "actor_id": str(auth.actor_id)},
                lambda _record, _payload: frozen, retention_days=evidence_retention,
            )
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except PermissionError as exc:
            return _error_response(403, "capital_reference_scope_denied", str(exc))
        except IdempotencyConflictError:
            raise
        except ValueError as exc:
            return _error_response(409, "capital_plan_mismatch", str(exc))
        return JSONResponse(status_code=201, content=redact_investigation(body))

    @app.post("/investigations/{investigation_id}/capital-reference/runs", status_code=202)
    def submit_capital_reference(request: Request, investigation_id: UUID, payload: InvestigationRunRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        if payload.source_run_id is not None:
            return _error_response(409, "capital_finding_rerun_required", "Submit a capital rerun through its finding")
        return queue_investigation_run(auth, investigation_id, payload, _require_idempotency_key(request), capital=True)

    def queue_investigation_run(
        auth: AuthContext, investigation_id: UUID, payload: InvestigationRunRequest | None, key: str,
        *, benchmark: BenchmarkSpec | None = None, capital: bool = False, capital_finding: Finding | None = None,
    ) -> JSONResponse:
        tenant, investigation = str(auth.tenant_id), str(investigation_id)
        data = (
            {"benchmark_id": benchmark.id, "benchmark_version": benchmark.version}
            if benchmark else payload.model_dump(mode="json")
        )
        if capital:
            data.update(capital_reference_freeze=GPT2_CAPITAL_FREEZE_DIGEST, actor_id=str(auth.actor_id))
            if capital_finding:
                data.update(finding_id=str(capital_finding.id), finding_revision=capital_finding.revision)

        def new_run(record, plan, plan_version, source_run):
            operation = plan.get("operation", "behavioral")
            snapshot = record["target"]
            if operation in {"intervention", "diagnostic"}:
                diagnostic_mode = plan.get("mode") if operation == "diagnostic" else None
                if plan.get("retain_raw_tensors"):
                    assert_permission(auth, Permission.TENSOR_EXPORT)
                if (require_external_interventions or operation == "diagnostic") and inline_investigation_worker:
                    raise ValueError("Start the API with EVALS_INVESTIGATION_WORKER=external for internal experiments")
                if diagnostic_mode == "inspection":
                    target = forensics.target(auth.tenant_id, record["target_id"])
                    if not target.supports_capture:
                        raise PermissionError("The approved target does not support inspection")
                else:
                    target = forensics.intervention_target(
                        auth.tenant_id, record["target_id"], retain_raw_tensors=plan.get("retain_raw_tensors", False),
                    )
                validate_revision(target.revision)
                if target.revision != snapshot["requested_revision"]:
                    raise ValueError("The approved checkpoint revision differs from the saved investigation")
                snapshot = {**snapshot, "access_mode": "white_box"}
            else:
                mode = plan.get("access_mode", "black_box")
                target = forensics.comparison_target(
                    auth.tenant_id, record["target_id"], mode, plan.get("requested_signals", []),
                )
                snapshot = {**snapshot, "access_mode": mode}
            if inline_investigation_worker and target.isolated:
                raise ValueError("Trained checkpoints require EVALS_INVESTIGATION_WORKER=external")
            if target.model_id != record["target"]["model_id"]:
                raise ValueError("Configured target identity changed")
            if not capital and plan.get("runtime_fingerprint") != (target.runtime_profile or {}).get("fingerprint"):
                raise ValueError("The approved runtime profile changed since the plan was frozen")
            estimate = None
            original = store.execution_plan(tenant, investigation, plan_version, plan) if (
                target.resource_preflight or operation == "diagnostic"
            ) else plan
            if capital:
                if inline_investigation_worker or not record.get("project_id"):
                    raise ValueError("The capital reference requires an external worker and an authorized project")
                freeze = load_capital_freeze(auth.tenant_id, UUID(record["project_id"]))
                if (compute_request_hash(original) != GPT2_CAPITAL_PLAN_DIGEST
                        or record["target_id"] != freeze.reference.target_id
                        or target.revision != freeze.reference.revision or target.model_id != freeze.reference.model_id):
                    raise ValueError("The approved checkpoint or ordered capital reference plan differs from the freeze")
                validate_capital_runtime(freeze, target.runtime_profile)
                if capital_finding:
                    if (not source_run or source_run["status"] != "succeeded"
                            or source_run.get("capital_reference_freeze") != GPT2_CAPITAL_FREEZE_DIGEST
                            or source_run.get("source_run_id") is not None
                            or source_run.get("submitted_by") != str(capital_finding.author_id)
                            or auth.actor_id == capital_finding.author_id):
                        raise PermissionError("Capital reruns require an independent reviewer and the author's reference")
                elif record["creator_id"] != str(auth.actor_id):
                    raise PermissionError("The investigation author must submit the capital reference")
            elif operation == "diagnostic" and plan.get("mode") == "validation":
                binding = DiagnosticPlan.model_validate(original)
                discovery, dataset = binding.discovery, binding.dataset
                source, cell = load_discovery_cell(auth, investigation, str(discovery.run_id), discovery.cell_id)
                request = FollowUpRequest(cell_id=discovery.cell_id, token_role=binding.inputs[0].token_role,
                                          dataset_id=dataset.dataset_id, dataset_version=dataset.dataset_version,
                                          template_id=dataset.template_id, template_version=dataset.template_version,
                                          sample_seed=dataset.sample_seed, limit=len(dataset.sample_ids))
                expected = resolve_follow_up(auth, source, cell, request).model_dump(mode="json")
                if any(original.get(key) != value for key, value in expected.items() if key not in {
                    "question", "adapter_version", "model_config_version", "tokenizer_version", "generation_settings",
                }):
                    raise ValueError("Validation must use its frozen source, sample, metric and control settings")
            if target.resource_preflight:
                estimate = target.resource_preflight(original)
                if capital:
                    estimate = capital_reference_estimate(original, estimate)
            benchmark_snapshot = source_run.get("benchmark") if source_run else None
            if benchmark:
                if target.model_id not in benchmark.supported_models:
                    raise ValueError("The approved model is outside this benchmark's supported scope")
                benchmark_snapshot = benchmark.run_snapshot()
            if benchmark_snapshot and target.adapter_version != benchmark_snapshot["adapter_version"]:
                raise ValueError("The pinned benchmark adapter version is unavailable")
            if benchmark_snapshot:
                validate_run_protocol(benchmark_snapshot, operation)
                if target.revision != snapshot["requested_revision"]:
                    raise ValueError("The pinned benchmark target revision is unavailable")
            diagnostic = {"planned": planned_sweep_cells(DiagnosticPlan.model_validate(original)), "results": []} if (
                operation == "diagnostic"
            ) else None
            run_id = str(uuid4())
            if inline_investigation_worker and any(
                plan["resource_limit"].get(name) is not None for name in ("max_cpu_seconds", "max_memory_mb")
            ):
                raise ValueError("CPU and memory budgets require EVALS_INVESTIGATION_WORKER=external")
            now = datetime.now(timezone.utc)
            status_url = f"/investigations/{investigation}/runs/{run_id}"
            return {
                "source_run_id": data.get("source_run_id"), "plan_version": plan_version,
                "run_id": run_id, "investigation_id": investigation,
                "created_at": now.isoformat(), "status_url": status_url,
                "target": snapshot, "observations": [], "operation": operation,
                "submitted_by": str(auth.actor_id),
                **({"capital_reference_freeze": GPT2_CAPITAL_FREEZE_DIGEST,
                    "capital_reference_project_id": record["project_id"]} if capital else {}),
                **({"diagnostic": diagnostic} if diagnostic is not None else {}),
                **({"resource_estimate": estimate} if estimate is not None else {}),
                **({"_runtime_caps": target.runtime_profile["caps"]} if target.resource_preflight else {}),
                **({"_collector_configuration": target.gray_box_configuration} if target.gray_box_configuration else {}),
                **({"benchmark": benchmark_snapshot} if benchmark_snapshot else {}),
                **run_trace(status_url, plan_version, evidence_retention, now),
            }

        try:
            body, created = store.accept_investigation_run(
                tenant, investigation, key, data, new_run,
                benchmark_plan=(
                    lambda record: freeze_comparison_plan(auth, record, benchmark.comparison_plan())
                ) if benchmark else None,
                retention_days=evidence_retention,
            )
        except KeyError as exc:
            return _error_response(404, "not_found", str(exc.args[0]))
        except PermissionError as exc:
            return _error_response(403, "forensics_scope_denied", str(exc))
        except IdempotencyConflictError:
            raise
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except EvidenceError as exc:
            return _error_response(409, "investigation_evidence_unavailable", str(exc))
        except ValueError as exc:
            return _error_response(409, "investigation_conflict", str(exc))
        if created and inline_investigation_worker:
            investigation_worker.wake()
        return JSONResponse(status_code=202, content=redact_investigation(body))

    @app.post("/investigations/{investigation_id}/runs/{run_id}/cancel")
    def cancel_diagnostic_run(request: Request, investigation_id: UUID, run_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        try:
            result = store.cancel_diagnostic_run((str(auth.tenant_id), str(investigation_id), str(run_id)),
                                                 str(auth.actor_id), key, now=datetime.now(timezone.utc))
        except KeyError as exc:
            return _error_response(404, "not_found", exc.args[0])
        except IdempotencyConflictError:
            raise
        except ValueError as exc:
            return _error_response(409, "investigation_conflict", str(exc))
        return JSONResponse(content=result)

    def load_discovery_cell(auth, investigation, run_id, cell_id):
        tenant = str(auth.tenant_id)
        run = store.get_investigation_run(tenant, investigation, run_id)
        if run is None:
            raise KeyError("Discovery run not found")
        diagnostic = run.get("diagnostic", {})
        row = next((item for item in diagnostic.get("results", []) if item["cell_id"] == cell_id), None)
        if (run["status"] != "succeeded" or run["plan"].get("mode", "sweep") != "sweep"
                or run["plan"].get("selection", {}).get("kind") != "patch" or not row):
            raise ValueError("Choose a completed patch cell from a discovery sweep")
        ref = next((item for item in run.get("artifacts", []) if item["id"] == row["artifact_id"]), None)
        if not ref or ref["digest"] != row["artifact_digest"]:
            raise ValueError("The discovery evidence manifest is unavailable")
        raw = artifact_content(run_artifacts, auth.tenant_id, ref, datetime.now(timezone.utc))
        measurement = json.loads(raw)
        if (measurement.get("control_passed") is not True or measurement["cell_id"] != cell_id
                or measurement["observed_revision"] != run["target"]["requested_revision"]
                or measurement.get("donor_token_index") is None):
            raise ValueError("The discovery cell does not have a passing matched control and pinned revision")
        run["plan"] = store.execution_plan(tenant, investigation, run["plan_version"], run["plan"])
        return run, {**measurement, "artifact_digest": ref["digest"]}

    def resolve_follow_up(auth, source, cell, payload):
        tenant = str(auth.tenant_id)
        dataset = store.get_dataset(tenant, payload.dataset_id, payload.dataset_version)
        if dataset is None:
            raise KeyError("Validation dataset version not found")
        sample = sample_dataset(dataset, DatasetSampleRequest(split="validation", limit=payload.limit,
                                                              seed=payload.sample_seed))
        template = None
        if payload.template_id:
            template = store.get_template(tenant, payload.template_id, payload.template_version)
            if template is None:
                raise KeyError("Validation template version not found")
        return validation_plan(source, cell, payload.token_role, sample, template)

    @app.post("/investigations/{investigation_id}/runs/{run_id}/follow-ups", status_code=201)
    def draft_cell_follow_up(request: Request, investigation_id: UUID, run_id: UUID, payload: FollowUpRequest):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        tenant, identifier = str(auth.tenant_id), str(investigation_id)
        try:
            source, cell = load_discovery_cell(auth, identifier, str(run_id), payload.cell_id)
            if payload.dataset_id:
                draft = resolve_follow_up(auth, source, cell, payload)
                body = store.save_investigation_plan(tenant, identifier, key, draft.model_dump(mode="json"),
                    lambda record, data: freeze_comparison_plan(auth, record, data), retention_days=evidence_retention)
            else:
                body = store.save_follow_up_draft(tenant, identifier, key, {
                    "discovery": {"run_id": str(run_id), "plan_version": source["plan_version"],
                                  "cell_id": cell["cell_id"], "artifact_digest": cell["artifact_digest"]},
                    "metric": source["plan"]["metric"], "target": source["target"], "token_role": payload.token_role,
                    "component": cell["component"], "layer": cell["layer"], "recipient_position": cell["token_index"],
                    "status": "validation_inputs_required",
                })
        except IdempotencyConflictError:
            raise
        except KeyError as exc:
            return _error_response(404, "not_found", exc.args[0])
        except (ValueError, EvidenceError) as exc:
            return _error_response(409, "diagnostic_conflict", str(exc))
        return JSONResponse(status_code=201, content=redact_investigation(body))

    @app.get("/benchmarks")
    def benchmark_catalog(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        versions = store.benchmark_catalog(str(auth.tenant_id))
        return JSONResponse(content=redact_investigation([present_benchmark(spec) for spec in versions]))

    @app.get("/benchmarks/methods")
    def diagnostic_methods(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content=method_catalog(store.benchmark_catalog(str(auth.tenant_id))))

    @app.get("/benchmarks/reference-checks")
    def benchmark_reference_checks(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content={"source": "synthetic", "results": run_suite()})

    @app.post("/benchmarks", status_code=201)
    def register_benchmark(request: Request, payload: BenchmarkSpec | AD3Spec | AD1Spec | BE3Spec | BE1Spec) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        try:
            raw = payload.model_dump(mode="json")
            if isinstance(payload, AD3Spec):
                identity = ["register-ad3", raw]
                replay = store.check_or_reserve(auth.tenant_id, key, identity)
                if replay is not None:
                    spec = replay.body
                else:
                    _, scope = approved_preflight(store, auth.tenant_id, payload)
                    spec = store.register_benchmark(str(auth.tenant_id), key, {**raw, **scope}, identity=identity)
            elif isinstance(payload, DiagnosticSpec):
                identity = ["register-diagnostic", raw]
                replay = store.check_or_reserve(auth.tenant_id, key, identity)
                if replay is not None:
                    spec = replay.body
                else:
                    _, scope = approved_diagnostic(store, auth.tenant_id, payload)
                    if isinstance(payload, AD1Spec):
                        approved_diagnostic(store, auth.tenant_id, payload, calibration=True)
                    spec = store.register_benchmark(str(auth.tenant_id), key, {**raw, **scope}, identity=identity)
            else:
                spec = store.register_benchmark(str(auth.tenant_id), key, raw)
        except IdempotencyConflictError:
            raise
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except ValueError as exc:
            return _error_response(409, "benchmark_conflict", str(exc))
        return JSONResponse(status_code=201, content=redact_investigation(present_benchmark(spec)))

    @app.get("/benchmarks/{benchmark_id}/versions/{version}")
    def get_benchmark(
        request: Request, benchmark_id: str, version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        spec = store.get_benchmark(str(auth.tenant_id), benchmark_id, version)
        if spec is None:
            return _error_response(404, "not_found", "Benchmark version not found")
        return JSONResponse(content=redact_investigation(present_benchmark(spec)))

    @app.post("/benchmarks/{benchmark_id}/versions/{version}/runs", status_code=202)
    def run_benchmark(
        request: Request, benchmark_id: str, version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        payload: BenchmarkRunRequest | CheckpointBenchmarkRunRequest,
    ) -> JSONResponse:
        auth = _authenticate(request)
        is_reproduction = isinstance(payload, CheckpointBenchmarkRunRequest) and payload.reference_run_id is not None
        assert_permission(auth, Permission.CONTRACT_APPROVE if is_reproduction else Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        spec = store.get_benchmark(str(auth.tenant_id), benchmark_id, version)
        if spec is None:
            return _error_response(404, "not_found", "Benchmark version not found")
        collector = spec.get("collector")
        if isinstance(payload, CheckpointBenchmarkRunRequest):
            if collector:
                assert_producers_running()
            if collector == AD3_COLLECTOR and payload.calibration_run_id is None:
                return queue_ad3(auth, registered_spec(spec), payload, key)
            if collector in DIAGNOSTIC_COLLECTORS.values():
                return queue_diagnostic(auth, diagnostic_spec(spec), payload, key)
        if collector or isinstance(payload, CheckpointBenchmarkRunRequest):
            return _error_response(409, "benchmark_conflict", "Run request does not match the registered collector")
        benchmark = BenchmarkSpec.model_validate({
            field: spec[field] for field in BenchmarkSpec.model_fields
        })
        return queue_investigation_run(auth, payload.investigation_id, None, key, benchmark=benchmark)

    def queue_ad3(auth, spec: AD3Spec, payload: CheckpointBenchmarkRunRequest, key: str) -> JSONResponse:
        identity = ["run-ad3", str(auth.actor_id), spec.digest, payload.model_dump(mode="json", exclude={"calibration_run_id"})]
        previous = store.check_or_reserve(auth.tenant_id, key, identity)
        if previous is not None:
            receipt = previous.body
        else:
            try:
                if payload.reference_run_id is not None:
                    raw = store.checkpoint_comparison(auth.tenant_id, payload.reference_run_id)
                    if raw is None:
                        return _error_response(404, "not_found", "AD3 reference run not found")
                    source = CheckpointComparisonRun.model_validate(raw)
                    if (not is_bound_run(source, spec) or source.benchmark.source_run_id is not None
                            or source.status != "succeeded" or source.requested_by == auth.actor_id):
                        raise ValueError("AD3 requires a completed original run and a different reviewer")
                frozen, _ = approved_preflight(store, auth.tenant_id, spec)
                run = CheckpointComparisonRun(
                    id=uuid4(), project_id=spec.comparison.project_id, requested_by=auth.actor_id,
                    submitted_at=datetime.now(timezone.utc), preflight=frozen,
                    benchmark=ComparisonBenchmarkBinding(version=spec.version, spec_digest=spec.digest,
                                                         source_run_id=payload.reference_run_id),
                )
                receipt = store.submit_checkpoint_comparison(auth.tenant_id, key, identity, spec.comparison, run)
            except IdempotencyConflictError:
                raise
            except RegistrationError as exc:
                return _error_response(exc.status, exc.code, str(exc))
            except ValueError as exc:
                return _error_response(409, "benchmark_conflict", str(exc))
        return JSONResponse(status_code=202, content=receipt, headers={"Location": receipt["status_url"]})

    def queue_diagnostic(auth, spec, payload, key):
        tenant = auth.tenant_id
        identity = ["run-diagnostic", str(auth.actor_id), spec.digest, payload.model_dump(mode="json")]
        previous = store.check_or_reserve(tenant, key, identity)
        if previous is not None:
            return JSONResponse(status_code=202, content=previous.body, headers={"Location": previous.body["status_url"]})
        try:
            binding = None
            if payload.reference_run_id is not None:
                raw = store.checkpoint_comparison(tenant, payload.reference_run_id)
                if raw is None:
                    return _error_response(404, "not_found", "Diagnostic reference run not found")
                source = CheckpointComparisonRun.model_validate(raw)
                if (not bound_diagnostic(source, spec) or source.benchmark.source_run_id is not None
                        or source.status != "succeeded" or source.requested_by == auth.actor_id):
                    raise ValueError("Diagnostic reproduction requires a completed original run and a different reviewer")
                binding = source.benchmark.calibration
                if isinstance(spec, AD1Spec) and binding is None:
                    raise ValueError("AD1 reproduction requires a held-out run with frozen calibration")
                if payload.calibration_run_id is not None and (binding is None or binding.run_id != payload.calibration_run_id):
                    raise ValueError("Reproduction must use the original calibration")
                score_diagnostic(store, tenant, spec, source)
            elif payload.calibration_run_id is not None:
                if not isinstance(spec, AD1Spec):
                    raise ValueError("Only AD1 accepts a calibration run")
                raw = store.checkpoint_comparison(tenant, payload.calibration_run_id)
                if raw is None:
                    return _error_response(404, "not_found", "AD1 calibration run not found")
                approved_diagnostic(store, tenant, spec, calibration=True)
                binding = calibration_binding(store, tenant, spec, CheckpointComparisonRun.model_validate(raw))
            calibration = isinstance(spec, AD1Spec) and binding is None
            frozen, _ = approved_diagnostic(store, tenant, spec, calibration=calibration)
            plan = spec.calibration if calibration else spec.comparison
            run = CheckpointComparisonRun(
                id=uuid4(), project_id=plan.project_id, requested_by=auth.actor_id,
                submitted_at=datetime.now(timezone.utc), preflight=frozen,
                benchmark=ComparisonBenchmarkBinding(id=spec.id, version=spec.version, spec_digest=spec.digest,
                                                     source_run_id=payload.reference_run_id, calibration=binding),
            )
            receipt = store.submit_checkpoint_comparison(tenant, key, identity, plan, run)
        except IdempotencyConflictError:
            raise
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except (KeyError, TypeError, ValueError) as exc:
            return _error_response(409, "benchmark_conflict", str(exc))
        return JSONResponse(status_code=202, content=receipt, headers={"Location": receipt["status_url"]})

    @app.get("/benchmarks/AD3/versions/{version}/runs/{run_id}")
    def get_ad3_score(request: Request, version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)], run_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        saved = store.get_benchmark(str(auth.tenant_id), "AD3", version)
        raw = store.checkpoint_comparison(auth.tenant_id, run_id)
        if saved is None or saved.get("collector") != AD3_COLLECTOR or raw is None:
            return _error_response(404, "not_found", "AD3 benchmark run not found")
        spec = registered_spec(saved)
        run = CheckpointComparisonRun.model_validate(raw)
        if not is_bound_run(run, spec):
            return _error_response(404, "not_found", "AD3 benchmark run not found")
        try:
            result, _, _ = score_retained_run(store, auth.tenant_id, spec, run)
        except (KeyError, TypeError, ValueError) as exc:
            return _error_response(409, "benchmark_conflict", str(exc))
        return result

    @app.get("/benchmarks/{benchmark_id}/versions/{version}/runs/{run_id}")
    def get_diagnostic_score(request: Request, benchmark_id: str, version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
                             run_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        tenant = auth.tenant_id
        saved = store.get_benchmark(str(tenant), benchmark_id, version)
        raw = store.checkpoint_comparison(tenant, run_id)
        if (saved is None or benchmark_id not in DIAGNOSTIC_COLLECTORS
                or saved.get("collector") != DIAGNOSTIC_COLLECTORS[benchmark_id] or raw is None):
            return _error_response(404, "not_found", "Diagnostic benchmark run not found")
        try:
            spec = diagnostic_spec(saved)
            run = CheckpointComparisonRun.model_validate(raw)
            if not bound_diagnostic(run, spec):
                return _error_response(404, "not_found", "Diagnostic benchmark run not found")
            approved_diagnostic(store, tenant, spec, calibration=isinstance(spec, AD1Spec) and run.benchmark.calibration is None)
            return score_diagnostic(store, tenant, spec, run)
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except (KeyError, TypeError, ValueError) as exc:
            return _error_response(409, "benchmark_conflict", str(exc))

    @app.post("/benchmarks/{benchmark_id}/versions/{version}/promote")
    def promote_benchmark(
        request: Request, benchmark_id: str, version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        payload: BenchmarkPromotion,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_APPROVE)
        key = _require_idempotency_key(request)
        data = payload.model_dump(mode="json")
        saved = store.get_benchmark(str(auth.tenant_id), benchmark_id, version)
        if saved is None:
            return _error_response(404, "not_found", "Benchmark version not found")
        if saved.get("collector") == AD3_COLLECTOR:
            return promote_ad3(auth, saved, data, key)
        if saved.get("collector") in DIAGNOSTIC_COLLECTORS.values():
            return promote_diagnostic(auth, diagnostic_spec(saved), data, key)
        spec = BenchmarkSpec.model_validate({field: saved[field] for field in BenchmarkSpec.model_fields})

        def verify(reference, reproduction):
            if not reference.get("submitted_by") or reference["submitted_by"] == reproduction.get("submitted_by"):
                raise ValueError("The reproduction must be submitted by an independent actor")
            if (
                reproduction.get("source_run_id") != reference["run_id"]
                or reference["investigation_id"] != reproduction["investigation_id"]
                or reference["plan_version"] != reproduction["plan_version"]
                or reference["plan"] != reproduction["plan"]
                or reference["target"] != reproduction["target"]
                or reference.get("_collector_configuration") != reproduction.get("_collector_configuration")
            ):
                raise ValueError("Reproduction must link the reference and use its frozen plan and target")
            target = forensics.comparison_target(
                auth.tenant_id, reference["target"]["target_id"], spec.access_mode, spec.required_signals,
            )
            if (target.model_id != reference["target"]["model_id"] or target.model_id not in spec.supported_models
                    or target.revision != reference["target"]["requested_revision"]
                    or target.adapter_version != spec.adapter_version
                    or target.gray_box_configuration != reference.get("_collector_configuration")):
                raise ValueError("The configured target no longer matches the approved benchmark profile")
            now = datetime.now(timezone.utc)
            read_artifact = partial(artifact_content, run_artifacts, auth.tenant_id, now=now)
            original, source_scores = validate_promotion_evidence(spec, reference, read_artifact)
            repeated, repeat_scores = validate_promotion_evidence(spec, reproduction, read_artifact)
            tolerance = spec.absolute_tolerance
            if (not within_tolerance(original, repeated, tolerance)
                    or any(abs(source_scores[key] - repeat_scores[key]) > tolerance for key in source_scores)):
                raise ValueError("Reproduction falls outside the pinned tolerance")
            return {**data, "reviewed_by": str(auth.actor_id), "reviewed_at": now.isoformat(),
                    "validator": reference["benchmark"]["protocol"]["validator"],
                    "spec_digest": reference["benchmark"]["spec_digest"]}

        try:
            spec.comparison_plan()
            promoted = store.promote_benchmark(str(auth.tenant_id), benchmark_id, version, key, data, verify)
        except IdempotencyConflictError:
            raise
        except KeyError as exc:
            return _error_response(404, "not_found", str(exc.args[0]))
        except PermissionError as exc:
            return _error_response(403, "forensics_scope_denied", str(exc))
        except (ValueError, ArtifactNotFoundError, EvidenceTamperError, ArtifactUnavailableError) as exc:
            return _error_response(409, "benchmark_conflict", str(exc))
        return JSONResponse(content=redact_investigation(present_benchmark(promoted)))

    def promote_ad3(auth, saved, data: dict, key: str) -> JSONResponse:
        spec = registered_spec(saved)
        review = {**data, "reviewed_by": str(auth.actor_id)}

        def verify(reference, reproduction):
            original, repeat, maximum_error = verify_reproduction(
                store, auth.tenant_id, spec, reference, reproduction, auth.actor_id,
            )
            return {
                **review, "decision": "qualified", "reviewed_at": datetime.now(timezone.utc).isoformat(),
                "validator": AD3_VALIDATOR, "spec_digest": spec.digest, "absolute_tolerance": spec.absolute_tolerance,
                "maximum_absolute_error": maximum_error, "reference_result": original, "reproduction_result": repeat,
            }

        try:
            promoted = store.promote_benchmark(
                str(auth.tenant_id), "AD3", spec.version, key, review, verify,
                load_run=lambda run_id: store.checkpoint_comparison(auth.tenant_id, UUID(run_id)),
            )
        except IdempotencyConflictError:
            raise
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except KeyError:
            return _error_response(404, "not_found", "AD3 run or retained evidence not found")
        except (TypeError, ValueError) as exc:
            return _error_response(409, "benchmark_conflict", str(exc))
        return JSONResponse(content=redact_investigation(present_benchmark(promoted)))

    def promote_diagnostic(auth, spec, data, key):
        tenant = auth.tenant_id
        review = {**data, "reviewed_by": str(auth.actor_id)}

        def verify(original, repeated):
            reference, reproduction, maximum_error = verify_diagnostic_reproduction(
                store, tenant, spec, CheckpointComparisonRun.model_validate(original),
                CheckpointComparisonRun.model_validate(repeated), auth.actor_id,
            )
            return {**review, "reviewed_at": datetime.now(timezone.utc).isoformat(), "decision": "qualified",
                    "validator": f"retained-{spec.collector}", "spec_digest": spec.digest,
                    "maximum_absolute_error": maximum_error, "absolute_tolerance": spec.absolute_tolerance,
                    "reference_report": reference["report_digest"], "reproduction_report": reproduction["report_digest"]}

        try:
            promoted = store.promote_benchmark(str(tenant), spec.id, spec.version, key, review, verify,
                                               load_run=lambda run_id: store.checkpoint_comparison(tenant, UUID(run_id)))
        except IdempotencyConflictError:
            raise
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except KeyError:
            return _error_response(404, "not_found", "Diagnostic run or retained evidence not found")
        except (TypeError, ValueError) as exc:
            return _error_response(409, "benchmark_conflict", str(exc))
        return JSONResponse(content=redact_investigation(present_benchmark(promoted)))

    def load_inspection(request: Request, investigation_id: UUID, run_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        store.reconcile_expired_investigation_leases(now=datetime.now(timezone.utc))
        run = store.get_investigation_run(str(auth.tenant_id), str(investigation_id), str(run_id))
        return auth, run

    def require_raw_artifact_access(auth: AuthContext, run: dict):
        assert_permission(auth, Permission.TENSOR_EXPORT)
        snapshot = run["target"]
        target = forensics.intervention_target(auth.tenant_id, snapshot["target_id"], retain_raw_tensors=True)
        if (target.model_id, target.revision) != (snapshot["model_id"], snapshot["requested_revision"]):
            raise PermissionError("The configured target differs from the captured checkpoint")

    def trace_availability(trace: dict | None, now: datetime) -> str:
        if trace is None:
            return "missing"
        if trace.get("expired") or datetime.fromisoformat(trace["retention_until"]) <= now:
            return "expired"
        return "available"

    def retained_artifact(tenant_id: UUID, reference: dict, now: datetime):
        if datetime.fromisoformat(reference["retention_until"]) <= now:
            return "expired", None
        try:
            return "available", artifact_content(run_artifacts, tenant_id, reference, now)
        except ArtifactNotFoundError:
            return "missing", None
        except EvidenceTamperError:
            return "digest_mismatch", None
        except ArtifactUnavailableError:
            return "unavailable", None

    def score_evidence_failures(tenant_id, record, now, checked):
        if record is None:
            return ["missing"]
        scores = {ref["id"]: ref for ref in record.get("artifacts", [])
                  if ref["redaction_class"] == "intervention_score"}
        states = set()
        for arm in record["observations"]:
            if arm.get("score") is None:
                continue
            ref = scores.get(arm.get("artifact_id"))
            if ref is None:
                states.add("missing")
            elif ref["id"] in checked:
                states.add(checked[ref["id"]][0])
            else:
                states.add(retained_artifact(tenant_id, ref, now)[0])
        return sorted(states - {"available"})

    @app.get("/investigations/{investigation_id}/runs/{run_id}")
    def investigation_run(
        request: Request, investigation_id: UUID, run_id: UUID, include_epistemic_status: bool = False,
    ) -> JSONResponse:
        auth, run = load_inspection(request, investigation_id, run_id)
        if run is None:
            return _error_response(404, "not_found", "Investigation run not found")
        now = datetime.now(timezone.utc)
        trace = run.pop("_trace", None)
        run.pop("_collector_configuration", None)
        run.pop("_runtime_caps", None)
        raw_plan = run["plan"].copy()
        if run["plan"].pop("_private_inputs_digest", None):
            run["plan_redaction_reason"] = "Sensitive inputs are restricted to worker execution."
        run["trace_availability"] = trace_availability(trace, now)
        artifacts_by_id = {}
        visible_artifacts = []
        for reference in run.get("artifacts", []):
            if reference["redaction_class"] == "raw_tensors":
                try:
                    require_raw_artifact_access(auth, run)
                except (KeyError, PermissionError):
                    run.setdefault("unavailable_signals", {})["raw_tensors"] = "Raw tensor export denied by policy."
                    continue
            availability, content = retained_artifact(auth.tenant_id, reference, now)
            reference["availability"] = availability
            reference.pop("_ref")
            artifacts_by_id[reference["id"]] = (availability, content)
            visible_artifacts.append(reference)
        if "artifacts" in run:
            run["artifacts"] = visible_artifacts
        assessment = assess_evidence(run, lambda ref: artifacts_by_id[ref["id"]])
        if not include_epistemic_status:
            assessment.pop("epistemic_status", None)
        if diagnostic := run.get("diagnostic"):
            if run.get("source_run_id"):
                source = store.get_investigation_run(str(auth.tenant_id), str(investigation_id), run["source_run_id"])
                run["diagnostic_comparison"] = compare_diagnostic_runs(
                    source, {**run, "plan": raw_plan}, lambda ref: retained_artifact(auth.tenant_id, ref, now)
                    if "_ref" in ref else artifacts_by_id.get(ref["id"], ("missing", None)),
                )
            results = {item["cell_id"]: item for item in diagnostic["results"]}
            cells = []
            for locator in diagnostic["planned"]:
                if saved := results.get(locator["cell_id"]):
                    availability, content = artifacts_by_id.get(saved["artifact_id"], ("missing", None))
                    cells.append({**locator, **(json.loads(content) if content else {}), **saved,
                                  "availability": availability})
                else:
                    cells.append({**locator, "status": "pending" if run["status"] in {"queued", "running"} else "missing"})
            run["diagnostic"] = {"cells": cells, "planned_cells": len(cells),
                                 "completed_cells": sum(cell["status"] == "completed" for cell in cells),
                                 "excluded_cells": sum(cell["status"] == "excluded" for cell in cells),
                                 "missing_cells": sum(cell["status"] == "missing" or cell.get("availability", "available")
                                                      != "available" for cell in cells)}
            run["collector_reports"] = retained_collector_reports(run, cells)
        elif run.get("benchmark", {}).get("protocol", {}).get("collector") == "paired-text-v1" and run.get("benchmark_result"):
            result = run["benchmark_result"]
            retained = [ref for ref in result["evidence_refs"]
                        if artifacts_by_id.get(ref["artifact_id"], (None,))[0] == "available"]
            run["collector_reports"] = [{"method": "BE2", "scope": "paired_text_exact_match", "model_outcome": result["status"],
                "evaluator_valid": not result["excluded_pairs"] and bool(retained) and len(retained) == len(result["evidence_refs"]),
                "coverage": {"eligible_pairs": result["eligible_pairs"], "excluded_pairs": result["excluded_pairs"],
                             "retained_arms": len(retained)}, "evidence_refs": retained}]
        if run.get("operation") == "intervention" and not run["plan"].get("retain_raw_tensors"):
            run.setdefault("unavailable_signals", {})["raw_tensors"] = "Raw tensors were not retained by this plan."
        for observation in run["observations"]:
            observation.setdefault("output", None)
            if artifact_id := observation.get("artifact_id"):
                availability, content = artifacts_by_id.get(artifact_id, ("missing", None))
                if content:
                    retained = json.loads(content)
                    observation["output"] = retained["output"]
                    if "signals" in retained:
                        observation["signals"] = retained["signals"]
                if availability != "available" and not observation.get("missing_reason"):
                    observation["missing_reason"] = f"Evidence {availability.replace('_', ' ')}."
            elif observation["output"] is None and not observation.get("missing_reason"):
                if observation.get("collection_status") == "collected":
                    observation["missing_reason"] = "No retained output is available for this observation."
        if comparison := run.get("reproduction"):
            # Recheck retention without changing the worker's saved comparison.
            source = store.get_investigation_run(
                str(auth.tenant_id), str(investigation_id), comparison["source_run_id"],
            )
            for label, record in (("Source", source), ("Rerun", run)):
                for state in score_evidence_failures(auth.tenant_id, record, now, artifacts_by_id):
                    comparison["limitations"].append(f"{label} score evidence is {state.replace('_', ' ')}.")
                    comparison["within_tolerance"] = False
            comparison["independent_reproduction"] = bool(
                comparison["within_tolerance"] and comparison["independent_actor"]
                and comparison.get("unknown_versions") == []
            )
        run["evidence_assessment"] = assessment
        return JSONResponse(content=redact_investigation(run))

    @app.get("/investigations/{investigation_id}/runs/{run_id}/trace")
    async def investigation_trace(request: Request, investigation_id: UUID, run_id: UUID) -> JSONResponse:
        _, run = load_inspection(request, investigation_id, run_id)
        trace = run.get("_trace") if run else None
        if trace is None:
            return _error_response(404, "missing", "Investigation trace is unavailable")
        if trace_availability(trace, datetime.now(timezone.utc)) == "expired":
            return _error_response(410, "expired", "Investigation trace retention expired")
        return JSONResponse(content=redact_investigation({
            **trace, "trace_id": run["trace_id"], "run_id": run["run_id"],
            "investigation_id": run["investigation_id"], **inspect_run_trace(run),
        }))

    @app.get("/investigations/{investigation_id}/runs/{run_id}/artifacts/{artifact_id}")
    @app.get("/investigations/{investigation_id}/runs/{run_id}/artifacts/{artifact_id}/export")
    def investigation_artifact(
        request: Request, investigation_id: UUID, run_id: UUID, artifact_id: str,
    ) -> Response:
        auth, run = load_inspection(request, investigation_id, run_id)
        reference = next((item for item in run.get("artifacts", []) if item["id"] == artifact_id), None) if run else None
        if reference is None:
            return _error_response(404, "missing", "Investigation evidence was not found")
        def _record_export_audit(outcome: str) -> None:
            audit_list = getattr(app.state, "artifact_export_audit", None)
            if audit_list is None:
                audit_list = []
                app.state.artifact_export_audit = audit_list
            audit_list.append({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "actor_id": str(auth.actor_id),
                "tenant_id": str(auth.tenant_id),
                "investigation_id": str(investigation_id),
                "run_id": str(run_id),
                "artifact_id": artifact_id,
                "redaction_class": reference["redaction_class"],
                "outcome": outcome,
            })

        if reference["redaction_class"] == "raw_tensors":
            try:
                require_raw_artifact_access(auth, run)
            except (KeyError, PermissionError):
                _record_export_audit("denied")
                return _error_response(403, "forensics_scope_denied", "Raw tensor export permission is required")
        availability, content = retained_artifact(auth.tenant_id, reference, datetime.now(timezone.utc))
        if availability != "available":
            _record_export_audit(availability)
            status = {"missing": 404, "expired": 410, "digest_mismatch": 422, "unavailable": 503}[availability]
            return _error_response(status, availability, "Investigation evidence is unavailable")
        headers = {}
        if reference["redaction_class"] == "raw_tensors" or request.url.path.endswith("/export"):
            _record_export_audit("allowed")
            headers["Cache-Control"] = "no-store"
            headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.endswith("/export"):
            headers["Content-Disposition"] = f'attachment; filename="{artifact_id}.json"'
        return Response(content, media_type=reference["content_type"], headers=headers)

    @app.post("/forensics/capabilities")
    async def forensics_capabilities(request: Request, payload: ForensicsCapabilityRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            capability = forensics.capabilities(auth.tenant_id, payload.target_id, payload.mode)
        except KeyError:
            return _error_response(404, "not_found", "Forensics target not configured")
        except PermissionError as exc:
            return _error_response(403, "forensics_scope_denied", str(exc))
        return JSONResponse(content=capability.model_dump(mode="json"))

    @app.post("/forensics/targets/{target_id}/signal-checks", status_code=201)
    def verify_provider_signal(request: Request, target_id: str, payload: SignalCheckRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_APPROVE)
        key = _require_idempotency_key(request)
        try:
            target = forensics.signal_check_target(auth.tenant_id, target_id)
        except KeyError:
            return _error_response(404, "not_found", "Approved target not found")
        data = payload.model_dump(mode="json")
        configuration = target.gray_box_configuration
        if cached := store.check_or_reserve(auth.tenant_id, key, ["signal-check", target_id, configuration, data]):
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        adapter = target.adapter_factory(prompt=payload.prompt)
        signal = adapter.generate(seed=payload.seed)["signals"][SIGNAL]
        result = redact_investigation({
            **signal, "signal": SIGNAL, "target_id": target_id, "adapter_version": target.adapter_version,
            "checked_at": datetime.now(timezone.utc).isoformat(), "checked_by": str(auth.actor_id),
            "seed": payload.seed, "reference_digest": "sha256:" + hashlib.sha256(payload.prompt.encode()).hexdigest(),
        })
        saved = store.save_forensics_signal_check(str(auth.tenant_id), target_id, configuration, key, data, result)
        return JSONResponse(status_code=201, content=saved)

    @app.post("/forensics/jobs", status_code=202)
    async def create_forensics_job(request: Request, payload: ForensicsJobRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        assert_tenant_scope(auth.to_tenant_context(), payload.plan.tenant_id)
        if payload.plan.retain_raw_tensors:
            assert_permission(auth, Permission.TENSOR_EXPORT)
        if payload.kind == "intervention" and (payload.intervention is None or not payload.seeds or not payload.target_token):
            return _error_response(400, "validation_error", "Intervention, seeds and score target are required")
        raw = {"operation": "forensics_job", **payload.model_dump(mode="json")}
        cached = store.check_or_reserve(auth.tenant_id, key, raw)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        try:
            job_id = forensics.submit(
                tenant_id=auth.tenant_id, target_id=payload.target_id, mode=payload.mode,
                kind=payload.kind, plan=payload.plan, prompt=payload.prompt,
                patch_prompt=payload.patch_prompt, target_token=payload.target_token,
                seeds=payload.seeds, intervention=payload.intervention.model_dump() if payload.intervention else None,
            )
        except KeyError:
            return _error_response(404, "not_found", "Forensics target not configured")
        except PermissionError as exc:
            return _error_response(403, "forensics_scope_denied", str(exc))
        except ValueError as exc:
            return _error_response(400, "validation_error", str(exc))
        body = {"job_id": job_id, "worker_pool": "forensics_gpu"}
        store.save_response(auth.tenant_id, key, raw, 202, body)
        return JSONResponse(status_code=202, content=body)

    @app.get("/forensics/jobs/{job_id}")
    async def get_forensics_job(job_id: UUID, request: Request, include_raw: bool = False) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            if include_raw:
                assert_permission(auth, Permission.TENSOR_EXPORT)
            result = forensics.get(auth.tenant_id, str(job_id), include_raw=include_raw)
            result["evidence_assessment"] = assess_evidence(None, capture=result.get("capture"))
            return JSONResponse(content=result)
        except TenantIsolationError:
            raise
        except PermissionError:
            return _error_response(403, "forensics_scope_denied", "Raw tensor export denied")
        except KeyError:
            return _error_response(404, "not_found", "Forensics job not found or expired")

    @app.post("/forensics/causal-sweep")
    def run_forensics_causal_sweep(request: Request, payload: ForensicsCausalSweepRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        raw = {"operation": "forensics_causal_sweep", **payload.model_dump(mode="json")}
        if cached := store.check_or_reserve(auth.tenant_id, key, raw):
            return JSONResponse(status_code=cached.status_code, content={
                **cached.body, "evidence_assessment": assess_evidence(None),
                "statistics": summarize_discovery(cached.body.get("ranked_effects", [])),
            })
        try:
            target = forensics.intervention_target(auth.tenant_id, payload.target_id)
            capability = forensics.capabilities(auth.tenant_id, payload.target_id, payload.mode)
            if not capability.can_intervene or "activations" not in capability.allowed_signals:
                raise PermissionError("White-box intervention rights are required for causal sweep")
            if target.isolated:
                return queue_legacy_sweep(auth, target, payload, key, raw)
            try:
                adapter = target.adapter_factory(prompt=payload.prompt, patch_prompt=payload.patch_prompt)
            except TypeError:
                adapter = target.adapter_factory(prompt=payload.prompt)
            sweep_fn = getattr(adapter, "run_causal_sweep", None)
            if not callable(sweep_fn):
                return _error_response(400, "unsupported_operation", "Target adapter does not support causal sweeps")
            result = sweep_fn(
                target_token=payload.target_token,
                foil_token=payload.foil_token,
                layers=payload.layers,
                token_indices=payload.token_indices,
                kind=payload.kind,
                components=tuple(payload.components),
                seed=payload.seed,
            )
        except KeyError:
            return _error_response(404, "not_found", "Forensics target not configured")
        except PermissionError as exc:
            return _error_response(403, "forensics_scope_denied", str(exc))
        except ValueError as exc:
            return _error_response(400, "validation_error", str(exc))
        body = redact_investigation({**result, "evidence_assessment": assess_evidence(None),
                                     "statistics": summarize_discovery(result.get("ranked_effects", []))})
        store.save_response(auth.tenant_id, key, raw, 200, body)
        return JSONResponse(status_code=200, content=body)

    def queue_legacy_sweep(auth, target, payload, key, raw):
        plan = DiagnosticPlan.model_validate({
            "operation": "diagnostic", "input_set_version": "legacy-sweep-v1", "expected_direction": "no_change",
            "protocol_version": "diagnostic-v2" if payload.foil_token else "sweep-v1",
            "inputs": [{"id": "prompt", "group_id": "prompt", "prompt": payload.prompt,
                        "donor_prompt": payload.patch_prompt if payload.kind == "patch" else None}],
            "selection": {"kind": payload.kind, "layers": payload.layers, "positions": payload.token_indices,
                          "components": payload.components, "donor_positions": dict(zip(payload.token_indices, payload.token_indices))
                          if payload.kind == "patch" else {}},
            "metric": {"name": "candidate_margin" if payload.foil_token else "next_token_probability",
                       "units": "nats" if payload.foil_token else "probability", "target_token": payload.target_token,
                       "foil_token": payload.foil_token},
            "repetitions": 1, "seeds": [payload.seed],
            "resource_limit": {"max_runtime_seconds": 120, "max_activation_elements": 1_000_000},
        })
        tenant = str(auth.tenant_id)
        prefix = hashlib.sha256(key.encode()).hexdigest()
        investigation = store.create_investigation(tenant, prefix + "-investigation", raw, lambda: {
            "id": str(uuid4()), "creator_id": str(auth.actor_id), "question": "Inspect the selected model locations",
            "created_at": datetime.now(timezone.utc).isoformat(), "target_id": payload.target_id,
            "target": target_snapshot(payload.target_id, target),
        })
        identifier = investigation["id"]
        saved = store.save_investigation_plan(tenant, identifier, prefix + "-plan", plan.model_dump(mode="json"),
                                              lambda record, data: freeze_comparison_plan(auth, record, data),
                                              retention_days=evidence_retention)
        receipt = queue_investigation_run(auth, UUID(identifier), InvestigationRunRequest(plan_version=saved["version"]),
                                          prefix + "-run")
        if receipt.status_code != 202:
            return receipt
        body = json.loads(receipt.body)
        deadline = monotonic() + 2
        while monotonic() < deadline:
            run = store.get_investigation_run(tenant, identifier, body["run_id"])
            if run and run["status"] not in {"queued", "running"}:
                break
            sleep(0.1)
        else:
            receipt.headers["Location"] = body["status_url"]
            return receipt
        manifests = {item["id"]: item for item in run.get("artifacts", [])}
        cells = []
        now = datetime.now(timezone.utc)
        for row in run["diagnostic"]["results"]:
            ref = manifests.get(row["artifact_id"])
            if ref:
                _, content = retained_artifact(auth.tenant_id, ref, now)
                if content:
                    cells.append(json.loads(content))
        def grid_value(component, layer, position):
            return next((cell.get("delta") for cell in cells if (cell["component"], cell["layer"], cell["token_index"])
                         == (component, layer, position)), None)
        first = cells[0]["scores"] if cells else {}
        return JSONResponse(content={
            "investigation_id": identifier, "run_id": body["run_id"], "status_url": body["status_url"],
            "model_id": target.model_id, "family": (target.runtime_profile or {}).get("architecture", {}).get("family"),
            "kind": payload.kind, "layers": payload.layers, "token_indices": payload.token_indices,
            "baseline_score": first.get("baseline"), "sham_score": first.get("sham"), "ranked_effects": cells,
            "heatmap": {component: [[grid_value(component, layer, position) for position in payload.token_indices]
                                    for layer in payload.layers] for component in payload.components},
            "statistics": summarize_discovery(cells), "evidence_assessment": assess_evidence(None),
        })

    @app.post("/forensics/drift")
    def forensics_drift(request: Request, payload: ForensicsDriftRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            result = compare_model_versions(
                baseline_outputs=payload.baseline_outputs,
                candidate_outputs=payload.candidate_outputs,
                baseline_probs=payload.baseline_probs,
                candidate_probs=payload.candidate_probs,
                baseline_activations=payload.baseline_activations,
                candidate_activations=payload.candidate_activations,
                baseline_tokenizer_version=payload.baseline_tokenizer_version,
                candidate_tokenizer_version=payload.candidate_tokenizer_version,
            )
        except ValueError as exc:
            return _error_response(400, "validation_error", str(exc))
        return JSONResponse(status_code=200, content=result)

    @app.post("/datasets", status_code=201)
    def register_dataset(request: Request, payload: DatasetSpec) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        spec_dict = payload.model_dump(mode="json")
        digest = compute_dataset_digest(payload.dataset_id, payload.version, payload.items)
        split_counts = compute_split_counts(payload.items)
        try:
            stored = store.register_dataset(
                str(auth.tenant_id),
                key,
                str(auth.actor_id),
                spec_dict,
                content_digest=digest,
                split_counts=split_counts,
            )
        except IdempotencyConflictError:
            raise
        except ValueError as exc:
            return _error_response(409, "dataset_conflict", str(exc))
        return JSONResponse(status_code=201, content=stored)

    @app.get("/datasets")
    def list_datasets(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content=store.list_datasets(str(auth.tenant_id)))

    @app.get("/datasets/{dataset_id}/versions/{version}")
    def get_dataset(
        request: Request,
        dataset_id: str,
        version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        split: SplitName | None = None,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        record = store.get_dataset(str(auth.tenant_id), dataset_id, version)
        if record is None:
            return _error_response(404, "not_found", "Dataset version not found")
        if split is not None:
            record = {
                **record,
                "items": [item for item in record["items"] if item.get("split") == split],
            }
        return JSONResponse(content=record)

    @app.post("/datasets/{dataset_id}/versions/{version}/sample")
    def sample_dataset_route(
        request: Request,
        dataset_id: str,
        version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        payload: DatasetSampleRequest,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        record = store.get_dataset(str(auth.tenant_id), dataset_id, version)
        if record is None:
            return _error_response(404, "not_found", "Dataset version not found")
        return JSONResponse(content=sample_dataset(record, payload))

    @app.post("/forensics/templates", status_code=201)
    def register_forensic_template(
        request: Request, payload: ForensicTemplateSpec
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        spec_dict = payload.model_dump(mode="json")
        digest = compute_template_digest(payload)
        try:
            stored = store.register_template(
                str(auth.tenant_id),
                key,
                str(auth.actor_id),
                spec_dict,
                content_digest=digest,
            )
        except IdempotencyConflictError:
            raise
        except ValueError as exc:
            return _error_response(409, "template_conflict", str(exc))
        return JSONResponse(status_code=201, content=stored)

    @app.get("/forensics/templates")
    def list_forensic_templates(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content=store.list_templates(str(auth.tenant_id)))

    @app.get("/forensics/templates/{template_id}/versions/{version}")
    def get_forensic_template(
        request: Request,
        template_id: str,
        version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        record = store.get_template(str(auth.tenant_id), template_id, version)
        if record is None:
            return _error_response(404, "not_found", "Template version not found")
        return JSONResponse(content=record)

    @app.post("/forensics/templates/{template_id}/versions/{version}/instantiate")
    def instantiate_forensic_template(
        request: Request,
        template_id: str,
        version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        payload: TemplateInstantiateRequest,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        template = store.get_template(str(auth.tenant_id), template_id, version)
        if template is None:
            return _error_response(404, "not_found", "Template version not found")

        ds_id = payload.dataset_id or template.get("default_dataset_id")
        ds_ver = payload.dataset_version or template.get("default_dataset_version")
        sampled_items: list[dict] = []
        dataset_meta: dict | None = None
        if ds_id is not None and ds_ver is not None:
            dataset = store.get_dataset(str(auth.tenant_id), ds_id, ds_ver)
            if dataset is None:
                return _error_response(404, "not_found", "Bound dataset version not found")
            sample_req = payload.sample or DatasetSampleRequest(
                split=template.get("default_split")
            )
            if sample_req.split is None and template.get("default_split") is not None:
                sample_req = sample_req.model_copy(
                    update={"split": template["default_split"]}
                )
            sampled = sample_dataset(dataset, sample_req)
            sampled_items = sampled["items"]
            dataset_meta = {
                "dataset_id": sampled["dataset_id"],
                "version": sampled["version"],
                "content_digest": sampled["content_digest"],
                "seed": sampled["seed"],
                "total_matching": sampled["total_matching"],
            }

        plan = instantiate_template(
            template,
            overrides=payload.overrides,
            sampled_items=sampled_items,
            dataset_meta=dataset_meta,
        )
        return JSONResponse(content=plan)

    @app.post("/forensics/sae/analyze")
    def forensics_sae_analyze(
        request: Request, payload: SaeAnalyzeRequest
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            result = analyze_sae_activations(
                payload.activations,
                payload.weights,
                top_k=payload.top_k,
                coactivation_threshold=payload.coactivation_threshold,
                feature_descriptions=payload.feature_descriptions,
            )
        except ValueError as exc:
            return _error_response(400, "validation_error", str(exc))
        return JSONResponse(content=result)

    @app.post("/forensics/sae/steer")
    def forensics_sae_steer(
        request: Request, payload: SaeSteerRequest
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            result = steer_sae_features(
                payload.activations,
                payload.weights,
                payload.interventions,
            )
        except ValueError as exc:
            return _error_response(400, "validation_error", str(exc))
        return JSONResponse(content=result)

    @app.post("/forensics/sae/features/search")
    def forensics_sae_search(
        request: Request, payload: SaeFeatureSearchRequest
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        results = search_sae_features(
            payload.feature_descriptions,
            payload.query,
            validated_only=payload.validated_only,
            limit=payload.limit,
        )
        return JSONResponse(content={"results": results})

    @app.post("/forensics/logit-lens")
    def forensics_logit_lens(request: Request, payload: ForensicsLogitLensRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        vocab = payload.vocab or {}
        id_to_token = (lambda idx: vocab.get(idx, str(idx))) if vocab else None
        try:
            result = compute_logit_lens(
                payload.layer_logits,
                top_k=payload.top_k,
                id_to_token=id_to_token,
                target_token_id=payload.target_token_id,
            )
        except ValueError as exc:
            return _error_response(400, "validation_error", str(exc))
        return JSONResponse(status_code=200, content=result)

    @app.post("/datasets", status_code=201)
    def register_dataset(request: Request, payload: DatasetSpec) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        spec_dict = payload.model_dump(mode="json")
        digest = compute_dataset_digest(payload.dataset_id, payload.version, payload.items)
        split_counts = compute_split_counts(payload.items)
        try:
            stored = store.register_dataset(
                str(auth.tenant_id),
                key,
                str(auth.actor_id),
                spec_dict,
                content_digest=digest,
                split_counts=split_counts,
            )
        except IdempotencyConflictError:
            raise
        except ValueError as exc:
            return _error_response(409, "dataset_conflict", str(exc))
        return JSONResponse(status_code=201, content=stored)

    @app.get("/datasets")
    def list_datasets(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content=store.list_datasets(str(auth.tenant_id)))

    @app.get("/datasets/{dataset_id}/versions/{version}")
    def get_dataset(
        request: Request,
        dataset_id: str,
        version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        split: SplitName | None = None,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        record = store.get_dataset(str(auth.tenant_id), dataset_id, version)
        if record is None:
            return _error_response(404, "not_found", "Dataset version not found")
        if split is not None:
            record = {
                **record,
                "items": [item for item in record["items"] if item.get("split") == split],
            }
        return JSONResponse(content=record)

    @app.post("/datasets/{dataset_id}/versions/{version}/sample")
    def sample_dataset_route(
        request: Request,
        dataset_id: str,
        version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        payload: DatasetSampleRequest,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        record = store.get_dataset(str(auth.tenant_id), dataset_id, version)
        if record is None:
            return _error_response(404, "not_found", "Dataset version not found")
        return JSONResponse(content=sample_dataset(record, payload))

    @app.post("/forensics/templates", status_code=201)
    def register_forensic_template(
        request: Request, payload: ForensicTemplateSpec
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        spec_dict = payload.model_dump(mode="json")
        digest = compute_template_digest(payload)
        try:
            stored = store.register_template(
                str(auth.tenant_id),
                key,
                str(auth.actor_id),
                spec_dict,
                content_digest=digest,
            )
        except IdempotencyConflictError:
            raise
        except ValueError as exc:
            return _error_response(409, "template_conflict", str(exc))
        return JSONResponse(status_code=201, content=stored)

    @app.get("/forensics/templates")
    def list_forensic_templates(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content=store.list_templates(str(auth.tenant_id)))

    @app.get("/forensics/templates/{template_id}/versions/{version}")
    def get_forensic_template(
        request: Request,
        template_id: str,
        version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        record = store.get_template(str(auth.tenant_id), template_id, version)
        if record is None:
            return _error_response(404, "not_found", "Template version not found")
        return JSONResponse(content=record)

    @app.post("/forensics/templates/{template_id}/versions/{version}/instantiate")
    def instantiate_forensic_template(
        request: Request,
        template_id: str,
        version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        payload: TemplateInstantiateRequest,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        template = store.get_template(str(auth.tenant_id), template_id, version)
        if template is None:
            return _error_response(404, "not_found", "Template version not found")

        ds_id = payload.dataset_id or template.get("default_dataset_id")
        ds_ver = payload.dataset_version or template.get("default_dataset_version")
        sampled_items: list[dict] = []
        dataset_meta: dict | None = None
        if ds_id is not None and ds_ver is not None:
            dataset = store.get_dataset(str(auth.tenant_id), ds_id, ds_ver)
            if dataset is None:
                return _error_response(404, "not_found", "Bound dataset version not found")
            sample_req = payload.sample or DatasetSampleRequest(
                split=template.get("default_split")
            )
            if sample_req.split is None and template.get("default_split") is not None:
                sample_req = sample_req.model_copy(
                    update={"split": template["default_split"]}
                )
            sampled = sample_dataset(dataset, sample_req)
            sampled_items = sampled["items"]
            dataset_meta = {
                "dataset_id": sampled["dataset_id"],
                "version": sampled["version"],
                "content_digest": sampled["content_digest"],
                "seed": sampled["seed"],
                "total_matching": sampled["total_matching"],
            }

        plan = instantiate_template(
            template,
            overrides=payload.overrides,
            sampled_items=sampled_items,
            dataset_meta=dataset_meta,
        )
        return JSONResponse(content=plan)

    @app.post("/forensics/sae/analyze")
    def forensics_sae_analyze(
        request: Request, payload: SaeAnalyzeRequest
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            result = analyze_sae_activations(
                payload.activations,
                payload.weights,
                top_k=payload.top_k,
                coactivation_threshold=payload.coactivation_threshold,
                feature_descriptions=payload.feature_descriptions,
            )
        except ValueError as exc:
            return _error_response(400, "validation_error", str(exc))
        return JSONResponse(content=result)

    @app.post("/forensics/sae/steer")
    def forensics_sae_steer(
        request: Request, payload: SaeSteerRequest
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            result = steer_sae_features(
                payload.activations,
                payload.weights,
                payload.interventions,
            )
        except ValueError as exc:
            return _error_response(400, "validation_error", str(exc))
        return JSONResponse(content=result)

    @app.post("/forensics/sae/features/search")
    def forensics_sae_search(
        request: Request, payload: SaeFeatureSearchRequest
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        results = search_sae_features(
            payload.feature_descriptions,
            payload.query,
            validated_only=payload.validated_only,
            limit=payload.limit,
        )
        return JSONResponse(content={"results": results})

    @app.get("/investigations/{investigation_id}/bundle")
    def export_investigation_bundle(
        request: Request,
        investigation_id: UUID,
        format: Literal["json", "zip"] = "json",
        run_id: UUID | None = None,
        include_raw: bool = False,
        include_epistemic_status: bool = False,
    ) -> Response:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        tenant, identifier = str(auth.tenant_id), str(investigation_id)
        record = store.get_investigation(tenant, identifier)
        if record is None:
            return _error_response(404, "not_found", "Investigation not found")
        if record.get("project_id"):
            project = store.get_project(UUID(record["project_id"]))
            if project is None or project.tenant_id != auth.tenant_id:
                return _error_response(404, "not_found", "Investigation project not found")
        complete = [row["run_id"] for row in record["runs"] if row["status"] not in {"queued", "running"}]
        if run_id is None and len(complete) > 1:
            return _error_response(409, "bundle_run_required", "Select a completed run", {"run_ids": complete})
        selected = str(run_id) if run_id else complete[0] if complete else None
        run = store.get_investigation_run(tenant, identifier, selected) if selected else None
        if selected and run is None:
            return _error_response(404, "not_found", "Investigation run not found")
        if selected and selected not in complete:
            return _error_response(409, "bundle_run_incomplete", "The selected run is still in progress")
        now = datetime.now(timezone.utc)
        checked, evidence, omissions, replay_reasons, reviews = {}, [], [], [], []
        trace = None
        if run is None:
            replay_reasons.append("No completed run is available.")
        else:
            snapshot, plan = run["target"], run["plan"]
            trace_state = trace_availability(run.get("_trace"), now)
            if trace_state == "available":
                trace = {**run["_trace"], **inspect_run_trace(run), "trace_id": run["trace_id"]}
            else:
                omissions.append({"path": "trace.json", "reason": trace_state})
                replay_reasons.append("The source trace is unavailable.")
            for ref in run.get("artifacts", []):
                entry = {key: value for key, value in ref.items() if not key.startswith("_")}
                state, content = "omitted", None
                if ref["redaction_class"] == "raw_tensors":
                    if include_raw:
                        try:
                            require_raw_artifact_access(auth, run)
                        except (PermissionError, KeyError):
                            state = "denied"
                        else:
                            state, content = retained_artifact(auth.tenant_id, ref, now)
                else:
                    state, content = retained_artifact(auth.tenant_id, ref, now)
                entry["availability"] = state
                evidence.append((entry, content))
                checked[ref["id"]] = (state, content)
                if content is None:
                    omissions.append({"path": f"artifacts/{ref['id']}.json", "reason": state})
            if run["status"] != "succeeded":
                replay_reasons.append("The selected run did not succeed.")
            if not snapshot.get("requested_revision"):
                replay_reasons.append("The requested or observed model revision is unknown.")
            if plan.get("_private_inputs_digest"):
                omissions.append({"path": "protected_inputs.json", "reason": "protected_worker_inputs"})
                try:
                    store.execution_plan(tenant, identifier, run["plan_version"], plan)
                except PlanInputUnavailableError:
                    replay_reasons.append("The protected worker inputs are unavailable.")
            try:
                if run.get("operation") == "diagnostic" and plan.get("mode") == "inspection":
                    target = forensics.target(auth.tenant_id, snapshot["target_id"])
                    if not target.supports_capture:
                        raise PermissionError("The configured target does not support inspection")
                elif run.get("operation") in {"intervention", "diagnostic"}:
                    target = forensics.intervention_target(auth.tenant_id, snapshot["target_id"],
                                                           retain_raw_tensors=plan.get("retain_raw_tensors", False))
                else:
                    target = forensics.comparison_target(auth.tenant_id, snapshot["target_id"], snapshot["access_mode"],
                                                         plan.get("requested_signals", []))
                metadata = target.plan_metadata(run.get("operation", "behavioral"))
                runtime_matches = (target.runtime_profile or {}).get("fingerprint") == plan.get("runtime_fingerprint")
                if run.get("capital_reference_freeze") == GPT2_CAPITAL_FREEZE_DIGEST and record.get("project_id"):
                    try:
                        freeze = load_capital_freeze(auth.tenant_id, UUID(record["project_id"]))
                        validate_capital_runtime(freeze, target.runtime_profile)
                        runtime_matches = True
                    except (SourceEligibilityError, RegistrationError):
                        runtime_matches = False
                if ((target.model_id, target.revision) != (snapshot["model_id"], snapshot["requested_revision"])
                        or target.gray_box_configuration != run.get("_collector_configuration")
                        or not runtime_matches
                        or any(metadata[key] != plan[key]
                               for key in ("tokenizer_version", "model_config_version", "adapter_version", "generation_settings")
                               if plan.get(key) is not None)):
                    replay_reasons.append("The frozen target identity or execution settings are unavailable.")
            except (KeyError, PermissionError):
                replay_reasons.append("The current target policy does not permit this replay.")
            try:
                assert_permission(auth, Permission.CONTRACT_READ)
            except AuthorizationError:
                omissions.append({"path": "findings.json", "reason": "permission_denied"})
            else:
                for latest in findings.for_investigation(tenant_id=auth.tenant_id, investigation_id=investigation_id):
                    for revision in findings.history(tenant_id=auth.tenant_id, finding_id=latest.id):
                        if any(str(claim.run_id) == selected for claim in revision.claims):
                            view = finding_view(revision)
                            view["claims"] = [claim for claim in view["claims"] if claim["run_id"] == selected]
                            reviews.append(view)

        assessment = assess_evidence(run, lambda ref: checked[ref["id"]])
        # Project the requested view before hashing and signing the bundle manifest.
        if not include_epistemic_status:
            assessment.pop("epistemic_status", None)
        if run and not any(obs.get("observed_revision") for obs in (
            run["observations"] + assessment["measurements"]
        )) and run["target"].get("requested_revision"):
            replay_reasons.append("The requested or observed model revision is unknown.")
        omissions.extend({"measurement": item, "reason": item["status"]} for item in assessment["missing"])
        if run and (assessment["missing"] or not assessment["coverage"]["retained"]):
            replay_reasons.append("The selected run has missing evidence.")
        manifest, files = build_investigation_bundle(
            record, run, assessment=assessment, trace=trace, evidence=evidence,
            omissions=omissions, replay_reasons=replay_reasons, reviews=reviews,
        )
        signing_secret = os.environ.get("EVALS_BUNDLE_SIGNING_SECRET")
        if signing_secret and len(signing_secret) >= 16:
            manifest["signature"] = sign_bundle_manifest(manifest, signing_secret)
        digest = compute_request_hash(manifest)
        try:
            run_artifacts.put_artifact(auth.tenant_id, f"bundle-manifests/{identifier}/{digest}.json", manifest,
                                       redact=False, retention_days=evidence_retention)
        except EvidenceError as exc:
            return _error_response(503, "bundle_anchor_unavailable", str(exc))
        headers = {"X-Evals-Manifest-Digest": digest}
        if "signature" in manifest:
            headers["X-Evals-Manifest-Signature"] = manifest["signature"]
        if format == "zip":
            headers["Content-Disposition"] = f'attachment; filename="investigation-{identifier}.zip"'
            return Response(content=bundle_archive(manifest, files), media_type="application/zip", headers=headers)
        return JSONResponse(content={
            "investigation_id": identifier, "evidence_level": manifest["evidence_level"],
            "evidence_assessment": assessment, "manifest": manifest, "manifest_digest": digest,
            "bundle_files": sorted(files),
        }, headers=headers)

    @app.get("/projects")
    async def list_projects(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        return JSONResponse(content=[item.model_dump(mode="json") for item in store.list_projects(auth.tenant_id)])

    @app.get("/contracts")
    async def list_contracts(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        return JSONResponse(content=[item.model_dump(mode="json") for item in store.list_contracts(auth.tenant_id)])

    @app.get("/campaigns/{campaign_id}/monitor")
    async def monitor_campaign(campaign_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content=scheduler.campaign_monitor(tenant_id=auth.tenant_id, campaign_id=campaign_id))

    @app.post("/projects", status_code=201)
    async def create_project(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_WRITE)
        idempotency_key = _require_idempotency_key(request)

        try:
            raw_json = await request.json()
        except Exception:
            return _error_response(400, "validation_error", "Malformed JSON request body")

        payload = CreateProjectRequest.model_validate(raw_json)
        raw_payload = payload.model_dump(mode="json")
        cached = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)

        project = Project(
            id=uuid4(),
            tenant_id=auth.tenant_id,
            name=payload.name,
            owner_id=auth.actor_id,
            adapter=payload.adapter,
            isolation_policy=payload.isolation_policy,
            credential_refs=payload.credential_refs,
            fixture_versions=payload.fixture_versions,
            tool_inventory=payload.tool_inventory,
            created_at=datetime.now(timezone.utc),
        )
        store.save_project(project)
        body = project.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 201, body)
        return JSONResponse(status_code=201, content=body)

    def finding_revision(auth: AuthContext, finding_id: UUID, revision: int) -> Finding | None:
        return next((item for item in findings.history(tenant_id=auth.tenant_id, finding_id=finding_id)
                     if item.revision == revision), None)

    def finding_view(finding: Finding) -> dict:
        result = finding.model_dump(mode="json")
        result["evidence_url"] = f"/findings/{finding.id}/revisions/{finding.revision}/evidence"
        result["reviews"] = []
        if finding.investigation_id is not None:
            reviews = findings.reviews(
                tenant_id=finding.tenant_id, finding_id=finding.id, revision=finding.revision,
            )
            result.update(
                reviews=[review.model_dump(mode="json") for review in reviews],
            )
            if reviews:
                latest = reviews[-1]
                result["reviewer_id"] = str(latest.reviewer_id)
                if latest.is_current_agreement(datetime.now(timezone.utc)) and finding.interpretation == "supported":
                    result["validation_status"] = "validated"
        return redact_investigation(result)

    def finding_evidence(finding: Finding, *, validating: bool = False) -> list[dict]:
        now = datetime.now(timezone.utc)
        runs = {}
        resolved = []
        checked = {}

        def read_artifact(ref):
            if ref["id"] not in checked:
                checked[ref["id"]] = retained_artifact(finding.tenant_id, ref, now)
            return checked[ref["id"]]

        for claim in finding.claims:
            if claim.run_id not in runs:
                runs[claim.run_id] = store.get_investigation_run(
                    str(finding.tenant_id), str(finding.investigation_id), str(claim.run_id),
                )
            run = runs[claim.run_id]
            if claim.diagnostic_cells:
                result = resolve_diagnostic_claim(finding, claim, run, read_artifact, validating=validating)
                if run and run.get("capital_reference_freeze") == GPT2_CAPITAL_FREEZE_DIGEST:
                    try:
                        freeze = load_capital_freeze(finding.tenant_id, finding.project_id)
                        if compute_request_hash(run["plan"]) != GPT2_CAPITAL_PLAN_DIGEST:
                            raise ValueError("Capital discovery plan differs")
                        result["discovery"] = {**freeze.provenance(), "availability": "available", "run_url": None}
                    except (RegistrationError, ValueError):
                        if validating:
                            raise FindingEvidenceError("The pinned local discovery evidence is unavailable") from None
                        result["discovery"] = {**result["discovery"], "availability": "unavailable", "run_url": None}
                        result["evidence_assessment"]["level"] = None
                        result["evidence_assessment"]["reasons"].append("The pinned local discovery evidence is unavailable.")
                elif source := result.get("discovery"):
                    source_run = store.get_investigation_run(str(finding.tenant_id), str(finding.investigation_id), source["run_id"])
                    source_result = next((row for row in (source_run or {}).get("diagnostic", {}).get("results", [])
                                          if row["cell_id"] == source["cell_id"]), {})
                    source_manifest = next((ref for ref in (source_run or {}).get("artifacts", [])
                                            if ref["id"] == source_result.get("artifact_id")), {})
                    available = (source_run and source_run["plan_version"] == source["plan_version"]
                                 and source_manifest.get("digest") == source["artifact_digest"]
                                 and read_artifact(source_manifest)[0] == "available")
                    result["discovery"] = {**source, "availability": "available" if available else "unavailable",
                                           "run_url": source_run["status_url"] if source_run else None}
                    if not available:
                        if validating:
                            raise FindingEvidenceError("The validation discovery evidence is unavailable")
                        result["evidence_assessment"]["level"] = None
                        result["evidence_assessment"]["reasons"].append("The linked discovery cell is unavailable.")
                resolved.append(result)
            else:
                resolved.append(resolve_claim(finding, claim, run, read_artifact, validating=validating))
        return resolved

    @app.post("/investigations/{investigation_id}/pilot")
    def pilot_event(request: Request, investigation_id: UUID, payload: pilot.PairViewed | pilot.InconclusiveClosure):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        try:
            event = store.record_pilot_event(
                str(auth.tenant_id), str(investigation_id), str(auth.actor_id), _require_idempotency_key(request),
                redact_investigation(payload.model_dump(mode="json")),
            )
        except KeyError:
            return _error_response(404, "not_found", "Pilot investigation not found for this actor")
        except IdempotencyConflictError:
            raise
        except ValueError as exc:
            return _error_response(409, "pilot_conflict", str(exc))
        return JSONResponse(content=event)

    @app.get("/pilot/{cohort}")
    def pilot_report(request: Request, cohort: str):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        tenant = str(auth.tenant_id)
        now = datetime.now(timezone.utc)
        store.reconcile_expired_investigation_leases(now=now)
        rows = []
        verified = {}

        def available(ref):
            key = (ref["id"], ref["digest"])
            if key not in verified:
                verified[key] = retained_artifact(auth.tenant_id, ref, now)[0] == "available"
            return verified[key]

        for record in store.list_investigations(tenant):
            if record.get("pilot_cohort") != cohort:
                continue
            identifier = record["id"]
            detail = store.get_investigation(tenant, identifier)
            runs = [store.get_investigation_run(tenant, identifier, item["run_id"]) for item in detail["runs"]]
            reviewed = []
            for latest in findings.for_investigation(tenant_id=auth.tenant_id, investigation_id=UUID(identifier)):
                history = findings.history(tenant_id=auth.tenant_id, finding_id=latest.id)
                for revision in reversed(history):
                    if findings.reviews(tenant_id=auth.tenant_id, finding_id=latest.id, revision=revision.revision):
                        reviewed.append(revision)
                        break
            rows.append(pilot.summarize(
                detail, runs, reviewed, lambda trace: trace_availability(trace, now) == "available",
                available,
            ))
        return JSONResponse(content=redact_investigation(pilot.cohort_report(cohort, rows)))

    @app.get("/investigations/{investigation_id}/findings")
    def investigation_findings(request: Request, investigation_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        if store.get_investigation(str(auth.tenant_id), str(investigation_id)) is None:
            return _error_response(404, "not_found", "Investigation not found")
        records = findings.for_investigation(tenant_id=auth.tenant_id, investigation_id=investigation_id)
        return JSONResponse(content=[finding_view(item) for item in records])

    @app.post("/findings", status_code=201)
    async def create_finding(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        if auth.role not in {Role.ADMIN, Role.REVIEWER}:
            assert_permission(auth, Permission.CONTRACT_WRITE)
        key = _require_idempotency_key(request)
        try:
            payload = Finding.model_validate(await request.json())
        except (ValueError, UnicodeError) as exc:
            if isinstance(exc, ValidationError):
                raise
            return _error_response(400, "validation_error", "Malformed JSON request body")
        assert_tenant_scope(auth.to_tenant_context(), payload.tenant_id)
        if payload.claim_kind == "mechanism_hypothesis" and payload.investigation_id is None:
            return _error_response(422, "invalid_finding_evidence", "A mechanism hypothesis needs an intervention run")
        if payload.investigation_id is not None:
            if (payload.validation_status != "draft" or payload.reviewer_id is not None
                    or payload.author_id not in {None, auth.actor_id}):
                return _error_response(403, "finding_scope_denied", "Linked revisions require independent review")
            if not payload.claims or payload.interpretation is None or not payload.confidence_rationale:
                return _error_response(422, "finding_claims_required", "Provide claims, interpretation and confidence rationale")
            if len({claim.id for claim in payload.claims}) != len(payload.claims):
                return _error_response(422, "finding_claim_conflict", "Claim IDs must be unique in each revision")
            investigation = store.get_investigation(str(auth.tenant_id), str(payload.investigation_id))
            if investigation is None:
                return _error_response(404, "not_found", "Investigation not found")
            recorded_project = investigation.get("project_id")
            if recorded_project and payload.project_id not in {None, UUID(recorded_project)}:
                return _error_response(422, "finding_project_mismatch", "Finding and investigation project differ")
            project_id = UUID(recorded_project) if recorded_project else payload.project_id
            if project_id is not None:
                project = store.get_project(project_id)
                if project is None or project.tenant_id != auth.tenant_id:
                    return _error_response(404, "not_found", "Project not found")
            payload = payload.model_copy(update={"author_id": auth.actor_id, "project_id": project_id})
            if cached := findings.replay_finding(payload, key):
                return JSONResponse(status_code=201, content=finding_view(cached))
            try:
                finding_evidence(payload, validating=True)
                saved = findings.append(tenant_id=auth.tenant_id, finding=payload, key=key)
            except FindingEvidenceError as exc:
                return _error_response(422, "invalid_finding_evidence", str(exc))
            except (TenantIsolationError, IdempotencyConflictError):
                raise
            except ValueError as exc:
                return _error_response(409, "finding_revision_conflict", str(exc))
            return JSONResponse(status_code=201, content=finding_view(saved))

        if payload.claims or payload.author_id or payload.interpretation or payload.confidence_rationale or payload.limitations:
            return _error_response(422, "finding_investigation_required", "Evidence-linked findings require an investigation")
        if payload.validation_status != "draft" or payload.reviewer_id is not None:
            assert_permission(auth, Permission.CONTRACT_APPROVE)
            if payload.reviewer_id != auth.actor_id:
                return _error_response(400, "validation_error", "Reviewer must match authenticated actor")
        project = store.get_project(payload.project_id) if payload.project_id else None
        if project is None:
            return _error_response(404, "not_found", "Project not found")
        assert_tenant_scope(auth.to_tenant_context(), project.tenant_id)
        raw = {"operation": "finding", **payload.model_dump(mode="json", exclude={
            "investigation_id", "author_id", "interpretation", "claims", "confidence_rationale", "limitations",
        })}
        cached = store.check_or_reserve(auth.tenant_id, key, raw)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        try:
            saved = findings.append(tenant_id=auth.tenant_id, finding=payload)
        except ValueError as exc:
            if isinstance(exc, TenantIsolationError):
                raise
            return _error_response(409, "finding_revision_conflict", str(exc))
        body = saved.model_dump(mode="json")
        store.save_response(auth.tenant_id, key, raw, 201, body)
        return JSONResponse(status_code=201, content=body)

    @app.get("/findings/{finding_id}")
    async def get_finding_history(finding_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        history = findings.history(tenant_id=auth.tenant_id, finding_id=finding_id)
        if not history:
            return _error_response(404, "not_found", "Finding not found")
        return JSONResponse(content={"revisions": [finding_view(item) for item in history]})

    @app.get("/findings/{finding_id}/revisions/{revision}/evidence")
    def get_finding_evidence(request: Request, finding_id: UUID, revision: int) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        finding = finding_revision(auth, finding_id, revision)
        if finding is None:
            return _error_response(404, "not_found", "Finding evidence is unavailable")
        try:
            claims = finding_evidence(finding)
        except FindingEvidenceError as exc:
            return _error_response(409, "invalid_finding_evidence", str(exc))
        reviews = findings.reviews(tenant_id=auth.tenant_id, finding_id=finding.id, revision=finding.revision)
        now = datetime.now(timezone.utc)
        if reviews and reviews[-1].is_current_agreement(now) and reviews[-1].comparison_run_ids:
            review = reviews[-1]
            tenant, investigation = str(auth.tenant_id), str(finding.investigation_id)
            for claim in claims:
                assessment = claim["evidence_assessment"]
                if assessment["level"] is None or assessment["reasons"]:
                    continue
                source = store.get_investigation_run(tenant, investigation, claim["run_id"])
                for rerun_id in review.comparison_run_ids:
                    rerun = store.get_investigation_run(tenant, investigation, str(rerun_id))
                    if rerun is None or rerun.get("submitted_by") != str(review.reviewer_id):
                        continue
                    comparison = compare_diagnostic_runs(source, rerun, lambda ref: retained_artifact(auth.tenant_id, ref, now))
                    if comparison["status"] == "reproduced" and comparison["independent_actor"]:
                        assessment.update(verification_level="L4", review_id=str(review.id), rerun_id=str(rerun_id))
                        break
        return JSONResponse(content=redact_investigation({
            "finding_id": str(finding.id), "revision": finding.revision, "claims": claims,
            "legacy_evidence": [{
                "ref": ref, "availability": "unavailable", "output": None,
                "missing_reason": (
                    "This historical reference has no durable artifact manifest. "
                    "The original process-memory evidence cannot be reopened."
                ),
            } for ref in finding.evidence_refs],
        }))

    @app.post("/findings/{finding_id}/revisions/{revision}/reviews", status_code=201)
    def review_finding(
        request: Request, finding_id: UUID, revision: int, payload: FindingReviewRequest,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_APPROVE)
        key = _require_idempotency_key(request)
        finding = finding_revision(auth, finding_id, revision)
        if finding is None or finding.investigation_id is None:
            return _error_response(404, "not_found", "Finding revision not found")
        if auth.actor_id == finding.author_id:
            return _error_response(403, "finding_self_review", "An independent actor must review this finding")
        if cached := findings.replay_review(finding, auth.actor_id, payload, key):
            return JSONResponse(status_code=201, content=redact_investigation(cached.model_dump(mode="json")))
        comparison_run_ids = []
        if payload.disposition == "agree":
            try:
                finding_evidence(finding, validating=True)
                if any(claim.diagnostic_cells for claim in finding.claims):
                    tenant, identifier = str(auth.tenant_id), str(finding.investigation_id)
                    record = store.get_investigation(tenant, identifier)
                    now = datetime.now(timezone.utc)
                    for source_id in {str(claim.run_id) for claim in finding.claims if claim.diagnostic_cells}:
                        source = store.get_investigation_run(tenant, identifier, source_id)
                        comparisons = []
                        for item in record["runs"]:
                            if item.get("source_run_id") != source_id:
                                continue
                            rerun = store.get_investigation_run(tenant, identifier, item["run_id"])
                            if rerun and rerun.get("submitted_by") == str(auth.actor_id):
                                comparisons.append(compare_diagnostic_runs(
                                    source, rerun, lambda ref: retained_artifact(auth.tenant_id, ref, now),
                                ))
                        verified = next((result for result in comparisons
                                         if result["status"] == "reproduced" and result["independent_actor"]), None)
                        if verified is None:
                            raise FindingEvidenceError("Agreement requires a matching retained rerun by the reviewer")
                        comparison_run_ids.append(UUID(verified["rerun_id"]))
            except FindingEvidenceError as exc:
                return _error_response(409, "invalid_finding_evidence", str(exc))
        saved = findings.review(finding=finding, reviewer_id=auth.actor_id, payload=payload, key=key,
                                comparison_run_ids=comparison_run_ids)
        return JSONResponse(status_code=201, content=redact_investigation(saved.model_dump(mode="json")))

    @app.post("/findings/{finding_id}/revisions/{revision}/reruns", status_code=202)
    def rerun_finding(
        request: Request, finding_id: UUID, revision: int, payload: FindingRerunRequest,
    ) -> JSONResponse:
        auth = _authenticate(request)
        if auth.role != Role.REVIEWER:
            assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        finding = finding_revision(auth, finding_id, revision)
        claim = next((item for item in finding.claims if item.run_id == payload.run_id), None) if finding else None
        if finding is None or finding.investigation_id is None or claim is None:
            return _error_response(404, "not_found", "Finding source run not found")
        source = store.get_investigation_run(str(auth.tenant_id), str(finding.investigation_id), str(claim.run_id))
        capital = bool(source and source.get("capital_reference_freeze") == GPT2_CAPITAL_FREEZE_DIGEST)
        if capital:
            assert_permission(auth, Permission.CONTRACT_APPROVE)
            if finding.author_id == auth.actor_id:
                return _error_response(403, "finding_self_review", "An independent reviewer must submit the capital rerun")
        return queue_investigation_run(
            auth, finding.investigation_id,
            InvestigationRunRequest(plan_version=claim.plan_version, source_run_id=claim.run_id), key,
            capital=capital, capital_finding=finding if capital else None,
        )

    @app.get("/v1/findings/{finding_id}/revisions/{revision}/capital-source")
    def download_capital_source(request: Request, finding_id: UUID, revision: int) -> Response:
        auth = _authenticate(request)
        if auth.role != Role.ADMIN:
            return _error_response(403, "source_signer_required", "An independent source operator is required")
        history = findings.history(tenant_id=auth.tenant_id, finding_id=finding_id)
        finding = history[-1] if history else None
        if finding is None or finding.revision != revision or not finding.project_id or not finding.investigation_id:
            return _error_response(404, "not_found", "Current capital finding revision not found")
        if (finding.claim_kind != "mechanism_hypothesis" or finding.interpretation != "supported"
                or finding.access_mode != "white_box"):
            return _error_response(409, "ineligible_finding", "A supported capital finding is required")
        reviews = findings.reviews(tenant_id=auth.tenant_id, finding_id=finding_id, revision=revision)
        review = reviews[-1] if reviews else None
        now = datetime.now(timezone.utc)
        if (review is None or review.expires_at is None or not review.is_current_agreement(now)
                or review.created_at > now or review.reviewer_id == finding.author_id):
            return _error_response(409, "review_not_current", "A current independent agreement with expiry is required")
        if auth.actor_id in {finding.author_id, review.reviewer_id}:
            return _error_response(403, "source_signer_required", "A separate operator must sign the reviewed source")

        tenant, identifier = str(auth.tenant_id), str(finding.investigation_id)
        sources = {claim.run_id for claim in finding.claims if claim.diagnostic_cells}
        if len(sources) != 1 or any(not claim.diagnostic_cells for claim in finding.claims):
            return _error_response(409, "capital_run_unavailable", "The finding must cite one capital reference")
        investigation = store.get_investigation(tenant, identifier)
        reference = store.get_investigation_run(tenant, identifier, str(next(iter(sources))))
        if not investigation or not reference:
            return _error_response(409, "capital_run_unavailable", "The authenticated reference is unavailable")

        def read_artifact(ref):
            return retained_artifact(auth.tenant_id, ref, now)

        try:
            finding_evidence(finding, validating=True)
            freeze = load_capital_freeze(auth.tenant_id, finding.project_id)
            reruns = [store.get_investigation_run(tenant, identifier, str(identifier_))
                      for identifier_ in review.comparison_run_ids]
            rerun = next((run for run in reruns if run
                          and run.get("submitted_by") == str(review.reviewer_id)
                          and compare_diagnostic_runs(reference, run, read_artifact)["status"] == "reproduced"), None)
            archive, digest = export_capital_source(
                finding, review, investigation, reference, rerun, freeze, read_artifact, now=now, signer_id=auth.actor_id,
            )
            current_revisions = findings.history(tenant_id=auth.tenant_id, finding_id=finding_id)
            current_reviews = findings.reviews(tenant_id=auth.tenant_id, finding_id=finding_id, revision=revision)
            if (current_revisions[-1].revision != revision or not current_reviews or current_reviews[-1] != review
                    or not review.is_current_agreement(datetime.now(timezone.utc))):
                return _error_response(409, "review_not_current", "The finding agreement changed during export")
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except FindingEvidenceError as exc:
            return _error_response(409, "invalid_finding_evidence", str(exc))
        return Response(archive, media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="gpt2-capital-source.zip"',
            "Cache-Control": "no-store", "X-Source-Manifest-Digest": digest,
        })

    @app.post("/findings/{finding_id}/contracts", status_code=201)
    async def draft_finding_contract(finding_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        key = _require_idempotency_key(request)
        history = findings.history(tenant_id=auth.tenant_id, finding_id=finding_id)
        if not history:
            return _error_response(404, "not_found", "Finding not found")
        try:
            raw_json = await request.json()
        except (ValueError, UnicodeError):
            return _error_response(400, "validation_error", "Malformed JSON request body")
        payload = CreateFindingContractRequest.model_validate(raw_json)
        raw = {
            "operation": "finding_contract",
            "finding_id": str(finding_id),
            **payload.model_dump(mode="json", exclude_none=True),
        }
        cached = store.check_or_reserve(auth.tenant_id, key, raw)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        finding = next((item for item in history if item.revision == payload.finding_revision), None) if (
            payload.finding_revision is not None
        ) else history[-1]
        if finding is None:
            return _error_response(404, "not_found", "Finding revision not found")
        if finding.project_id is not None and payload.project_id != finding.project_id:
            return _error_response(400, "validation_error", "Finding project mismatch")
        source = None
        if finding.investigation_id is not None:
            if payload.finding_revision is None:
                return _error_response(422, "finding_revision_required", "Select the exact finding revision")
            reviews = findings.reviews(tenant_id=auth.tenant_id, finding_id=finding.id, revision=finding.revision)
            now = datetime.now(timezone.utc)
            if reviews and reviews[-1].expires_at is not None and reviews[-1].is_expired(now):
                return _error_response(409, "finding_review_expired", "The selected revision's agreement expired")
            if not reviews or not reviews[-1].is_current_agreement(now) or finding.interpretation != "supported":
                return _error_response(409, "finding_unvalidated", "The selected revision requires independent agreement")
            project = store.get_project(payload.project_id)
            if project is None or project.tenant_id != auth.tenant_id:
                return _error_response(404, "not_found", "Project not found")
            try:
                finding_evidence(finding, validating=True)
            except FindingEvidenceError as exc:
                return _error_response(409, "invalid_finding_evidence", str(exc))
            source = FindingSource(
                finding_id=finding.id, revision=finding.revision, review_id=reviews[-1].id,
                artifact_digests=sorted({item.artifact_digest for claim in finding.claims
                                         for item in (*claim.observations, *claim.diagnostic_cells)}),
            )
        elif finding.validation_status != "validated" or finding.reviewer_id is None:
            return _error_response(409, "finding_unvalidated", "Finding requires reviewer validation")
        spec = parse_contract_spec(payload.spec, fmt=payload.format)
        draft = compile_contract(
            spec={**spec, "source_type": "finding", "finding_refs": [str(finding.id)]},
            tenant_id=auth.tenant_id,
            project_id=payload.project_id,
            finding_source=source,
        )
        body = store.save_finding_contract(auth.tenant_id, key, raw, draft)
        return JSONResponse(status_code=201, content=body)

    @app.post("/v1/findings/{finding_id}/revisions/{revision}/mechanistic-contracts",
              status_code=201, response_model=MechanisticDraft)
    def compile_finding_contract(
        request: Request, finding_id: UUID, revision: int, payload: CompileMechanisticContract,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        key = _require_idempotency_key(request)
        finding = finding_revision(auth, finding_id, revision)
        project = store.get_project(finding.project_id) if finding and finding.project_id else None
        if finding is None or project is None or project.tenant_id != auth.tenant_id:
            return _error_response(404, "not_found", "Finding revision not found")
        if (finding.claim_kind != "mechanism_hypothesis" or finding.interpretation != "supported"
                or finding.access_mode != "white_box" or not finding.investigation_id or not finding.author_id):
            return _error_response(409, "ineligible_finding", "A supported intervention finding is required")

        raw = {"operation": "compile_mechanistic_contract", "actor_id": str(auth.actor_id),
               "finding_id": str(finding_id), "revision": revision, **payload.model_dump(mode="json")}
        cached = store.check_or_reserve(auth.tenant_id, key, raw)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)

        now = datetime.now(timezone.utc)
        reviews = findings.reviews(tenant_id=auth.tenant_id, finding_id=finding_id, revision=revision)
        latest = reviews[-1] if reviews else None
        if latest is not None and latest.is_expired(now):
            return _error_response(409, "review_expired", "The source agreement expired")
        if (latest is None or not latest.is_current_agreement(now) or latest.expires_at is None
                or latest.reviewer_id == finding.author_id or not latest.comparison_run_ids):
            return _error_response(409, "review_not_current", "A timed independent agreement and linked rerun are required")
        binding = SourceBinding(
            tenant_id=auth.tenant_id, project_id=project.id, finding_id=finding_id,
            finding_revision=revision, review_id=latest.id,
        )
        try:
            verified = resolve_verified_source(binding, now=now)
            calibration = calibrate_mechanistic_policy(payload.policy, verified.plan)

            def compile_version(identifier, version, current_review):
                execution = None if payload.reference_version_id is None else freeze_mechanistic_execution(
                    store, binding, verified, payload.reference_version_id,
                )
                return compile_mechanistic_draft(
                    identifier=identifier, version=version, request=payload, finding=finding, review=current_review,
                    verified=verified, execution=execution, calibration=calibration,
                    actor_id=auth.actor_id, now=datetime.now(timezone.utc),
                )

            body = store.save_mechanistic_draft(
                binding=binding, slug=payload.contract_slug, key=key, request=raw, compile_draft=compile_version,
                memory_review=mechanistic_review_in_memory,
            )
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)
        return JSONResponse(status_code=201, content=body)

    @app.get("/v1/mechanistic-contracts/{contract_id}/versions/{version}", response_model=MechanisticVersion)
    def get_mechanistic_version(request: Request, contract_id: UUID, version: int) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        record = store.mechanistic_version(auth.tenant_id, contract_id, version)
        if record is None:
            return _error_response(404, "not_found", "Mechanistic contract version not found")
        return JSONResponse(content=record)

    def mechanistic_review_in_memory(binding: SourceBinding):
        reviews = findings.reviews(
            tenant_id=binding.tenant_id, finding_id=binding.finding_id, revision=binding.finding_revision,
        )
        return reviews[-1] if reviews else None

    @app.post("/v1/mechanistic-contracts/{contract_id}/versions/{version}/{action}", response_model=MechanisticVersion)
    def transition_mechanistic_contract(
        request: Request, contract_id: UUID, version: int, action: Action, payload: MechanisticTransition,
    ) -> JSONResponse:
        auth = _authenticate(request)
        permission = Permission.CONTRACT_WRITE if action == "review" else Permission.CONTRACT_APPROVE
        assert_permission(auth, permission)
        key = _require_idempotency_key(request)
        raw = {"operation": "transition_mechanistic_contract", "actor_id": str(auth.actor_id),
               "contract_id": str(contract_id), "version": version, "action": action,
               "expected_digest": payload.expected_digest}

        def event(draft, events, latest_review):
            def check_execution(source):
                if draft.execution is not None and freeze_mechanistic_execution(
                    store, draft.source.binding, source, draft.execution.reference.model_version_id,
                ) != draft.execution:
                    raise MechanisticLifecycleError("reference_profile_changed", "The current reference differs from the frozen execution")

            return build_mechanistic_event(
                draft, events, action=action, expected_digest=payload.expected_digest, actor_id=auth.actor_id,
                latest_review=latest_review, clock=lambda: datetime.now(timezone.utc),
                check_execution=check_execution,
            )

        try:
            body = store.transition_mechanistic_version(
                tenant_id=auth.tenant_id, contract_id=contract_id, version=version, action=action,
                key=key, request=raw, build_event=event, memory_review=mechanistic_review_in_memory,
            )
        except MechanisticLifecycleError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)
        return JSONResponse(content=body)

    @app.post("/v1/subscriptions", status_code=201, response_model=VerificationSubscription)
    def create_verification_subscription(request: Request, payload: CreateVerificationSubscription) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        assert_producers_running()
        key = _require_idempotency_key(request)
        raw = {"operation": "create_verification_subscription", "actor_id": str(auth.actor_id),
               **payload.model_dump(mode="json")}

        def build(draft, events, latest_review):
            return provision_subscription(
                payload, draft, events, latest_review, actor_id=auth.actor_id,
                clock=lambda: datetime.now(timezone.utc),
            )

        try:
            body = store.save_verification_subscription(
                tenant_id=auth.tenant_id, selection=payload, key=key, request=raw,
                build_subscription=build, memory_review=mechanistic_review_in_memory,
            )
        except MechanisticLifecycleError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except TriggerError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)
        return JSONResponse(status_code=201, content=body, headers={"Location": f"/v1/subscriptions/{body['id']}"})

    @app.get("/v1/subscriptions/{subscription_id}", response_model=VerificationSubscription)
    def get_verification_subscription(request: Request, subscription_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        subscription = store.verification_subscription(auth.tenant_id, subscription_id)
        if subscription is None:
            return _error_response(404, "not_found", "Subscription not found")
        return JSONResponse(content=subscription)

    @app.patch("/v1/subscriptions/{subscription_id}", response_model=VerificationSubscription)
    def update_verification_subscription(request: Request, subscription_id: UUID, payload: UpdateVerificationSubscription):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        try:
            return store.update_verification_subscription(
                auth.tenant_id, subscription_id, auth.actor_id, payload, _require_idempotency_key(request),
                clock=lambda: datetime.now(timezone.utc), memory_review=mechanistic_review_in_memory,
            )
        except (TriggerError, MechanisticLifecycleError) as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)

    @app.get("/v1/subscriptions/{subscription_id}/history", response_model=list[SubscriptionRevision])
    def verification_subscription_history(request: Request, subscription_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        try:
            return JSONResponse(content=store.verification_subscription_history(auth.tenant_id, subscription_id))
        except TriggerError as exc:
            return _error_response(exc.status, exc.code, str(exc))

    @app.get("/v1/subscriptions/{subscription_id}/slots", response_model=list[VerificationTriggerEvent])
    def verification_schedule_history(request: Request, subscription_id: UUID, limit: Annotated[int, Query(ge=1, le=200)] = 100):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        try:
            return JSONResponse(content=store.verification_schedule_history(auth.tenant_id, subscription_id, limit=limit))
        except TriggerError as exc:
            return _error_response(exc.status, exc.code, str(exc))

    @app.post("/v1/subscriptions/{subscription_id}/schedule/dispatch", response_model=VerificationTriggerEvent | None)
    def dispatch_verification_schedule(request: Request, subscription_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        assert_producers_running()
        try:
            return JSONResponse(content=store.schedule_subscription(
                auth.tenant_id, subscription_id, clock=lambda: datetime.now(timezone.utc), memory_review=mechanistic_review_in_memory,
            ))
        except TriggerError as exc:
            return _error_response(exc.status, exc.code, str(exc))

    def deliver_verification_trigger(tenant_id, event_id):
        return store.deliver_verification_trigger(
            tenant_id, event_id, clock=lambda: datetime.now(timezone.utc), memory_review=mechanistic_review_in_memory,
        )

    def deliver_verification_trigger_safely(tenant_id, event_id):
        try:
            deliver_verification_trigger(tenant_id, event_id)
        except Exception:
            logging.getLogger(__name__).exception("Verification trigger remains pending")

    @app.post("/v1/ci-verifications", status_code=202, response_model=CiTriggerReceipt)
    def submit_ci_verification(request: Request, payload: CiTrigger, background_tasks: BackgroundTasks):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CI_VERIFY if auth.role == Role.CI else Permission.CAMPAIGN_WRITE)
        assert_producers_running()
        try:
            receipt = store.submit_ci_verification(
                auth.tenant_id, auth.actor_id, payload, _require_idempotency_key(request),
                clock=lambda: datetime.now(timezone.utc),
            )
        except TriggerError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        if automatic_registration_dispatch:
            background_tasks.add_task(deliver_verification_trigger_safely, auth.tenant_id, UUID(receipt["event_id"]))
        return JSONResponse(status_code=202, content=receipt, headers={"Location": receipt["status_url"]})

    def scoped_trigger_event(auth, event_id):
        assert_permission(auth, Permission.CI_VERIFY if auth.role == Role.CI else Permission.CONTRACT_READ)
        event = store.verification_trigger_event(auth.tenant_id, event_id)
        if event is not None and auth.role == Role.CI:
            scoped = VerificationTriggerEvent.model_validate(event)
            if scoped.ci is None or scoped.requested_by != auth.actor_id:
                return None
            authorize_ci_trigger(auth.tenant_id, auth.actor_id, scoped.ci)
        return event

    @app.get("/v1/verification-trigger-events/{event_id}", response_model=VerificationTriggerEvent)
    def get_verification_trigger_event(request: Request, event_id: UUID):
        auth = _authenticate(request)
        try:
            event = scoped_trigger_event(auth, event_id)
        except TriggerError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        if event is None:
            return _error_response(404, "not_found", "Verification trigger not found")
        return JSONResponse(content=event)

    @app.get("/v1/verification-trigger-events/{event_id}/release", response_model=MechanisticDecisionView)
    def read_trigger_release(request: Request, event_id: UUID):
        auth = _authenticate(request)
        try:
            event = scoped_trigger_event(auth, event_id)
        except TriggerError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        if event is None or event["kind"] != "ci":
            return _error_response(404, "not_found", "CI verification trigger not found")
        return linked_release(auth.tenant_id, event_id=event_id)

    @app.get("/v1/verifications/{run_id}/release", response_model=MechanisticDecisionView)
    def read_run_release(request: Request, run_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        if store.verification_run(auth.tenant_id, run_id) is None:
            return _error_response(404, "not_found", "Verification run not found")
        return linked_release(auth.tenant_id, run_id=run_id)

    def linked_release(tenant, **scope):
        identifier = store.linked_release_id(tenant, **scope)
        if identifier is None:
            return _error_response(404, "release_not_published", "No signed release has been published for this verification")
        view = release_view(tenant, identifier)
        if view is None:
            return _error_response(404, "release_not_published", "No signed release has been published for this verification")
        return JSONResponse(content=view.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @app.post("/v1/verification-trigger-events/{event_id}/dispatch", response_model=VerificationTriggerEvent)
    def redeliver_verification_trigger(request: Request, event_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        assert_producers_running()
        event = deliver_verification_trigger(auth.tenant_id, event_id)
        if event is None:
            return _error_response(404, "not_found", "Verification trigger not found")
        return JSONResponse(content=event)

    def dispatch_registration(tenant_id: UUID, event_id: UUID) -> dict | None:
        return store.dispatch_registration_event(
            tenant_id, event_id, clock=lambda: datetime.now(timezone.utc), memory_review=mechanistic_review_in_memory,
        )

    def dispatch_registration_safely(tenant_id: UUID, event_id: UUID) -> None:
        try:
            dispatch_registration(tenant_id, event_id)
        except Exception:
            logging.getLogger(__name__).exception("Registration dispatch failed. The outbox event remains pending.")

    @app.post("/v1/model-versions", status_code=202, response_model=ModelRegistrationReceipt)
    def register_model_version(
        request: Request, payload: CreateModelVersion, background_tasks: BackgroundTasks,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CANDIDATE_WRITE)
        assert_producers_running()
        key = _require_idempotency_key(request)
        project = store.get_project(payload.project_id)
        if project is None or project.tenant_id != auth.tenant_id:
            return _error_response(404, "not_found", "Project not found")
        raw = {
            "operation": "register_model_version", "actor_id": str(auth.actor_id),
            **payload.model_dump(mode="json", exclude_none=True),
        }
        try:
            receipt = store.register_model_version(
                tenant_id=auth.tenant_id, key=key, request=raw, parents=payload.parents,
                build=lambda: resolve_model_version(
                    payload, tenant_id=auth.tenant_id, actor_id=auth.actor_id, now=datetime.now(timezone.utc),
                ),
            )
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        if automatic_registration_dispatch:
            background_tasks.add_task(dispatch_registration_safely, auth.tenant_id, UUID(receipt["event_id"]))
        return JSONResponse(status_code=202, content=receipt, headers={"Location": receipt["status_url"]})

    @app.post("/v1/checkpoint-comparisons/preflight", response_model=ComparisonPreflight)
    def preflight_checkpoint_comparison(request: Request, payload: ComparisonPreflightRequest):
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        try:
            return preflight_registered_pair(store, auth.tenant_id, payload)
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))

    @app.post("/v1/checkpoint-comparisons", status_code=202, response_model=ComparisonReceipt)
    def submit_checkpoint_comparison(request: Request, payload: ComparisonPreflightRequest):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        assert_producers_running()
        key = _require_idempotency_key(request)
        identity = ["submit-checkpoint-comparison", str(auth.actor_id), payload.model_dump(mode="json")]
        previous = store.check_or_reserve(auth.tenant_id, key, identity)
        if previous is None:
            try:
                frozen = preflight_registered_pair(store, auth.tenant_id, payload)
            except RegistrationError as exc:
                return _error_response(exc.status, exc.code, str(exc))
            run = CheckpointComparisonRun(
                id=uuid4(), project_id=payload.project_id, requested_by=auth.actor_id,
                submitted_at=datetime.now(timezone.utc), preflight=frozen,
            )
            receipt = store.submit_checkpoint_comparison(auth.tenant_id, key, identity, payload, run)
        else:
            receipt = previous.body
        return JSONResponse(status_code=202, content=receipt, headers={"Location": receipt["status_url"]})

    @app.get("/v1/checkpoint-comparisons/{run_id}", response_model=CheckpointComparisonRun)
    def get_checkpoint_comparison(request: Request, run_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        run = store.checkpoint_comparison(auth.tenant_id, run_id)
        return run if run is not None else _error_response(404, "not_found", "Checkpoint comparison not found")

    @app.get("/v1/checkpoint-comparisons/{run_id}/results", response_model=ComparisonRowsPage)
    def get_checkpoint_comparison_results(
        request: Request, run_id: UUID, after: Annotated[int, Query(ge=-1)] = -1,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ):
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        run = store.checkpoint_comparison(auth.tenant_id, run_id)
        if run is None:
            return _error_response(404, "not_found", "Checkpoint comparison not found")
        if (run.get("benchmark") or {}).get("id") == "AD3":
            assert_permission(auth, Permission.TENSOR_EXPORT)
            try:
                check_export_rights(store, auth.tenant_id, run)
            except (PermissionError, RegistrationError):
                return _error_response(403, "forensics_scope_denied", "AD3 tensor export rights are unavailable")
        rows = store.checkpoint_comparison_rows(auth.tenant_id, run_id, after=after, limit=limit + 1)
        return {"run_id": run_id, "rows": rows[:limit], "next_after": rows[limit - 1]["ordinal"] if len(rows) > limit else None}

    @app.get("/v1/model-versions/{version_id}", response_model=ModelVersionLineage)
    def get_model_version_lineage(request: Request, version_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        version = store.model_version_lineage(auth.tenant_id, version_id)
        return version if version is not None else _error_response(404, "not_found", "Model version not found")

    @app.get("/v1/model-versions/{version_id}/capability-proofs")
    def get_model_capability_proofs(request: Request, version_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        if store.model_version_lineage(auth.tenant_id, version_id) is None:
            return _error_response(404, "not_found", "Model version not found")
        return store.model_capability_proofs(auth.tenant_id, version_id)

    @app.get("/v1/model-versions/{version_id}/capability-status")
    def get_model_capability_status(request: Request, version_id: UUID):
        from backend.core.capability_probes import operation_is_approved
        from backend.core.registration_dispatch import operator_checkpoint_registry, resolve_registration_entry

        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        version = store.model_version_lineage(auth.tenant_id, version_id)
        if version is None:
            return _error_response(404, "not_found", "Model version not found")
        proofs = store.model_capability_proofs(auth.tenant_id, version_id)
        approved = None
        reason = None
        try:
            entries = operator_checkpoint_registry()
            approved = next((item for item in entries if item.tenant_id == version.tenant_id
                             and item.target_id == version.target_id), None)
            resolve_registration_entry(version, entries=entries)
        except RegistrationError as exc:
            reason = exc.code
        by_operation = {proof.operation: proof for proof in proofs}
        operations = sorted(set(by_operation) | (approved.operations if approved else set()))
        event = store.model_registration_event(auth.tenant_id, version_id)
        statuses = []
        for operation in operations:
            proof = by_operation.get(operation)
            if reason == "approved_checkpoint_not_found" or (approved and not operation_is_approved(approved, operation)):
                status = "revoked" if proof and proof.status == "eligible" else "unavailable"
                why = "checkpoint_rights_unavailable"
            elif reason:
                status, why = "unavailable", reason
            elif proof:
                status, why = proof.status, proof.reason
            elif event and event["status"] == "completed":
                status, why = "unavailable", event["checkpoint_error"] or "capability_proof_missing"
            else:
                status, why = ("probing" if event and event["probing"] else "registered"), None
            statuses.append({"operation": operation, "state": status, "reason": why,
                             "proof_id": proof.id if proof else None})
        return statuses

    @app.get("/v1/projects/{project_id}/model-families/{family_id}", response_model=ModelFamilyHistory)
    def get_model_family_history(request: Request, project_id: UUID, family_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        family = store.model_family_history(auth.tenant_id, project_id, family_id)
        return family if family is not None else _error_response(404, "not_found", "Model family not found")

    @app.get("/v1/registration-events/{event_id}", response_model=RegistrationEvent)
    def get_registration_event(request: Request, event_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.PROJECT_READ)
        event = store.registration_event(auth.tenant_id, event_id)
        if event is None:
            return _error_response(404, "not_found", "Registration event not found")
        return JSONResponse(content=event)

    @app.post("/v1/registration-events/{event_id}/dispatch", response_model=RegistrationEvent)
    def redeliver_registration_event(request: Request, event_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CANDIDATE_WRITE)
        assert_producers_running()
        event = dispatch_registration(auth.tenant_id, event_id)
        if event is None:
            return _error_response(404, "not_found", "Registration event not found")
        return JSONResponse(content=event)

    def _submit_verification(auth: AuthContext, payload: SubmitVerification, key: str) -> JSONResponse:
        assert_producers_running()
        try:
            receipt = store.submit_manual_verification(
                auth.tenant_id, auth.actor_id, payload, key,
                clock=lambda: datetime.now(timezone.utc), memory_review=mechanistic_review_in_memory,
            )
        except (MechanisticLifecycleError, RegistrationError) as exc:
            return _error_response(exc.status, exc.code, str(exc))
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)
        except VerificationHoldoutError as exc:
            return _error_response(409, exc.code, str(exc))
        return JSONResponse(content=receipt, status_code=202, headers={"Location": receipt["status_url"]})

    @app.post("/v1/verifications", status_code=202, response_model=VerificationSubmissionReceipt)
    def submit_verification(request: Request, payload: SubmitVerification) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        return _submit_verification(auth, payload, _require_idempotency_key(request))

    @app.post("/v1/verifications/{run_id}/rerun", status_code=202, response_model=VerificationSubmissionReceipt)
    def rerun_verification(request: Request, run_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        previous = store.verification_run(auth.tenant_id, run_id)
        if previous is None:
            return _error_response(404, "verification_not_found", "Original verification run not found")
        payload = SubmitVerification(
            contract_id=previous["contract_id"], contract_version=previous["contract_version"],
            contract_digest=previous["contract_digest"], candidate_version_id=previous["model_version_id"], rerun_of=run_id,
        )
        return _submit_verification(auth, payload, key)

    @app.get("/v1/verifications/{run_id}/plan", response_model=VerificationPlanView)
    def get_verification_plan(request: Request, run_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        try:
            view = store.verification_plan(auth.tenant_id, run_id)
        except PairedInferenceError as exc:
            return _error_response(409, exc.code, str(exc))
        if view is None:
            return _error_response(404, "not_found", "Verification plan not found")
        return JSONResponse(content=view.model_dump(mode="json"))

    @app.post("/v1/verifications/{run_id}/cancel", response_model=VerificationCancellation)
    def cancel_verification(request: Request, run_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        try:
            body = store.cancel_verification(
                auth.tenant_id, run_id, auth.actor_id, _require_idempotency_key(request), now=datetime.now(timezone.utc),
            )
        except RegistrationError as exc:
            return _error_response(exc.status, exc.code, str(exc))
        return JSONResponse(content=body)

    @app.get("/v1/verifications/{run_id}/progress", response_model=VerificationProgress)
    def get_verification_progress(request: Request, run_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        try:
            view = store.verification_progress(auth.tenant_id, run_id)
        except PairedInferenceError as exc:
            return _error_response(409, exc.code, str(exc))
        if view is None:
            return _error_response(404, "not_found", "Verification run not found")
        content = view.model_dump(mode="json")
        raw = store.verification_run(auth.tenant_id, run_id)
        if ci_run_has_protected_evidence(store, auth.tenant_id, raw) and not can_read_ci_measurements(auth, run_id):
            content["measurements"] = []
        return JSONResponse(content=content, headers={"Cache-Control": "no-store"})

    def can_read_ci_measurements(auth, run_id):
        try:
            assert_permission(auth, Permission.TENSOR_EXPORT)
            view = store.verification_plan(auth.tenant_id, run_id)
            if view is None:
                return False
            require_raw_checkpoint_rights(view.plan)
        except (AuthorizationError, DecisionError, PairedInferenceError):
            return False
        return True

    @app.get("/v1/verifications/{run_id}", response_model=VerificationRun)
    def get_verification_run(request: Request, run_id: UUID) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        run = store.verification_run(auth.tenant_id, run_id)
        if run is None:
            return _error_response(404, "not_found", "Verification run not found")
        if ci_run_has_protected_evidence(store, auth.tenant_id, run) and not can_read_ci_measurements(auth, run_id):
            run.pop("paired_result", None)
        return JSONResponse(content=run, headers={"Cache-Control": "no-store"})

    @app.post("/v1/mechanistic-calibrations", response_model=CalibrationEvidence)
    def preview_mechanistic_calibration(request: Request, payload: CalibrationRequest):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        return calibrate_decision(payload)

    @app.post("/v1/release-decisions", status_code=201, response_model=SignedMechanisticDecision)
    def publish_mechanistic_release(request: Request, payload: ReleaseSelection):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_APPROVE)
        assert_producers_running()
        try:
            signed = store.publish_mechanistic_release(
                auth.tenant_id, auth.actor_id, payload, _require_idempotency_key(request),
                clock=lambda: datetime.now(timezone.utc), memory_review=mechanistic_review_in_memory,
            )
        except DecisionError as exc:
            return _error_response(exc.status, exc.code, "The mechanistic release report could not be published")
        return JSONResponse(status_code=201, content=signed, headers={
            "Location": f"/v1/release-decisions/{signed['report']['id']}",
            "Link": f"<{dashboard_url(signed['report']['id'])}>; rel=\"alternate\"; type=\"text/html\"",
        })

    def release_view(tenant, decision_id, now=None):
        view = store.mechanistic_release(
            tenant, decision_id, clock=lambda: now or datetime.now(timezone.utc), memory_review=mechanistic_review_in_memory,
        )
        if pause_v05_producers and view is not None and view.current:
            return view.model_copy(update={"current": False, "reliance_allowed": False,
                                           "current_reasons": ["v05_producers_paused"]})
        return view

    @app.get("/v1/release-decisions/{decision_id}", response_model=MechanisticDecisionView)
    def read_mechanistic_release(request: Request, decision_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        view = release_view(auth.tenant_id, decision_id)
        if view is None:
            return _error_response(404, "not_found", "Mechanistic release decision not found")
        return view

    @app.get("/v1/release-decisions/{decision_id}/drift")
    def read_release_drift(request: Request, decision_id: UUID):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        tenant = auth.tenant_id
        now = datetime.now(timezone.utc)
        release = release_view(tenant, decision_id, now)
        if release is None:
            return _error_response(404, "not_found", "Mechanistic release decision not found")
        report = release.signed.report
        manifest = report.manifest
        model = store.model_version_lineage(tenant, manifest.candidate_version_id) if manifest.candidate_version_id else None
        family = store.model_family_history(tenant, manifest.project_id, model.family_id) if model else None
        expired = report.expires_at is not None and now >= report.expires_at
        historical = not release.current and not expired and any(
            reason in release.current_reasons for reason in ("current_evidence_changed", "v05_producers_paused")
        )
        comparisons = []
        for component in report.required:
            selection = component.selection
            plan = comparison_plan(store, manifest, selection)
            group_ids = [group.id for group in plan.groups] if plan else [group.group_id for group in component.groups]
            measured = {group.group_id: group for group in component.groups} if release.current or historical else {}
            groups = []
            for group_id in group_ids:
                row = measured.get(group_id)
                groups.append({
                    "id": group_id,
                    "state": ("historical" if historical else "measured") if row else "expired" if expired else "unavailable",
                    "reference": row.reference if row else None,
                    "reference_repeat": row.reference_repeat if row else None,
                    "candidate": row.candidate if row else None,
                    "loss": row.loss if row else None,
                })
            comparisons.append({
                "contract_id": selection.contract_id, "contract_version": selection.contract_version,
                "run_id": selection.run_id, "metric": plan.metric if plan else None, "units": plan.units if plan else None,
                "reference_version_id": plan.reference.model_version_id if plan else None,
                "runtime_fingerprint": manifest.runtime_fingerprint, "verdict": component.decision,
                "planned_groups": len(group_ids) if plan else component.planned_groups,
                "eligible_groups": component.eligible_groups, "reasons": component.reasons, "groups": groups,
            })
        return {
            "decision_id": report.id, "candidate_version_id": manifest.candidate_version_id,
            "decision": report.decision, "current": release.current, "current_reasons": release.current_reasons,
            "ci": {"repository": report.ci.repository, "head_sha": report.ci.head_sha} if report.ci else None,
            "lineage": [{"id": item.id, "revision": item.revision, "target_id": item.target_id,
                         "registered_at": item.registered_at, "parents": item.parents}
                        for item in family.versions] if family else [],
            "comparisons": comparisons,
            "history": release_history(store, report, family, now),
        }

    @app.get("/v1/release-decisions/{decision_id}/drift/raw")
    def read_drift_group(request: Request, response: Response, decision_id: UUID, run_id: UUID,
                         group_id: Annotated[str, Query(min_length=1, max_length=256)]):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        assert_permission(auth, Permission.TENSOR_EXPORT)
        release = release_view(auth.tenant_id, decision_id)
        if release is None:
            return _error_response(404, "not_found", "Mechanistic release decision not found")
        try:
            data = group_measurements(store, release, run_id, group_id)
        except DecisionError as exc:
            return _error_response(exc.status, exc.code, "Raw group evidence is unavailable")
        response.headers["Cache-Control"] = "no-store"
        return data

    def download_mechanistic_evidence(request, identifier, exporter, prefix):
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_READ)
        assert_producers_running()
        try:
            if exporter is export_rerun:
                raw = store.verification_run(auth.tenant_id, identifier)
                if raw and ci_run_has_protected_evidence(store, auth.tenant_id, raw) and not can_read_ci_measurements(auth, identifier):
                    raise DecisionError("raw_evidence_denied", status=403)
            else:
                release = store.mechanistic_release(
                    auth.tenant_id, identifier, clock=lambda: datetime.now(timezone.utc), memory_review=mechanistic_review_in_memory,
                )
                if release:
                    for item in (*release.signed.report.required, *release.signed.report.diagnostics):
                        run_id = item.selection.run_id
                        raw = store.verification_run(auth.tenant_id, run_id) if run_id else None
                        if raw and ci_run_has_protected_evidence(store, auth.tenant_id, raw) and not can_read_ci_measurements(auth, run_id):
                            raise DecisionError("raw_evidence_denied", status=403)
            data = exporter(
                store, auth.tenant_id, identifier, clock=lambda: datetime.now(timezone.utc),
                memory_review=mechanistic_review_in_memory,
            )
        except SourceEligibilityError as exc:
            return _source_eligibility_response(exc)
        except (DecisionError, PairedInferenceError, MechanisticLifecycleError, RegistrationError) as exc:
            return _error_response(getattr(exc, "status", 409), exc.code, "Release evidence could not be exported")
        return Response(content=data, media_type="application/json", headers={
            "Content-Disposition": f'attachment; filename="{prefix}-{identifier}.json"',
            "Cache-Control": "no-store",
        })

    @app.get("/v1/release-decisions/{decision_id}/bundle")
    def download_mechanistic_release(request: Request, decision_id: UUID) -> Response:
        return download_mechanistic_evidence(request, decision_id, export_bundle, "mechanistic-release")

    @app.get("/v1/verifications/{run_id}/receipt")
    def download_verification_rerun(request: Request, run_id: UUID) -> Response:
        return download_mechanistic_evidence(request, run_id, export_rerun, "mechanistic-rerun")

    @app.post("/candidates", status_code=201)
    async def create_candidate(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CANDIDATE_WRITE)
        idempotency_key = _require_idempotency_key(request)

        try:
            raw_json = await request.json()
        except Exception:
            return _error_response(400, "validation_error", "Malformed JSON request body")

        payload = CreateCandidateRequest.model_validate(raw_json)
        raw_payload = payload.model_dump(mode="json")
        cached = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)

        project = store.get_project(payload.project_id)
        if project is None:
            return _error_response(
                404,
                "not_found",
                "Project not found",
                {"project_id": str(payload.project_id)},
            )

        assert_tenant_scope(auth.to_tenant_context(), project.tenant_id)

        candidate = CandidateResponse(
            id=uuid4(),
            tenant_id=auth.tenant_id,
            project_id=payload.project_id,
            commit_sha=payload.commit_sha,
            image_digest=payload.image_digest,
            model_revision=payload.model_revision,
            prompt_hash=payload.prompt_hash,
            tool_schema_digest=payload.tool_schema_digest,
            config_hash=payload.config_hash,
            dependency_hash=payload.dependency_hash,
            created_at=datetime.now(timezone.utc),
            gating_eligible=True,
        )
        body = candidate.model_dump(mode="json")
        store.save_candidate(
            candidate_id=candidate.id,
            tenant_id=candidate.tenant_id,
            project_id=candidate.project_id,
            data=body,
        )
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 201, body)
        return JSONResponse(status_code=201, content=body)

    @app.post("/contracts", status_code=201)
    async def create_contract(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        idempotency_key = _require_idempotency_key(request)

        try:
            raw_json = await request.json()
        except Exception:
            return _error_response(400, "validation_error", "Malformed JSON request body")

        payload = CreateContractRequest.model_validate(raw_json)
        raw_payload = payload.model_dump(mode="json")
        cached = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)

        project = store.get_project(payload.project_id)
        if project is None:
            return _error_response(
                404,
                "not_found",
                "Project not found",
                {"project_id": str(payload.project_id)},
            )

        assert_tenant_scope(auth.to_tenant_context(), project.tenant_id)

        parsed_spec = parse_contract_spec(payload.spec, fmt=payload.format)
        if parsed_spec.get("source_type") == "finding" or parsed_spec.get("finding_refs"):
            return _error_response(422, "finding_revision_required",
                                   "Create the contract from a reviewed finding revision")
        contract = compile_contract(
            spec=parsed_spec,
            tenant_id=auth.tenant_id,
            project_id=payload.project_id,
        )
        store.save_contract(contract)
        body = contract.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 201, body)
        return JSONResponse(status_code=201, content=body)

    @app.post("/contracts/{contract_id}/review", status_code=200)
    async def review_contract(contract_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        idempotency_key = _require_idempotency_key(request)

        raw_payload = {"contract_id": str(contract_id), "action": "review"}
        cached = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)

        contract = store.get_contract(contract_id)
        if contract is None:
            return _error_response(
                404,
                "not_found",
                "Contract not found",
                {"contract_id": str(contract_id)},
            )

        assert_tenant_scope(auth.to_tenant_context(), contract.tenant_id)

        updated = submit_contract_for_review(contract)
        store.save_contract(updated)
        body = updated.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 200, body)
        return JSONResponse(status_code=200, content=body)

    @app.post("/contracts/{contract_id}/approve", status_code=200)
    async def approve_contract_endpoint(contract_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_APPROVE)
        idempotency_key = _require_idempotency_key(request)

        raw_payload = {"contract_id": str(contract_id), "action": "approve"}
        cached = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)

        contract = store.get_contract(contract_id)
        if contract is None:
            return _error_response(
                404,
                "not_found",
                "Contract not found",
                {"contract_id": str(contract_id)},
            )

        assert_tenant_scope(auth.to_tenant_context(), contract.tenant_id)

        if source := contract.finding_source:
            reviews = findings.reviews(tenant_id=auth.tenant_id, finding_id=source.finding_id, revision=source.revision)
            bound_review = next((review for review in reviews if review.id == source.review_id), None)
            if bound_review and bound_review.expires_at is not None and bound_review.is_expired(datetime.now(timezone.utc)):
                return _error_response(409, "finding_review_expired", "The contract's source agreement expired")
        approved = approve_contract(contract, reviewer_id=auth.actor_id)
        store.save_contract(approved)
        body = approved.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 200, body)
        return JSONResponse(status_code=200, content=body)

    @app.post("/campaigns", status_code=202)
    async def create_campaign(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        idempotency_key = _require_idempotency_key(request)

        try:
            raw_json = await request.json()
        except Exception:
            return _error_response(400, "validation_error", "Malformed JSON request body")

        payload = CreateCampaignRequest.model_validate(raw_json)
        raw_payload = payload.model_dump(mode="json")
        cached = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)

        project = store.get_project(payload.project_id)
        if project is None:
            return _error_response(404, "not_found", "Project not found", {"project_id": str(payload.project_id)})
        assert_tenant_scope(auth.to_tenant_context(), project.tenant_id)

        candidate = store.get_candidate(payload.candidate_manifest_id)
        if candidate is None:
            return _error_response(
                404, "not_found", "Candidate not found", {"candidate_manifest_id": str(payload.candidate_manifest_id)}
            )
        assert_tenant_scope(auth.to_tenant_context(), UUID(candidate["tenant_id"]))

        contract = store.get_contract(payload.contract_id)
        if contract is None:
            return _error_response(
                404, "not_found", "Contract not found", {"contract_id": str(payload.contract_id)}
            )
        assert_tenant_scope(auth.to_tenant_context(), contract.tenant_id)

        manifest_canonical = json.dumps(candidate, sort_keys=True, separators=(",", ":")).encode("utf-8")
        manifest_digest = "sha256:" + hashlib.sha256(manifest_canonical).hexdigest()

        cfg = SchedulerConfig(
            max_concurrent_trials=payload.concurrency_cap,
            lease_ttl_seconds=payload.lease_ttl_seconds,
            trial_timeout_seconds=payload.trial_timeout_seconds,
            max_spend_minor=payload.spend_cap_minor,
        )
        campaign, _trials = scheduler.create_campaign(
            tenant_id=auth.tenant_id,
            project_id=payload.project_id,
            candidate_manifest_id=payload.candidate_manifest_id,
            manifest_digest=manifest_digest,
            contract=contract,
            config=cfg,
            baseline_manifest_id=payload.baseline_manifest_id,
        )
        body = campaign.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 202, body)
        return JSONResponse(status_code=202, content=body)

    @app.get("/campaigns/{campaign_id}", status_code=200)
    async def get_campaign(campaign_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            campaign = scheduler.get_campaign(tenant_id=auth.tenant_id, campaign_id=campaign_id)
        except CampaignNotFoundError:
            snapshot = store.decided_campaign(campaign_id)
            if snapshot is None:
                raise
            campaign, _ = snapshot
            assert_tenant_scope(auth.to_tenant_context(), campaign.tenant_id)
        return JSONResponse(status_code=200, content=campaign.model_dump(mode="json"))

    @app.post("/campaigns/{campaign_id}/cancel", status_code=200)
    async def cancel_campaign(campaign_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        idempotency_key = _require_idempotency_key(request)

        raw_payload = {"campaign_id": str(campaign_id), "action": "cancel"}
        cached = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)

        cancelled = scheduler.cancel_campaign(tenant_id=auth.tenant_id, campaign_id=campaign_id)
        body = cancelled.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 200, body)
        return JSONResponse(status_code=200, content=body)

    @app.post("/campaigns/{campaign_id}/lease", status_code=200)
    async def acquire_campaign_lease(campaign_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        _require_idempotency_key(request)

        try:
            raw_json = await request.json()
        except Exception:
            return _error_response(400, "validation_error", "Malformed JSON request body")

        payload = AcquireLeaseRequest.model_validate(raw_json)
        lease = scheduler.acquire_lease(
            tenant_id=auth.tenant_id,
            campaign_id=campaign_id,
            worker_id=payload.worker_id,
        )
        if lease is None:
            return _error_response(409, "no_lease_available", "No queued trial or concurrency cap reached")
        return JSONResponse(status_code=200, content=lease.model_dump(mode="json"))

    @app.post("/trials/{trial_id}/result", status_code=200)
    async def ingest_trial_result(trial_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.TRIAL_REPORT)
        idempotency_key = _require_idempotency_key(request)

        if auth.worker_lease is None:
            raise AuthorizationError("Worker lease token required to report trial results")
        if auth.worker_lease.trial_id != trial_id:
            raise AuthorizationError("Worker lease is not bound to this trial")

        try:
            raw_json = await request.json()
        except Exception:
            return _error_response(400, "validation_error", "Malformed JSON request body")

        submission = TrialResultSubmission.model_validate(raw_json)
        evidence_obj: Evidence | None = None
        if submission.evidence is not None:
            evidence_obj = Evidence(
                id=uuid4(),
                tenant_id=auth.tenant_id,
                trial_id=trial_id,
                trace_ref=submission.evidence.trace_ref,
                initial_state_hash=submission.evidence.initial_state_hash,
                final_state_hash=submission.evidence.final_state_hash,
                ledger_entries=submission.evidence.ledger_entries,
                verification_passed=submission.evidence.verification_passed,
                artifact_digest=submission.evidence.artifact_digest,
                created_at=datetime.now(timezone.utc),
            )
            verifier.verify_stored_evidence(tenant_id=auth.tenant_id, evidence=evidence_obj)

        updated_trial = scheduler.ingest_result(
            tenant_id=auth.tenant_id,
            lease_id=auth.worker_lease.lease_id,
            worker_id=auth.worker_lease.worker_id,
            idempotency_key=idempotency_key,
            submission=submission,
        )
        if evidence_obj is not None:
            retained = scheduler.store_trial_evidence(
                tenant_id=auth.tenant_id,
                trial_id=trial_id,
                evidence=evidence_obj,
            )
            store.retain_trial_evidence(retained)
        return JSONResponse(status_code=200, content=updated_trial.model_dump(mode="json"))

    def retained_trial_evidence(auth: AuthContext, trial_id: UUID) -> Evidence | None:
        evidence = store.retained_trial_evidence(trial_id)
        if evidence is not None:
            assert_tenant_scope(auth.to_tenant_context(), evidence.tenant_id)
            return evidence
        return scheduler.get_trial_evidence(tenant_id=auth.tenant_id, trial_id=trial_id)

    @app.get("/trials/{trial_id}/evidence", status_code=200)
    async def get_trial_evidence(trial_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        evidence = retained_trial_evidence(auth, trial_id)
        if evidence is None:
            return _error_response(404, "not_found", f"Evidence for trial {trial_id} not found")
        verified = verifier.verify_stored_evidence(tenant_id=auth.tenant_id, evidence=evidence)
        return JSONResponse(status_code=200, content=verified.model_dump(mode="json"))

    @app.get("/campaigns/{campaign_id}/trials")
    async def campaign_trials(campaign_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            trials = scheduler.list_trials(tenant_id=auth.tenant_id, campaign_id=campaign_id)
        except CampaignNotFoundError:
            snapshot = store.decided_campaign(campaign_id)
            if snapshot is None:
                raise
            campaign, trials = snapshot
            assert_tenant_scope(auth.to_tenant_context(), campaign.tenant_id)
        return JSONResponse(content=[trial.model_dump(mode="json") for trial in trials])

    @app.get("/trials/{trial_id}/explorer")
    async def trial_explorer(trial_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        evidence = retained_trial_evidence(auth, trial_id)
        if evidence is None:
            return _error_response(404, "not_found", "Trial evidence is unavailable")
        if evidence.trial_id != trial_id:
            raise EvidenceTamperError("Evidence trial identity mismatch")
        verifier.verify_stored_evidence(tenant_id=auth.tenant_id, evidence=evidence)
        trace = artifacts.get_artifact(auth.tenant_id, evidence.trace_ref, expected_digest=evidence.artifact_digest)
        if not isinstance(trace, dict) or (trace.get("trial_id"), trace.get("tenant_id")) != (
            str(trial_id), str(auth.tenant_id),
        ):
            raise EvidenceTamperError("Trace tenant or trial identity mismatch")
        trace = redact_investigation(trace)
        # Preserve the verified recording for replay without publishing its payloads.
        for field in ("tool_arguments", "recorded_tool_exchanges"):
            if field in trace:
                trace[field] = {
                    "count": len(trace[field]),
                    "omission_reason": "Tool payloads are restricted to verification and replay.",
                }
        return JSONResponse(content={
            "evidence": evidence.model_dump(mode="json"),
            "trace": trace, "stateComparison": trace.get("state_comparison"),
        })

    @app.post("/trials/{trial_id}/replay")
    async def replay_trial(trial_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        _require_idempotency_key(request)
        try:
            raw_json = await request.json()
        except (ValueError, UnicodeError):
            return _error_response(400, "validation_error", "Malformed JSON request body")
        payload = TrialReplayRequest.model_validate(raw_json)
        evidence = retained_trial_evidence(auth, trial_id)
        if evidence is None:
            return _error_response(409, "replay_miss", "Trial has no recorded evidence")
        if payload.mode == "stateful_rerun":
            return _error_response(409, "rerun_unavailable", "No isolated candidate runtime configured")

        artifact = artifacts.get_artifact(
            auth.tenant_id, evidence.trace_ref, expected_digest=evidence.artifact_digest
        )
        if not isinstance(artifact, dict) or (
            artifact.get("tenant_id"), artifact.get("trial_id")
        ) != (str(auth.tenant_id), str(trial_id)):
            raise EvidenceTamperError("Replay artifact does not identify this tenant and trial")

        recordings = artifact.get("recorded_tool_exchanges")
        if not isinstance(recordings, list) or not recordings:
            return _error_response(409, "replay_miss", "Trial has no recorded tool exchanges")
        try:
            replay = RecordedToolReplay(recordings)
            requests = payload.requests
            if requests is None:
                requests = [record["request"] for record in recordings]
            responses = [replay.respond(tool_request) for tool_request in requests]
        except ReplayMiss as exc:
            return _error_response(409, "replay_miss", str(exc))
        except ValueError:
            return _error_response(422, "evidence_integrity_error", "Invalid replay data")
        return JSONResponse(
            status_code=200,
            content={
                "trial_id": str(trial_id),
                "status": "replayed",
                "diverged": False,
                "responses": redact_investigation(responses),
            },
        )

    @app.post("/campaigns/{campaign_id}/decision", status_code=201)
    async def evaluate_campaign_decision(campaign_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        idempotency_key = _require_idempotency_key(request)
        raw_payload = {"campaign_id": str(campaign_id)}

        replay = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if replay is not None:
            return JSONResponse(status_code=replay.status_code, content=replay.body)

        campaign = scheduler.get_campaign(tenant_id=auth.tenant_id, campaign_id=campaign_id)
        trials = scheduler.list_trials(tenant_id=auth.tenant_id, campaign_id=campaign_id)
        contract = store.get_contract(campaign.contract_id)
        candidate = store.get_candidate(campaign.candidate_manifest_id)
        if contract is None or candidate is None:
            return _error_response(404, "not_found", "Contract or candidate manifest not found")
        assert_tenant_scope(auth.to_tenant_context(), contract.tenant_id)
        assert_tenant_scope(auth.to_tenant_context(), UUID(candidate["tenant_id"]))

        manifest_canonical = json.dumps(candidate, sort_keys=True, separators=(",", ":")).encode("utf-8")
        expected_manifest_digest = "sha256:" + hashlib.sha256(manifest_canonical).hexdigest()

        by_stratum: dict[str, dict[str, int]] = {}
        trial_records = []
        regression_cases = {}
        missing_evidence_count = 0
        for t in trials:
            bucket = by_stratum.setdefault(
                t.stratum,
                {"valid": 0, "invalid": 0, "critical": 0, "noncritical": 0},
            )
            if t.job_status == "completed" and t.result in {"pass", "fail"}:
                retained = retained_trial_evidence(auth, t.id)
                if retained is None:
                    missing_evidence_count += 1
                else:
                    case = (t.stratum, t.result)
                    trace = None
                    try:
                        verifier.verify_stored_evidence(tenant_id=auth.tenant_id, evidence=retained)
                        if contract.finding_source and case in {("control", "pass"), ("changed", "fail")}:
                            trace = artifacts.get_artifact(
                                auth.tenant_id, retained.trace_ref, expected_digest=retained.artifact_digest,
                            )
                    except (EvidenceError, SimulatorTenantIsolationError):
                        missing_evidence_count += 1
                    else:
                        if retained.trial_id != t.id or (t.result == "pass" and not retained.verification_passed):
                            missing_evidence_count += 1
                        else:
                            trial_records.append({
                                "trial_id": str(t.id), "result": t.result,
                                "artifact_digest": retained.artifact_digest,
                                "evidence_url": f"/trials/{t.id}/explorer",
                            })
                            if (
                                isinstance(trace, dict)
                                and trace.get("trial_id") == str(t.id)
                                and trace.get("contract_digest") == contract.contract_digest
                                and trace.get("initial_state_hash") == retained.initial_state_hash
                                and trace.get("final_state_hash") == retained.final_state_hash
                                and trace.get("verification", {}).get("passed") is (t.result == "pass")
                            ):
                                paired = regression_cases.setdefault(retained.initial_state_hash, {})
                                paired.setdefault(t.stratum, {}).setdefault(retained.final_state_hash, trial_records[-1])
                bucket["valid"] += 1
                if t.result == "fail":
                    bucket["critical"] += 1
            else:
                bucket["invalid"] += 1

        summaries = [
            StratumSummary(
                stratum=st,
                valid_trials=counts["valid"],
                invalid_trials=counts["invalid"],
                critical_failures=counts["critical"],
                noncritical_failures=counts["noncritical"],
            )
            for st, counts in by_stratum.items()
        ]

        decision = gate_evaluator.evaluate(
            tenant_id=auth.tenant_id,
            campaign_id=campaign_id,
            contract=contract,
            expected_manifest_digest=expected_manifest_digest,
            actual_manifest_digest=campaign.manifest_digest,
            model_revision=candidate.get("model_revision"),
            require_pinned_model=True,
            stratum_summaries=summaries,
            missing_evidence_count=missing_evidence_count,
        )
        report = build_release_report(
            decision=decision, summaries=summaries, contract=contract,
        )
        report["trials"] = trial_records
        reviewed_source = None
        if regression_cases and contract.approval and (source := contract.finding_source) and decision.status == "BLOCK":
            finding = finding_revision(auth, source.finding_id, source.revision)
            if finding:
                reviews = findings.reviews(tenant_id=auth.tenant_id, finding_id=finding.id, revision=finding.revision)
                if (reviews and reviews[-1].id == source.review_id
                        and reviews[-1].is_current_agreement(datetime.now(timezone.utc))):
                    try:
                        finding_evidence(finding, validating=True)
                    except FindingEvidenceError:
                        pass
                    else:
                        reviewed_source = finding
        if reviewed_source:
            for paired in regression_cases.values():
                controls = paired.get("control", {})
                changed = paired.get("changed", {})
                control_state, control = next(iter(controls.items()), (None, None))
                changed_state, negative = next(iter(changed.items()), (None, None))
                if control_state == changed_state:
                    alternative = next((trial for state, trial in changed.items() if state != control_state), None)
                    if alternative:
                        negative = alternative
                    else:
                        control = next((trial for state, trial in controls.items() if state != changed_state), None)
                if control and negative:
                    report["regression_protection"] = {
                        "level": "L5", "control": control, "changed": negative,
                    }
                    break
        approval_history = sorted(
            (item for item in store.list_contracts(auth.tenant_id)
             if item.project_id == contract.project_id and item.contract_slug == contract.contract_slug
             and item.version <= contract.version and item.approval is not None),
            key=lambda item: item.version,
        )
        if approval_history:
            report["approvals"] = [{
                **item.approval.model_dump(mode="json"),
                "contract_id": str(item.id), "contract_version": item.version,
                "contract_digest": item.contract_digest,
            } for item in approval_history]
        body = store.save_release_report(auth.tenant_id, idempotency_key, raw_payload, decision, report, campaign, trials)
        return JSONResponse(status_code=201, content=body)

    @app.get("/decisions/{decision_id}", status_code=200)
    async def get_decision(decision_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        report = store.release_report(decision_id)
        if report is None:
            return _error_response(404, "not_found", f"Decision {decision_id} not found")
        decision = ReleaseDecision.model_validate(report["decision"])
        assert_tenant_scope(auth.to_tenant_context(), decision.tenant_id)
        if not gate_evaluator.verify_signature(decision):
            return _error_response(422, "decision_integrity_error", "Decision signature invalid")
        return JSONResponse(status_code=200, content=decision.model_dump(mode="json"))

    @app.get("/decisions/{decision_id}/report")
    async def get_release_report(decision_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        report = store.release_report(decision_id)
        if report is None:
            return _error_response(404, "not_found", "Release decision not found")
        decision = ReleaseDecision.model_validate(report["decision"])
        assert_tenant_scope(auth.to_tenant_context(), decision.tenant_id)
        if not gate_evaluator.verify_signature(decision):
            return _error_response(422, "decision_integrity_error", "Decision signature invalid")
        return JSONResponse(content={
            **report, "expired": decision.expires_at <= datetime.now(timezone.utc),
        })

    @app.post("/decisions/{decision_id}/github-check", status_code=200)
    async def create_github_check(decision_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        idempotency_key = _require_idempotency_key(request)

        try:
            raw_json = await request.json()
        except Exception:
            return _error_response(400, "validation_error", "Malformed JSON request body")

        payload = GitHubCheckRequest.model_validate(raw_json)
        raw_payload = {"decision_id": str(decision_id), **payload.model_dump(mode="json")}
        replay = store.check_or_reserve(auth.tenant_id, idempotency_key, raw_payload)
        if replay is not None:
            return JSONResponse(status_code=replay.status_code, content=replay.body)

        report = store.release_report(decision_id)
        if report is None:
            return _error_response(404, "not_found", f"Decision {decision_id} not found")
        decision = ReleaseDecision.model_validate(report["decision"])
        assert_tenant_scope(auth.to_tenant_context(), decision.tenant_id)

        snapshot = store.decided_campaign(decision.campaign_id)
        campaign = snapshot[0] if snapshot else scheduler.get_campaign(
            tenant_id=auth.tenant_id, campaign_id=decision.campaign_id,
        )
        candidate = store.get_candidate(campaign.candidate_manifest_id)
        if candidate is None:
            return _error_response(404, "not_found", "Candidate manifest not found")

        check = ci_adapter.build_check(
            tenant_id=auth.tenant_id,
            repository=payload.repository,
            head_sha=payload.head_sha,
            tested_commit_sha=str(candidate["commit_sha"]),
            current_manifest_digest=payload.manifest_digest,
            decision=decision,
        )
        body = check.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 200, body)
        return JSONResponse(status_code=200, content=body)

    frontend = Path(__file__).resolve().parents[2] / "frontend"
    yaml_browser = frontend.parent / "node_modules" / "yaml" / "browser"
    if frontend.is_dir():
        if yaml_browser.is_dir():
            app.mount("/app/vendor/yaml", StaticFiles(directory=yaml_browser), name="yaml")
        @app.get("/", include_in_schema=False)
        async def website():
            from fastapi.responses import RedirectResponse

            return RedirectResponse("/app/site.html")

        app.mount("/app", StaticFiles(directory=frontend, html=True), name="frontend")
    return app


def configured_forensics(*, only: str | None = None) -> ForensicsService:
    service = ForensicsService()
    revision = os.environ.get("EVALS_FORENSICS_MODEL_REVISION")
    tenant = os.environ.get("EVALS_FORENSICS_TENANT_ID")
    if revision and tenant:
        from backend.core.forensics import validate_revision
        from backend.core.forensics_adapter import Gpt2ForensicsAdapter
        validate_revision(revision)
        service.targets["gpt2"] = ForensicsTarget(
            tenant_id=UUID(tenant), model_id=Gpt2ForensicsAdapter.model_id, revision=revision,
            rights=tuple(os.environ.get("EVALS_FORENSICS_RIGHTS", "observe,instrument").split(",")),
            available_signals=("text", "activations"),
            behavioral_enabled=True,
            intervention_enabled=True,
            adapter_type=Gpt2ForensicsAdapter,
            tokenizer_version=revision,
            model_config_version=revision,
            isolated=True,
            adapter_factory=partial(
                Gpt2ForensicsAdapter, revision=revision, device=os.environ.get("EVALS_FORENSICS_DEVICE", "cpu"),
            ),
        )
    gray = [os.environ.get("EVALS_GRAY_BOX_" + key) for key in ("BASE_URL", "MODEL", "API_KEY", "TENANT_ID")]
    if any(gray):
        if not all(gray):
            raise ValueError("Gray-box provider requires BASE_URL, MODEL, API_KEY, and TENANT_ID")
        base_url, model, api_key, gray_tenant = gray
        config = GrayBoxConfiguration(base_url, model, api_key, os.environ.get("EVALS_GRAY_BOX_REVISION", ""))
        service.targets["gray-box"] = ForensicsTarget(
            tenant_id=UUID(gray_tenant), model_id=model, revision=config.revision,
            rights=("observe",), available_signals=("text", SIGNAL), adapter_type=GrayBoxAdapter,
            adapter_factory=config.adapter, gray_box_configuration=config.identity,
        )
    if manifest := os.environ.get("EVALS_MODEL_REGISTRY_PATH"):
        from backend.core.forensics_adapter import TransformerForensicsAdapter
        from backend.core.forensics_budget import estimate_run_budget
        from backend.core.model_registry import read_approved_checkpoints, resolve_approved_checkpoint

        hub_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
        cache = Path(os.environ.get("HF_HUB_CACHE", hub_home / "hub"))
        for entry in read_approved_checkpoints(manifest):
            if only is not None and entry.target_id != only:
                continue
            if entry.target_id in service.targets:
                raise ValueError(f"Model registry target conflicts with legacy target: {entry.target_id}")
            profile, snapshot, unavailable = None, None, None
            try:
                snapshot, profile = resolve_approved_checkpoint(entry, cache, TransformerForensicsAdapter.adapter_version)
            except ValueError as exc:
                unavailable = str(exc)
            except OSError:
                unavailable = "The pinned checkpoint cache could not be read"
            service.targets[entry.target_id] = ForensicsTarget(
                tenant_id=entry.tenant_id, model_id=entry.model_id, revision=entry.revision,
                rights=tuple(sorted(entry.rights)), available_signals=("text", "activations"),
                behavioral_enabled="behavioral" in entry.operations, intervention_enabled="intervention" in entry.operations,
                operations=entry.operations, adapter_type=TransformerForensicsAdapter,
                tokenizer_version=entry.tokenizer_revision, model_config_version=entry.revision, isolated=True,
                runtime_profile=profile, unavailable_reason=unavailable,
                resource_preflight=partial(estimate_run_budget, snapshot=snapshot, profile=profile,
                                           file_digests=entry.files, caps=entry.caps.model_dump()) if profile else None,
                adapter_factory=partial(
                    TransformerForensicsAdapter, model_id=entry.model_id, revision=entry.revision, checkpoint=entry,
                    cache=cache, runtime_fingerprint=(profile or {}).get("fingerprint"), device=entry.device,
                ),
            )
    return service


def get_app(*, local_identity: tuple[UUID, UUID] | None = None) -> FastAPI:
    """ASGI factory for Uvicorn (`uvicorn backend.api.app:get_app --factory`)."""
    paused = os.environ.get("EVALS_PAUSE_V05_PRODUCERS") == "1"
    return create_app(
        local_identity=local_identity,
        db_path=os.environ.get("EVALS_DB_PATH", "data/evals.db"),
        forensics_service=configured_forensics(),
        inline_investigation_worker=os.environ.get("EVALS_INVESTIGATION_WORKER", "inline") != "external",
        inline_checkpoint_comparison_worker=True,
        investigation_trace_endpoint=os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"),
        require_external_interventions=True,
        paired_verification_executor=None if paused else configured_paired_executor(),
        pause_v05_producers=paused,
    )

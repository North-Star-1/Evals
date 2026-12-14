"""
FastAPI control plane application with auth, RBAC, rate limiting, and OWASP headers.

Module: backend.api.app
"""

from __future__ import annotations

from datetime import datetime, timezone
from contextlib import asynccontextmanager
from functools import partial
import asyncio
import io
from pathlib import Path
import base64
import os
import hashlib
import json
import tempfile
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4
import zipfile

import httpx
from fastapi import FastAPI, Path as ApiPath, Request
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
from backend.core.idempotency import (
    IdempotencyConflictError,
    validate_idempotency_key,
)
from backend.core.rate_limit import DualLayerRateLimiter, RateLimitConfig
from backend.core.findings import FindingReviewRequest, FindingsRegistry
from backend.core.finding_evidence import FindingEvidenceError, resolve_claim
from backend.core.investigation_traces import inspect_run_trace
from backend.core import pilot
from backend.core.reference_suite import run_suite
from backend.core.forensics import CapturePlan, InternalIntervention, validate_revision
from backend.core.forensics_service import ForensicsService, ForensicsTarget
from backend.core.drift import compare_model_versions, compute_logit_lens
from backend.core.bundles import export_reproducibility_bundle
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
from backend.core.benchmarks import (
    BenchmarkPromotion,
    BenchmarkRunRequest,
    BenchmarkSpec,
    method_catalog,
    validate_promotion_evidence,
    within_tolerance,
)
from backend.core.investigation_worker import (
    InvestigationWorker, artifact_content, investigation_artifacts, redact_investigation,
    retention_days, run_trace,
)
from backend.core.investigation_telemetry import export_investigation_traces
from backend.core.intervention_experiments import InterventionPlan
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
from backend.core.storage import ControlPlaneStore
from backend.core.tenancy import TenantIsolationError, assert_tenant_scope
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
    rate_limit_config: RateLimitConfig | None = None,
    db_path: str | Path | None = None,
    artifact_store: ArtifactStore | None = None,
    forensics_service: ForensicsService | None = None,
    inline_investigation_worker: bool = True,
    investigation_trace_endpoint: str | None = None,
    require_external_interventions: bool = False,
) -> FastAPI:
    """Create and configure the EVALS control plane FastAPI application."""
    forensics = forensics_service or ForensicsService()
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

        background = [asyncio.create_task(retain_artifacts())]
        if investigation_trace_endpoint:
            background.append(asyncio.create_task(export_traces()))
        if inline_investigation_worker:
            investigation_worker.start()
        try:
            yield
        finally:
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            stopped = not inline_investigation_worker or investigation_worker.close()
            forensics.close()
            if stopped:
                findings.close()
                store.close()
    app = FastAPI(title="EVALS Control Plane", version="0.1.0", lifespan=lifespan)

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

    @app.get("/session")
    async def session(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        return JSONResponse(content={"role": auth.role.value, "tenant_id": str(auth.tenant_id),
                                     "actor_id": str(auth.actor_id)})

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
            if not operations:
                continue
            if operation is not None and operation not in operations:
                continue
            mode = "white_box" if operation in {"capture", "intervention"} or (
                operation is None and "behavioral" not in operations
            ) else "black_box"
            if mode == "black_box" and target.gray_box_configuration:
                mode = "gray_box"
            capability = forensics.capabilities(auth.tenant_id, key, mode)
            items.append({
                "target_id": key, "model_id": target.model_id, "model_revision": target.revision or None,
                "access_mode": mode, "approved_operations": operations,
                "available_signals": capability.allowed_signals,
                "unavailable_signals": capability.unavailable_signals,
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
            if not (target.supports_behavioral or target.supports_intervention):
                raise PermissionError("The target does not allow investigation comparisons")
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
            **{field: value if value is not None or field == "generation_settings" else plan.get(field)
               for field, value in metadata.items()},
        }

    @app.post("/investigations/{investigation_id}/plans", status_code=201)
    async def save_investigation_plan(
        request: Request, investigation_id: UUID, payload: ComparisonPlan | InterventionPlan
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
                payload.model_dump(mode="json", exclude={"question", "generation_settings"}),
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

    def queue_investigation_run(
        auth: AuthContext, investigation_id: UUID, payload: InvestigationRunRequest | None, key: str,
        *, benchmark: BenchmarkSpec | None = None,
    ) -> JSONResponse:
        tenant, investigation = str(auth.tenant_id), str(investigation_id)
        data = (
            {"benchmark_id": benchmark.id, "benchmark_version": benchmark.version}
            if benchmark else payload.model_dump(mode="json")
        )

        def new_run(record, plan, plan_version, source_run):
            operation = plan.get("operation", "behavioral")
            snapshot = record["target"]
            if operation == "intervention":
                if plan["retain_raw_tensors"]:
                    assert_permission(auth, Permission.TENSOR_EXPORT)
                if require_external_interventions and inline_investigation_worker:
                    raise ValueError("Start the API with EVALS_INVESTIGATION_WORKER=external for internal experiments")
                target = forensics.intervention_target(
                    auth.tenant_id, record["target_id"], retain_raw_tensors=plan["retain_raw_tensors"],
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
            benchmark_snapshot = source_run.get("benchmark") if source_run else None
            if benchmark:
                if target.model_id not in benchmark.supported_models:
                    raise ValueError("The approved model is outside this benchmark's supported scope")
                benchmark_snapshot = benchmark.run_snapshot()
            if benchmark_snapshot and target.adapter_version != benchmark_snapshot["adapter_version"]:
                raise ValueError("The pinned benchmark adapter version is unavailable")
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
        except ValueError as exc:
            return _error_response(409, "investigation_conflict", str(exc))
        if created and inline_investigation_worker:
            investigation_worker.wake()
        return JSONResponse(status_code=202, content=redact_investigation(body))

    @app.get("/benchmarks")
    def benchmark_catalog(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content=redact_investigation(store.benchmark_catalog(str(auth.tenant_id))))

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
    def register_benchmark(request: Request, payload: BenchmarkSpec) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        try:
            spec = store.register_benchmark(str(auth.tenant_id), key, payload.model_dump(mode="json"))
        except IdempotencyConflictError:
            raise
        except ValueError as exc:
            return _error_response(409, "benchmark_conflict", str(exc))
        return JSONResponse(status_code=201, content=redact_investigation(spec))

    @app.get("/benchmarks/{benchmark_id}/versions/{version}")
    def get_benchmark(
        request: Request, benchmark_id: str, version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        spec = store.get_benchmark(str(auth.tenant_id), benchmark_id, version)
        if spec is None:
            return _error_response(404, "not_found", "Benchmark version not found")
        return JSONResponse(content=redact_investigation(spec))

    @app.post("/benchmarks/{benchmark_id}/versions/{version}/runs", status_code=202)
    def run_benchmark(
        request: Request, benchmark_id: str, version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        payload: BenchmarkRunRequest,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        spec = store.get_benchmark(str(auth.tenant_id), benchmark_id, version)
        if spec is None:
            return _error_response(404, "not_found", "Benchmark version not found")
        benchmark = BenchmarkSpec.model_validate({
            field: spec[field] for field in BenchmarkSpec.model_fields
        })
        return queue_investigation_run(auth, payload.investigation_id, None, key, benchmark=benchmark)

    @app.post("/benchmarks/{benchmark_id}/versions/{version}/promote")
    def promote_benchmark(
        request: Request, benchmark_id: str, version: Annotated[int, ApiPath(ge=1, le=2**63 - 1)],
        payload: BenchmarkPromotion,
    ) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_APPROVE)
        key = _require_idempotency_key(request)
        data = payload.model_dump(mode="json")

        def verify(reference, reproduction):
            results = []
            for run in (reference, reproduction):
                spec = run.get("benchmark", {})
                result = run.get("benchmark_result", {})
                if (
                    (spec.get("id"), spec.get("version")) != (benchmark_id, version)
                    or run["status"] != "succeeded" or not result.get("eligible_pairs")
                    or result["excluded_pairs"]
                ):
                    raise ValueError("Both runs must be complete evaluations of this benchmark version")
                validate_promotion_evidence(benchmark_id, spec, result)
                manifests = {item["id"]: item for item in run.get("artifacts", [])}
                now = datetime.now(timezone.utc)
                for evidence in result["evidence_refs"]:
                    manifest = manifests.get(evidence["artifact_id"])
                    if manifest is None or manifest["digest"] != evidence["artifact_digest"]:
                        raise ValueError("Benchmark evidence digest cannot be verified")
                    artifact_content(run_artifacts, auth.tenant_id, manifest, now)
                results.append(result)
            if not reference.get("submitted_by") or reference["submitted_by"] == reproduction.get("submitted_by"):
                raise ValueError("The reproduction must be submitted by an independent actor")
            if (
                reference["target"] != reproduction["target"]
                or reference.get("_collector_configuration") != reproduction.get("_collector_configuration")
            ):
                raise ValueError("Reproduction must use the same approved target scope")
            revisions = [
                {arm["observed_revision"] for arm in run["observations"]}
                for run in (reference, reproduction)
            ]
            if len(revisions[0]) != 1 or None in revisions[0] or revisions[0] != revisions[1]:
                raise ValueError("Reproduction requires matching, known observed model revisions")
            original, repeated = results
            tolerance = reference["benchmark"]["absolute_tolerance"]
            if not within_tolerance(original, repeated, tolerance):
                raise ValueError("Reproduction falls outside the pinned tolerance")
            return {**data, "reviewed_by": str(auth.actor_id), "reviewed_at": now.isoformat()}

        try:
            spec = store.promote_benchmark(str(auth.tenant_id), benchmark_id, version, key, data, verify)
        except IdempotencyConflictError:
            raise
        except KeyError as exc:
            return _error_response(404, "not_found", str(exc.args[0]))
        except (ValueError, ArtifactNotFoundError, EvidenceTamperError, ArtifactUnavailableError) as exc:
            return _error_response(409, "benchmark_conflict", str(exc))
        return JSONResponse(content=redact_investigation(spec))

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
        if trace.get("expired") or trace["retention_until"] <= now.isoformat():
            return "expired"
        return "available"

    def retained_artifact(tenant_id: UUID, reference: dict, now: datetime):
        if reference["retention_until"] <= now.isoformat():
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
    def investigation_run(request: Request, investigation_id: UUID, run_id: UUID) -> JSONResponse:
        auth, run = load_inspection(request, investigation_id, run_id)
        if run is None:
            return _error_response(404, "not_found", "Investigation run not found")
        now = datetime.now(timezone.utc)
        trace = run.pop("_trace", None)
        run.pop("_collector_configuration", None)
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
        if reference["redaction_class"] == "raw_tensors":
            try:
                require_raw_artifact_access(auth, run)
            except (KeyError, PermissionError):
                return _error_response(403, "forensics_scope_denied", "Raw tensor export permission is required")
        availability, content = retained_artifact(auth.tenant_id, reference, datetime.now(timezone.utc))
        if availability != "available":
            status = {"missing": 404, "expired": 410, "digest_mismatch": 422, "unavailable": 503}[availability]
            return _error_response(status, availability, "Investigation evidence is unavailable")
        headers = {}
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
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        try:
            target = forensics.intervention_target(auth.tenant_id, payload.target_id)
            capability = forensics.capabilities(auth.tenant_id, payload.target_id, payload.mode)
            if not capability.can_intervene or "activations" not in capability.allowed_signals:
                raise PermissionError("White-box intervention rights are required for causal sweep")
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
        body = redact_investigation(result)
        store.save_response(auth.tenant_id, key, raw, 200, body)
        return JSONResponse(status_code=200, content=body)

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
    ) -> Response:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        record = store.get_investigation(str(auth.tenant_id), str(investigation_id))
        if record is None:
            return _error_response(404, "not_found", "Investigation not found")
        redacted = redact_investigation(record)
        inv_id_str = str(investigation_id)
        model_identity = {
            "target_id": redacted.get("target_id"),
            "model_id": redacted.get("model_id"),
            "revision": redacted.get("model_revision"),
        }
        experiment_plan = redacted.get("plan") or {"investigation_id": inv_id_str}
        runs = redacted.get("runs") or []
        evidence_level = "L3" if any(r.get("outcome") for r in runs) else "L2"
        with tempfile.TemporaryDirectory() as tmpdir:
            bundle_dir = export_reproducibility_bundle(
                tmpdir,
                investigation_id=inv_id_str,
                model_identity=model_identity,
                experiment_plan=experiment_plan,
                traces=runs,
                evidence_level=evidence_level,
            )
            manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
            if format == "zip":
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for file_path in sorted(bundle_dir.rglob("*")):
                        if file_path.is_file():
                            zf.write(file_path, arcname=file_path.relative_to(bundle_dir.parent).as_posix())
                return Response(
                    content=buf.getvalue(),
                    media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="investigation-{inv_id_str}.zip"'},
                )
            return JSONResponse(
                status_code=200,
                content={
                    "investigation_id": inv_id_str,
                    "evidence_level": manifest["evidence_level"],
                    "manifest": manifest,
                    "bundle_files": sorted(manifest["files"].keys()),
                },
            )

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
                if latest.disposition == "agree" and finding.interpretation == "supported":
                    result["validation_status"] = "validated"
        return redact_investigation(result)

    def finding_evidence(finding: Finding, *, validating: bool = False) -> list[dict]:
        now = datetime.now(timezone.utc)
        runs = {}
        resolved = []
        for claim in finding.claims:
            if claim.run_id not in runs:
                runs[claim.run_id] = store.get_investigation_run(
                    str(finding.tenant_id), str(finding.investigation_id), str(claim.run_id),
                )
            resolved.append(resolve_claim(
                finding, claim, runs[claim.run_id],
                lambda ref: retained_artifact(finding.tenant_id, ref, now),
                validating=validating,
            ))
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
        if payload.disposition == "agree":
            try:
                finding_evidence(finding, validating=True)
            except FindingEvidenceError as exc:
                return _error_response(409, "invalid_finding_evidence", str(exc))
        saved = findings.review(finding=finding, reviewer_id=auth.actor_id, payload=payload, key=key)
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
        return queue_investigation_run(
            auth, finding.investigation_id,
            InvestigationRunRequest(plan_version=claim.plan_version, source_run_id=claim.run_id), key,
        )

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
            if not reviews or reviews[-1].disposition != "agree" or finding.interpretation != "supported":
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
                artifact_digests=sorted({item.artifact_digest for claim in finding.claims for item in claim.observations}),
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
                    try:
                        verifier.verify_stored_evidence(tenant_id=auth.tenant_id, evidence=retained)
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
        app.mount("/app", StaticFiles(directory=frontend, html=True), name="frontend")
    return app


def configured_forensics() -> ForensicsService:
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
    return service


def get_app() -> FastAPI:
    """ASGI factory for Uvicorn (`uvicorn backend.api.app:get_app --factory`)."""
    return create_app(
        db_path=os.environ.get("EVALS_DB_PATH", "data/evals.db"),
        forensics_service=configured_forensics(),
        inline_investigation_worker=os.environ.get("EVALS_INVESTIGATION_WORKER", "inline") != "external",
        investigation_trace_endpoint=os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"),
        require_external_interventions=True,
    )

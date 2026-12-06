"""
FastAPI control plane application with auth, RBAC, rate limiting, and OWASP headers.

Module: backend.api.app
"""

from __future__ import annotations

from datetime import datetime, timezone
from contextlib import asynccontextmanager, suppress
import asyncio
from pathlib import Path
import base64
import os
import hashlib
import json
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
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
    DeterministicVerifier,
    EvidenceTamperError,
    EvidenceError,
    MissingEvidenceError,
    redact_payload,
)
from backend.core.idempotency import (
    IdempotencyConflictError,
    validate_idempotency_key,
)
from backend.core.rate_limit import DualLayerRateLimiter, RateLimitConfig
from backend.core.findings import FindingsRegistry
from backend.core.forensics import CapturePlan, InternalIntervention
from backend.core.forensics_service import ForensicsService, ForensicsTarget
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
) -> FastAPI:
    """Create and configure the EVALS control plane FastAPI application."""
    forensics = forensics_service or ForensicsService()
    @asynccontextmanager
    async def lifespan(_app):
        async def retain_artifacts():
            while True:
                artifacts.purge_expired()
                await asyncio.sleep(60)
        retention_task = asyncio.create_task(retain_artifacts())
        try:
            yield
        finally:
            retention_task.cancel()
            with suppress(asyncio.CancelledError):
                await retention_task
            forensics.close()
    app = FastAPI(title="EVALS Control Plane", version="0.1.0", lifespan=lifespan)

    tokens = token_service or TokenService()
    rate_limiter = DualLayerRateLimiter(rate_limit_config)
    resolved_db = db_path if db_path is not None else os.environ.get("EVALS_DB_PATH", ":memory:")
    store = ControlPlaneStore(resolved_db)
    findings = FindingsRegistry(resolved_db)
    scheduler = CampaignScheduler(token_service=tokens)
    artifacts = artifact_store or ArtifactStore()
    verifier = DeterministicVerifier(artifact_store=artifacts)
    gate_evaluator = ReleaseGateEvaluator()
    ci_adapter = GitHubCiAdapter(gate_evaluator=gate_evaluator)
    decisions_store: dict[UUID, ReleaseDecision] = {}
    decision_reports: dict[UUID, dict[str, Any]] = {}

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
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(
            400,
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
        return JSONResponse(content={"role": auth.role.value, "tenant_id": str(auth.tenant_id)})

    @app.get("/forensics/targets")
    async def forensics_targets(request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        return JSONResponse(content=[{
            "target_id": key, "model_id": target.model_id, "model_revision": target.revision,
        } for key, target in forensics.targets.items() if target.tenant_id == auth.tenant_id and target.approved])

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

    @app.post("/forensics/jobs", status_code=202)
    async def create_forensics_job(request: Request, payload: ForensicsJobRequest) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_WRITE)
        key = _require_idempotency_key(request)
        assert_tenant_scope(auth.to_tenant_context(), payload.plan.tenant_id)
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
    async def get_forensics_job(job_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        try:
            return JSONResponse(content=forensics.get(auth.tenant_id, str(job_id)))
        except KeyError:
            return _error_response(404, "not_found", "Forensics job not found or expired")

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
        if payload.validation_status != "draft" or payload.reviewer_id is not None:
            assert_permission(auth, Permission.CONTRACT_APPROVE)
            if payload.reviewer_id != auth.actor_id:
                return _error_response(400, "validation_error", "Reviewer must match authenticated actor")
        project = store.get_project(payload.project_id)
        if project is None:
            return _error_response(404, "not_found", "Project not found")
        assert_tenant_scope(auth.to_tenant_context(), project.tenant_id)
        raw = {"operation": "finding", **payload.model_dump(mode="json")}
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
        return JSONResponse(content={"revisions": [item.model_dump(mode="json") for item in history]})

    @app.post("/findings/{finding_id}/contracts", status_code=201)
    async def draft_finding_contract(finding_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CONTRACT_WRITE)
        key = _require_idempotency_key(request)
        history = findings.history(tenant_id=auth.tenant_id, finding_id=finding_id)
        if not history:
            return _error_response(404, "not_found", "Finding not found")
        finding = history[-1]
        if finding.validation_status != "validated" or finding.reviewer_id is None:
            return _error_response(409, "finding_unvalidated", "Finding requires reviewer validation")
        try:
            raw_json = await request.json()
        except (ValueError, UnicodeError):
            return _error_response(400, "validation_error", "Malformed JSON request body")
        payload = CreateContractRequest.model_validate(raw_json)
        if payload.project_id != finding.project_id:
            return _error_response(400, "validation_error", "Finding project mismatch")
        raw = {
            "operation": "finding_contract",
            "finding_id": str(finding_id),
            **payload.model_dump(mode="json"),
        }
        cached = store.check_or_reserve(auth.tenant_id, key, raw)
        if cached is not None:
            return JSONResponse(status_code=cached.status_code, content=cached.body)
        spec = parse_contract_spec(payload.spec, fmt=payload.format)
        draft = compile_contract(
            spec={**spec, "source_type": "finding", "finding_refs": [str(finding.id)]},
            tenant_id=auth.tenant_id,
            project_id=finding.project_id,
        )
        store.save_contract(draft)
        body = draft.model_dump(mode="json")
        store.save_response(auth.tenant_id, key, raw, 201, body)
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
        campaign = scheduler.get_campaign(tenant_id=auth.tenant_id, campaign_id=campaign_id)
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
            scheduler.store_trial_evidence(
                tenant_id=auth.tenant_id,
                trial_id=trial_id,
                evidence=evidence_obj,
            )
        return JSONResponse(status_code=200, content=updated_trial.model_dump(mode="json"))

    @app.get("/trials/{trial_id}/evidence", status_code=200)
    async def get_trial_evidence(trial_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        evidence = scheduler.get_trial_evidence(tenant_id=auth.tenant_id, trial_id=trial_id)
        if evidence is None:
            return _error_response(404, "not_found", f"Evidence for trial {trial_id} not found")
        verified = verifier.verify_stored_evidence(tenant_id=auth.tenant_id, evidence=evidence)
        return JSONResponse(status_code=200, content=verified.model_dump(mode="json"))

    @app.get("/campaigns/{campaign_id}/trials")
    async def campaign_trials(campaign_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        trials = scheduler.list_trials(tenant_id=auth.tenant_id, campaign_id=campaign_id)
        return JSONResponse(content=[trial.model_dump(mode="json") for trial in trials])

    @app.get("/trials/{trial_id}/explorer")
    async def trial_explorer(trial_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        evidence = scheduler.get_trial_evidence(tenant_id=auth.tenant_id, trial_id=trial_id)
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
        trace = redact_payload(trace)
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
        evidence = scheduler.get_trial_evidence(tenant_id=auth.tenant_id, trial_id=trial_id)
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
                "responses": responses,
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
        missing_evidence_count = 0
        for t in trials:
            bucket = by_stratum.setdefault(
                t.stratum,
                {"valid": 0, "invalid": 0, "critical": 0, "noncritical": 0},
            )
            if t.job_status == "completed" and t.result in {"pass", "fail"}:
                retained = scheduler.get_trial_evidence(tenant_id=auth.tenant_id, trial_id=t.id)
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
        decisions_store[decision.id] = decision
        decision_reports[decision.id] = build_release_report(
            decision=decision, summaries=summaries, contract=contract,
        )
        approval_history = sorted(
            (item for item in store.list_contracts(auth.tenant_id)
             if item.project_id == contract.project_id and item.contract_slug == contract.contract_slug
             and item.version <= contract.version and item.approval is not None),
            key=lambda item: item.version,
        )
        if approval_history:
            decision_reports[decision.id]["approvals"] = [{
                **item.approval.model_dump(mode="json"),
                "contract_id": str(item.id), "contract_version": item.version,
                "contract_digest": item.contract_digest,
            } for item in approval_history]
        body = decision.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 201, body)
        return JSONResponse(status_code=201, content=body)

    @app.get("/decisions/{decision_id}", status_code=200)
    async def get_decision(decision_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        decision = decisions_store.get(decision_id)
        if decision is None:
            return _error_response(404, "not_found", f"Decision {decision_id} not found")
        assert_tenant_scope(auth.to_tenant_context(), decision.tenant_id)
        if not gate_evaluator.verify_signature(decision):
            return _error_response(422, "decision_integrity_error", "Decision signature invalid")
        return JSONResponse(status_code=200, content=decision.model_dump(mode="json"))

    @app.get("/decisions/{decision_id}/report")
    async def get_release_report(decision_id: UUID, request: Request) -> JSONResponse:
        auth = _authenticate(request)
        assert_permission(auth, Permission.CAMPAIGN_READ)
        decision = decisions_store.get(decision_id)
        if decision is None:
            return _error_response(404, "not_found", "Release decision not found")
        assert_tenant_scope(auth.to_tenant_context(), decision.tenant_id)
        if not gate_evaluator.verify_signature(decision):
            return _error_response(422, "decision_integrity_error", "Decision signature invalid")
        report = decision_reports.get(decision_id)
        if report is None:
            return _error_response(404, "not_found", "Release report snapshot is unavailable")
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

        decision = decisions_store.get(decision_id)
        if decision is None:
            return _error_response(404, "not_found", f"Decision {decision_id} not found")
        assert_tenant_scope(auth.to_tenant_context(), decision.tenant_id)

        campaign = scheduler.get_campaign(tenant_id=auth.tenant_id, campaign_id=decision.campaign_id)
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


def get_app() -> FastAPI:
    """ASGI factory for Uvicorn (`uvicorn backend.api.app:get_app --factory`)."""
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
            adapter_factory=lambda **kwargs: Gpt2ForensicsAdapter(
                revision=revision, device=os.environ.get("EVALS_FORENSICS_DEVICE", "cpu"), **kwargs,
            ),
        )
    return create_app(db_path=os.environ.get("EVALS_DB_PATH", "data/evals.db"), forensics_service=service)

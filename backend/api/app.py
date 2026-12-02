"""
FastAPI control plane application with auth, RBAC, rate limiting, and OWASP headers.

Module: backend.api.app
"""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field, ValidationError

from backend.core.auth import (
    AuthContext,
    AuthenticationError,
    AuthorizationError,
    Permission,
    TokenService,
    assert_permission,
)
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
from backend.core.idempotency import (
    IdempotencyConflictError,
    validate_idempotency_key,
)
from backend.core.rate_limit import DualLayerRateLimiter, RateLimitConfig
from backend.core.storage import ControlPlaneStore
from backend.core.tenancy import TenantIsolationError, assert_tenant_scope
from backend.schemas.entities import (
    CandidateManifest,
    CommitSha,
    IsolationPolicy,
    Project,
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
) -> FastAPI:
    """Create and configure the EVALS control plane FastAPI application."""
    app = FastAPI(title="EVALS Control Plane", version="0.1.0")

    tokens = token_service or TokenService()
    rate_limiter = DualLayerRateLimiter(rate_limit_config)
    resolved_db = db_path if db_path is not None else os.environ.get("EVALS_DB_PATH", ":memory:")
    store = ControlPlaneStore(resolved_db)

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

        decision = rate_limiter.check(ip_address=client_ip, actor_id=actor_id)
        rl_headers = decision.to_headers()

        if not decision.allowed:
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
            created_at=datetime.now(timezone.utc),
        )
        store.save_project(project)
        body = project.model_dump(mode="json")
        store.save_response(auth.tenant_id, idempotency_key, raw_payload, 201, body)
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

    return app


def get_app() -> FastAPI:
    """ASGI factory for Uvicorn (`uvicorn backend.api.app:get_app --factory`)."""
    return create_app(db_path=os.environ.get("EVALS_DB_PATH", "data/evals.db"))

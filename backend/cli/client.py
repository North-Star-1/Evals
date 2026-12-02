"""
HTTP client configuration and auth/idempotency header helpers for the EVALS CLI.

Module: backend.cli.client
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import yaml

DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT_SECONDS = 30.0


class CliConfigError(ValueError):
    """Raised when required CLI configuration or auth credentials are missing."""


def load_workspace_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load optional evals.yaml configuration if present in the working directory."""
    path = config_path or Path("evals.yaml")
    if not path.exists() or not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def resolve_api_url(explicit_url: str | None = None) -> str:
    """Resolve control plane base URL from flag, environment, evals.yaml, or default."""
    if explicit_url and explicit_url.strip():
        return explicit_url.strip().rstrip("/")
    env_url = os.environ.get("EVALS_API_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    cfg_url = str(load_workspace_config().get("api_url", "")).strip()
    if cfg_url:
        return cfg_url.rstrip("/")
    return DEFAULT_API_URL


def resolve_api_token() -> str:
    """Resolve bearer token from EVALS_API_TOKEN environment variable."""
    token = os.environ.get("EVALS_API_TOKEN", "").strip()
    if not token:
        raise CliConfigError("Missing EVALS_API_TOKEN environment variable")
    return token


def build_auth_headers(*, token: str, idempotent: bool = False) -> dict[str, str]:
    """Build Authorization and optional Idempotency-Key headers."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if idempotent:
        headers["Idempotency-Key"] = str(uuid4())
    return headers


def build_http_client(api_url: str) -> httpx.Client:
    """Create a configured httpx.Client with bounded timeout."""
    return httpx.Client(base_url=api_url, timeout=DEFAULT_TIMEOUT_SECONDS)

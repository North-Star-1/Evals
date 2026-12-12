"""Allowlisted metadata collection for an approved Chat Completions target."""

import hmac
import json
import re
from urllib.parse import urlsplit

import httpx
from pydantic import Field

from backend.schemas.entities import StrictModel


SIGNAL = "response_metadata"
_FINISH_REASONS = {"stop", "length", "content_filter", "tool_calls", "function_call"}
_PROVIDER_ID = re.compile(r"[a-zA-Z0-9_.:/-]{1,200}")


class SignalCheckRequest(StrictModel):
    signal: str = Field(pattern=r"^response_metadata$")
    prompt: str = Field(min_length=1, max_length=8192)
    seed: int = Field(strict=True, ge=0, le=2**32 - 1)


def unavailable(reason: str) -> dict:
    return {"status": "unavailable", "reason": reason}


class GrayBoxConfiguration:
    def __init__(self, base_url: str, model_id: str, api_key: str, revision: str):
        parsed = urlsplit(base_url)
        if parsed.scheme != "https" or not parsed.hostname or any(
            (parsed.username, parsed.password, parsed.query, parsed.fragment)
        ):
            raise ValueError("The approved gray-box provider requires an HTTPS base URL")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model_id, self.revision, self.api_key = model_id, revision, api_key
        identity = json.dumps([self.url, model_id, revision, GrayBoxAdapter.adapter_version])
        self.identity = hmac.digest(api_key.encode(), identity.encode(), "sha256").hex()

    def adapter(self, *, prompt: str):
        return GrayBoxAdapter(self, prompt)


class GrayBoxAdapter:
    adapter_version = "chat-completions-v1"
    generation_settings = {"temperature": 0, "max_tokens": 256}

    def __init__(self, config: GrayBoxConfiguration, prompt: str):
        self.config, self.prompt = config, prompt
        self.model_id = config.model_id
        self.revision = None

    def generate(self, *, seed: int, timeout: float = 10) -> dict:
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
                response = client.post(
                    self.config.url,
                    headers={"Authorization": f"Bearer {self.config.api_key}"},
                    json={
                        "model": self.model_id, "seed": seed, **self.generation_settings,
                        "messages": [{"role": "user", "content": self.prompt}],
                    },
                )
                if not response.is_success:
                    return {"signals": {SIGNAL: unavailable("Provider request failed.")}}
                payload = response.json()
        except httpx.HTTPError:
            return {"signals": {SIGNAL: unavailable("Provider request failed.")}}
        except ValueError:
            return {"signals": {SIGNAL: unavailable("Invalid provider response.")}}
        if not isinstance(payload, dict):
            return {"signals": {SIGNAL: unavailable("Invalid provider response.")}}

        revision = payload.get("model")
        if (
            isinstance(revision, str) and _PROVIDER_ID.fullmatch(revision)
            and self.config.api_key not in revision
            and (revision != self.model_id or revision == self.config.revision)
        ):
            self.revision = revision
        choices = payload.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        choice = choice if isinstance(choice, dict) else {}
        message = choice.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if isinstance(text, str):
            text = text.replace(self.config.api_key, "[REDACTED]")
        finish = choice.get("finish_reason")
        response_id = payload.get("id")
        if finish is None:
            signal = unavailable("Missing finish_reason in provider response.")
        elif (
            not isinstance(finish, str) or finish not in _FINISH_REASONS
            or not isinstance(response_id, str) or not _PROVIDER_ID.fullmatch(response_id)
            or self.config.api_key in response_id
        ):
            signal = unavailable("Invalid finish_reason or response provenance.")
        else:
            signal = {
                "status": "available", "value": {"finish_reason": finish},
                "provenance": {
                    "source": "provider_response", "provider_response_id": response_id,
                    "observed_revision": self.revision,
                },
            }
        return {"text": text, "signals": {SIGNAL: signal}}

"""Typed submissions, bounded polling, and signed publication checks."""

from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
import re
import time
from uuid import UUID, uuid4

import httpx
from pydantic import AwareDatetime, Field, TypeAdapter, ValidationError

from backend.core.behavioral_comparison_models import CheckpointComparisonRun, ComparisonReceipt
from backend.core.checkpoint_compatibility import ComparisonPreflight, ComparisonPreflightRequest
from backend.core.datasets import DatasetSpec, SplitName, compute_dataset_digest
from backend.core.idempotency import compute_request_hash, validate_idempotency_key
from backend.core.mechanistic_bundle import MAX_BUNDLE_BYTES, verify_bundle
from backend.core.mechanistic_contracts import TenantSourceTrust
from backend.core.mechanistic_decisions import (
    MechanisticDecisionView, combine_decisions, verify_release_signature,
)
from backend.core.mechanistic_lifecycle import MechanisticVersion
from backend.core.paired_plan import SubmitVerification, VerificationSubmissionReceipt
from backend.core.registration_dispatch import CreateModelVersion, ModelRegistrationReceipt, ModelVersionLineage, RegistrationEvent, VerificationRun
from backend.core.verification_triggers import CiTrigger, CiTriggerReceipt, VerificationTriggerEvent


VERDICT_EXIT = {"PASS": 0, "BLOCK": 1, "INSUFFICIENT EVIDENCE": 2}
TERMINAL = {"succeeded", "inconclusive", "failed", "interrupted", "rejected", "skipped", "cancelled"}
_TRUST = TypeAdapter(dict[UUID, TenantSourceTrust])


class IntegrationError(ValueError):
    def __init__(self, code, *, receipt=None):
        super().__init__(code)
        self.code, self.receipt = code, receipt


class WaitTimeout(IntegrationError):
    def __init__(self, receipt):
        super().__init__("verification_timeout", receipt=receipt)


class DatasetRecord(DatasetSpec):
    content_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    split_counts: dict[SplitName, int]
    created_at: AwareDatetime
    created_by: UUID


def read_file(path, limit):
    with Path(path).open("rb") as input_file:
        raw = input_file.read(limit + 1)
    if len(raw) > limit:
        raise IntegrationError("integration_file_too_large")
    return raw


def read_trust(path, tenant):
    try:
        trust = _TRUST.validate_json(read_file(path, 256 * 1024)).get(tenant)
    except (OSError, ValidationError) as exc:
        raise IntegrationError("invalid_public_trust") from exc
    if trust is None:
        raise IntegrationError("tenant_public_trust_missing")
    return trust


def api_origin(value, *, https_only=False):
    url = httpx.URL(value)
    loopback = url.host in {"localhost", "127.0.0.1", "::1"}
    if (not url.host or url.userinfo or url.path != "/" or url.query or url.fragment
            or not (url.scheme == "https" or (url.scheme == "http" and loopback and not https_only))):
        raise IntegrationError("invalid_api_origin")
    return str(url).rstrip("/")


def checked_release(view, trust, *, tenant, project, candidate, artifact, required, now=None):
    signed = view.signed
    report = signed.report
    manifest = report.manifest
    verify_release_signature(signed, trust)
    if (manifest.tenant_id, manifest.project_id, manifest.candidate_version_id, manifest.artifact_digest) != (
        tenant, project, candidate, artifact,
    ):
        raise IntegrationError("release_candidate_scope_mismatch")
    if (len(manifest.required) != len(required)
            or {(row.contract_id, row.contract_version, row.contract_digest) for row in manifest.required} != required
            or tuple(row.selection for row in report.required) != manifest.required):
        raise IntegrationError("release_required_scope_mismatch")
    if not view.current or view.current_reasons:
        raise IntegrationError("release_not_current")
    if report.expires_at is not None and (now or datetime.now(timezone.utc)) >= report.expires_at:
        raise IntegrationError("release_evidence_expired")
    expected = combine_decisions(report.common_identity_valid, [row.decision for row in report.required])
    if expected != report.decision or view.reliance_allowed != (expected in ("PASS", "BLOCK")):
        raise IntegrationError("release_verdict_mismatch")
    if view.reliance_allowed and (report.expires_at is None or manifest.runtime_fingerprint is None):
        raise IntegrationError("release_evidence_unbound")
    return signed


class EvalsClient:
    def __init__(self, url, token, *, transport_client=None, request_seconds=15):
        self.origin = api_origin(url)
        if not token or not isfinite(request_seconds) or request_seconds <= 0:
            raise IntegrationError("invalid_client_configuration")
        self.token, self.request_seconds = token, request_seconds
        self._owns = transport_client is None
        self._http = transport_client if transport_client is not None else httpx.Client(trust_env=False)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self._owns:
            self._http.close()

    def _request(self, method, path, schema, *, payload=None, key=None, deadline=None, missing_release=False):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if key is not None:
            headers["Idempotency-Key"] = validate_idempotency_key(key)
        timeout = self.request_seconds if deadline is None else min(self.request_seconds, deadline - time.monotonic())
        if timeout <= 0:
            raise httpx.TimeoutException("Polling deadline expired")
        try:
            with self._http.stream(method, self.origin + path, headers=headers, timeout=timeout, follow_redirects=False,
                                   json=payload.model_dump(mode="json") if payload is not None else None) as response:
                if response.status_code not in (200, 201, 202) and not (missing_release and response.status_code == 404):
                    raise IntegrationError(f"evals_http_{response.status_code}")
                raw = bytearray()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    if deadline is not None and time.monotonic() >= deadline:
                        raise httpx.TimeoutException("Polling deadline expired")
                    raw.extend(chunk)
                    if len(raw) > MAX_BUNDLE_BYTES:
                        raise IntegrationError("response_too_large")
                if response.status_code == 404:
                    if TypeAdapter(dict).validate_json(bytes(raw)).get("error") == "release_not_published":
                        return None
                    raise IntegrationError("evals_http_404")
                return schema.model_validate_json(bytes(raw))
        except ValidationError as exc:
            raise IntegrationError("invalid_evals_response") from exc
        except httpx.TimeoutException:
            raise
        except httpx.HTTPError as exc:
            raise IntegrationError("evals_transport_error") from exc

    @staticmethod
    def verify_bundle(raw, trust, approval_trust, *, tenant, decision_id=None):
        return verify_bundle(raw, trust, approval_trust, expected_tenant=tenant, expected_decision=decision_id)

    def _submit(self, path, payload, schema, key):
        return self._request("POST", path, schema, payload=payload, key=key if key is not None else str(uuid4()))

    def register_version(self, payload: CreateModelVersion, *, key=None) -> ModelRegistrationReceipt:
        receipt = self._submit("/v1/model-versions", payload, ModelRegistrationReceipt, key)
        if (receipt.model_version.project_id != payload.project_id or receipt.model_version.target_id != payload.target_id
                or receipt.status_url != f"/v1/registration-events/{receipt.event_id}"):
            raise IntegrationError("registration_receipt_mismatch")
        return receipt

    def model_version(self, candidate: UUID) -> ModelVersionLineage:
        candidate = UUID(str(candidate))
        model = self._request("GET", f"/v1/model-versions/{candidate}", ModelVersionLineage)
        if model.id != candidate:
            raise IntegrationError("model_version_mismatch")
        return model

    def contract_version(self, contract_id: UUID, version: int) -> MechanisticVersion:
        contract_id = UUID(str(contract_id))
        if type(version) is not int or not 1 <= version <= 2**63 - 1:
            raise IntegrationError("invalid_contract_version")
        model = self._request("GET", f"/v1/mechanistic-contracts/{contract_id}/versions/{version}", MechanisticVersion)
        if (model.id, model.version) != (contract_id, version):
            raise IntegrationError("contract_version_mismatch")
        return model

    def dataset_comparison(self, dataset_id, version, reference, candidate, *, split: SplitName = "test"):
        if (not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", dataset_id)
                or type(version) is not int or not 1 <= version <= 2**63 - 1
                or split not in {"train", "validation", "test", "calibration"}):
            raise IntegrationError("invalid_dataset_reference")
        dataset = self._request("GET", f"/datasets/{dataset_id}/versions/{version}", DatasetRecord)
        if ((dataset.dataset_id, dataset.version) != (dataset_id, version)
                or dataset.content_digest != compute_dataset_digest(dataset_id, version, dataset.items)):
            raise IntegrationError("dataset_version_mismatch")
        first, second = [self.model_version(item) for item in (reference, candidate)]
        if (first.tenant_id, first.project_id) != (second.tenant_id, second.project_id):
            raise IntegrationError("comparison_project_mismatch")
        items = [item for item in dataset.items if item.split == split]
        if not 1 <= len(items) <= 20:
            raise IntegrationError("dataset_split_must_have_one_to_twenty_examples")
        return ComparisonPreflightRequest(
            project_id=first.project_id, reference_version_id=first.id, candidate_version_id=second.id,
            examples=[{"id": item.item_id, "group_id": item.group_id or item.item_id,
                       "prompt": item.prompt, "expected_answer": item.expected_output} for item in items],
            metrics=[{"name": "decoded_text"}], seeds=[0],
        )

    def preflight(self, payload: ComparisonPreflightRequest) -> ComparisonPreflight:
        result = self._request("POST", "/v1/checkpoint-comparisons/preflight", ComparisonPreflight, payload=payload)
        if result.protocol_digest != compute_request_hash(payload.model_dump(mode="json")):
            raise IntegrationError("comparison_preflight_mismatch")
        return result

    def compare(self, payload: ComparisonPreflightRequest, *, key=None) -> ComparisonReceipt:
        receipt = self._submit("/v1/checkpoint-comparisons", payload, ComparisonReceipt, key)
        if receipt.status_url != f"/v1/checkpoint-comparisons/{receipt.run_id}":
            raise IntegrationError("comparison_receipt_mismatch")
        return receipt

    def verify(self, payload: SubmitVerification, *, key=None) -> VerificationSubmissionReceipt:
        receipt = self._submit("/v1/verifications", payload, VerificationSubmissionReceipt, key)
        if receipt.status_url != f"/v1/verifications/{receipt.run_id}":
            raise IntegrationError("verification_receipt_mismatch")
        return receipt

    def submit_ci(self, payload: CiTrigger, *, key=None) -> CiTriggerReceipt:
        receipt = self._submit("/v1/ci-verifications", payload, CiTriggerReceipt, key)
        if receipt.status_url != f"/v1/verification-trigger-events/{receipt.event_id}":
            raise IntegrationError("ci_receipt_mismatch")
        return receipt

    def _poll(self, check, receipt, timeout, interval):
        if not isfinite(timeout) or not isfinite(interval) or timeout <= 0 or interval <= 0:
            raise IntegrationError("invalid_polling_interval", receipt=receipt)
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                result = check(deadline)
                if result is not None:
                    return result
                time.sleep(min(interval, max(0, deadline - time.monotonic())))
        except httpx.TimeoutException as exc:
            raise WaitTimeout(receipt) from exc
        raise WaitTimeout(receipt)

    def wait(self, receipt, *, timeout=300, interval=2):
        if isinstance(receipt, ComparisonReceipt):
            identifier, schema, path = receipt.run_id, CheckpointComparisonRun, "/v1/checkpoint-comparisons"
        elif isinstance(receipt, VerificationSubmissionReceipt):
            identifier, schema, path = receipt.run_id, VerificationRun, "/v1/verifications"
        elif isinstance(receipt, ModelRegistrationReceipt):
            identifier, schema, path = receipt.event_id, RegistrationEvent, "/v1/registration-events"
        elif isinstance(receipt, CiTriggerReceipt):
            identifier, schema, path = receipt.event_id, VerificationTriggerEvent, "/v1/verification-trigger-events"
        else:
            raise IntegrationError("invalid_polling_receipt")

        def check(deadline):
            result = self._request("GET", f"{path}/{identifier}", schema, deadline=deadline)
            if (result.id != identifier
                    or isinstance(receipt, ComparisonReceipt) and result.preflight.preflight_digest != receipt.preflight_digest
                    or isinstance(receipt, VerificationSubmissionReceipt) and result.plan_digest != receipt.plan_digest
                    or isinstance(receipt, ModelRegistrationReceipt) and result.model_version_id != receipt.model_version.id):
                raise IntegrationError("poll_result_mismatch", receipt=receipt)
            return result if result.status in TERMINAL | {"completed"} else None

        return self._poll(check, receipt, timeout, interval)

    def wait_release(self, receipt, *, timeout=300, interval=2):
        if isinstance(receipt, VerificationSubmissionReceipt):
            path = f"/v1/verifications/{receipt.run_id}/release"
        elif isinstance(receipt, CiTriggerReceipt):
            path = f"/v1/verification-trigger-events/{receipt.event_id}/release"
        else:
            raise IntegrationError("invalid_release_receipt")
        return self._poll(lambda deadline: self._request("GET", path, MechanisticDecisionView, deadline=deadline,
                                                        missing_release=True), receipt, timeout, interval)

    @staticmethod
    def checked_verification(view, payload, candidate, receipt, trust):
        manifest = view.signed.report.manifest
        signed = checked_release(view, trust, tenant=candidate.tenant_id, project=candidate.project_id,
                                 candidate=payload.candidate_version_id, artifact=candidate.artifact_digest,
                                 required={(payload.contract_id, payload.contract_version, payload.contract_digest)})
        if (manifest.ci_trigger_id is not None or signed.report.ci is not None
                or (manifest.required[0].run_id, manifest.required[0].plan_digest) != (receipt.run_id, receipt.plan_digest)):
            raise IntegrationError("verification_publication_mismatch")
        return signed

    @staticmethod
    def checked_ci(view, payload, tenant, event, trust):
        signed = checked_release(view, trust, tenant=tenant, project=payload.project_id,
                                 candidate=payload.candidate_version_id, artifact=payload.candidate_artifact_digest,
                                 required={(row.contract_id, row.contract_version, row.contract_digest) for row in payload.required})
        manifest = signed.report.manifest
        selected = [row.run_id for row in manifest.required if row.run_id is not None]
        if (event.tenant_id != tenant or event.ci != payload or event.status != "completed"
                or signed.report.ci != payload or manifest.ci_trigger_id != event.id
                or len(set(selected)) != len(selected) or not set(selected) <= set(event.runs)
                or view.reliance_allowed and (set(selected) != set(event.runs) or len(selected) != len(payload.required)
                                              or any(row.plan_digest is None for row in manifest.required))):
            raise IntegrationError("ci_publication_scope_mismatch")
        return signed

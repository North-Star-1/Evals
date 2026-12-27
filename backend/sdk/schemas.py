"""Generate the checked-in v0.5 public OpenAPI and JSON Schema documents."""

import argparse
import json
from pathlib import Path
from uuid import uuid4

from pydantic.json_schema import models_json_schema

from backend.core.behavioral_comparison_models import CheckpointComparisonRun, ComparisonReceipt
from backend.core.checkpoint_compatibility import ComparisonPreflight, ComparisonPreflightRequest
from backend.core.mechanistic_bundle import BundleVerification, SignedBundle
from backend.core.mechanistic_decisions import MechanisticDecisionView
from backend.core.mechanistic_lifecycle import MechanisticVersion
from backend.core.paired_plan import SubmitVerification, VerificationSubmissionReceipt
from backend.core.registration_dispatch import CreateModelVersion, ModelRegistrationReceipt, ModelVersionLineage
from backend.core.verification_triggers import CiTrigger, CiTriggerReceipt, VerificationTriggerEvent
from backend.sdk.client import DatasetRecord
from backend.sdk.extensions import ExtensionDescription, ExtensionInput, ExtensionResult, ExtensionVerification, InstalledExtension, ObservationSet
from backend.sdk.github_check import ActionBinding


SDK_MODELS = (
    CreateModelVersion, ModelRegistrationReceipt, ModelVersionLineage, ComparisonPreflightRequest,
    ComparisonPreflight, ComparisonReceipt, CheckpointComparisonRun, SubmitVerification, VerificationSubmissionReceipt,
    MechanisticDecisionView, CiTrigger, CiTriggerReceipt, VerificationTriggerEvent, SignedBundle, BundleVerification,
    ActionBinding, DatasetRecord, MechanisticVersion, ExtensionDescription, InstalledExtension, ExtensionInput, ObservationSet,
    ExtensionResult, ExtensionVerification,
)


def openapi_v1():
    from fastapi.openapi.utils import get_openapi

    from backend.api.app import create_app
    from backend.core.auth import TokenService

    app = create_app(db_path=":memory:", token_service=TokenService(signing_secret=uuid4().hex),
                     inline_investigation_worker=False)
    result = get_openapi(title=app.title, version=app.version,
                         routes=[route for route in app.routes if getattr(route, "path", "").startswith("/v1/")])
    components = result["components"]
    components["securitySchemes"] = {"bearerAuth": {"type": "http", "scheme": "bearer"}}
    result["security"] = [{"bearerAuth": []}]
    headers = {"/v1/model-versions", "/v1/checkpoint-comparisons", "/v1/verifications", "/v1/ci-verifications",
               "/v1/release-decisions", "/v1/verifications/{run_id}/cancel", "/v1/verifications/{run_id}/rerun"}
    for path in headers:
        result["paths"][path]["post"].setdefault("parameters", []).append({
            "name": "Idempotency-Key", "in": "header", "required": True,
            "schema": {"type": "string", "minLength": 1, "maxLength": 128},
        })
    return result


def json_schema_v1():
    refs, schema = models_json_schema([(model, "validation") for model in SDK_MODELS],
                                      title="EVALS v0.5 public integration models")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "urn:evals:v0.5:integration",
            **schema, "x-evals-models": {cls.__name__: refs[(cls, "validation")] for cls in SDK_MODELS}}


def documents():
    return {"openapi.json": openapi_v1(), "integration.schema.json": json_schema_v1()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=Path("schemas/v0.5"))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    for name, document in documents().items():
        path = args.directory / name
        if args.check:
            if not path.is_file() or json.loads(path.read_text(encoding="utf-8")) != document:
                print(f"Schema drift: {path}")
                return 1
        else:
            args.directory.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(document, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

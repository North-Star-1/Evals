"""Seal and verify a local rehearsal NO-GO. This format grants no release authority."""

import argparse
from pathlib import Path
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import AwareDatetime, Field, model_validator

from backend.core.idempotency import compute_request_hash
from backend.core.model_registry import file_digest
from backend.schemas.entities import CommitSha, Sha256Digest, StrictModel


ArtifactName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][.a-zA-Z0-9_-]{0,127}$")]


class Check(StrictModel):
    id: ArtifactName
    status: Literal["passed", "blocked"]
    result: Annotated[str, Field(min_length=1, max_length=2000)]


class RehearsalRecord(StrictModel):
    schema_version: Literal["evals-release-rehearsal.v1"] = "evals-release-rehearsal.v1"
    scope: Literal["local_rehearsal"] = "local_rehearsal"
    gate: Literal[4] = 4
    decision: Literal["NO-GO"] = "NO-GO"
    candidate_head: CommitSha
    candidate_inventory_digest: Sha256Digest
    recorded_at: AwareDatetime
    checks: list[Check] = Field(min_length=1, max_length=50)
    artifacts: dict[ArtifactName, Sha256Digest] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def validate_checks(self):
        if not any(check.status == "blocked" for check in self.checks):
            raise ValueError("A rehearsal NO-GO requires a recorded blocker")
        if len({check.id for check in self.checks}) != len(self.checks):
            raise ValueError("Rehearsal checks must have distinct IDs")
        return self


class SignedNoGo(StrictModel):
    record: RehearsalRecord
    digest: Sha256Digest
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]


def _message(digest):
    return b"evals-release-rehearsal.v1\n" + digest.encode("ascii")


def seal_no_go(record, key):
    digest = compute_request_hash(record.model_dump(mode="json"))
    return SignedNoGo(record=record, digest=digest, signature=key.sign(_message(digest)).hex())


def verify_no_go(signed, public_key, *, directory=None):
    if signed.digest != compute_request_hash(signed.record.model_dump(mode="json")):
        raise ValueError("Rehearsal record digest mismatch")
    try:
        public_key.verify(bytes.fromhex(signed.signature), _message(signed.digest))
    except InvalidSignature as exc:
        raise ValueError("Rehearsal signature is invalid") from exc
    if directory is not None:
        root = directory.resolve()
        for filename, digest in signed.record.artifacts.items():
            path = (root / filename).resolve()
            if not path.is_relative_to(root) or file_digest(path) != digest:
                raise ValueError(f"Rehearsal artifact digest mismatch for {filename}")
    return signed.record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    seal = modes.add_parser("seal-no-go", help="Sign with a new ephemeral local rehearsal key")
    seal.add_argument("record", type=Path)
    seal.add_argument("--public-key-out", type=Path, required=True)
    verify = modes.add_parser("verify")
    verify.add_argument("record", type=Path)
    verify.add_argument("--public-key", type=Path, required=True)
    verify.add_argument("--evidence-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        raw = args.record.read_bytes()
        if args.mode == "seal-no-go":
            key = Ed25519PrivateKey.generate()
            signed = seal_no_go(RehearsalRecord.model_validate_json(raw), key)
            verify_no_go(signed, key.public_key(), directory=args.record.parent)
            with args.public_key_out.open("x", encoding="ascii") as stream:
                stream.write(key.public_key().public_bytes_raw().hex() + "\n")
            print(signed.model_dump_json(indent=2))
        else:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(args.public_key.read_text(encoding="ascii").strip()))
            record = verify_no_go(SignedNoGo.model_validate_json(raw), key, directory=args.evidence_dir)
            print(record.model_dump_json(indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

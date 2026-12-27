"""DX2 bundles and comparisons for one pinned, local checkpoint runtime."""

from importlib.metadata import PackageNotFoundError, distribution
from math import isfinite
import os
from pathlib import Path
import platform
import sys
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, model_validator

from backend.core.fresh_inference import observe_fresh_forwards
from backend.core.idempotency import compute_request_hash
from backend.core.investigation_redaction import redact_investigation
from backend.core.investigations import Label, Prompt
from backend.core.model_registry import file_digest
from backend.schemas.entities import Sha256Digest, StrictModel


REPLAY_DEPENDENCIES = ("safetensors", "huggingface-hub", "numpy", "tokenizers", "torch", "transformers")
EXECUTION_EVENTS = {"subprocess.Popen", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile"}


class ReferenceError(ValueError):
    def __init__(self, reason, locator):
        super().__init__(reason)
        self.reason = reason
        self.locator = locator


class OfflineBoundary:
    """Install a process-lifetime network denial for the trusted local Python lane."""

    def __init__(self):
        self.attempts = []
        self.deny_children = False
        self.armed = False
        os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        sys.addaudithook(self.deny)
        sys.audit("evals.offline.probe", self)
        if not self.armed:
            raise ReferenceError("offline_guard_unavailable", "python_audit")
        try:
            # Some Windows Python versions use the local `ver` command once to cache uname.
            platform.uname()
        finally:
            self.deny_children = True

    def deny(self, event, args):
        if event == "evals.offline.probe" and args == (self,):
            self.armed = True
        if ((event.startswith("socket.") and event != "socket.gethostname")
                or (self.deny_children and event in EXECUTION_EVENTS)):
            self.attempts.append(event)
            raise self.refusal(event)

    @staticmethod
    def refusal(event):
        return ReferenceError("offline_network_attempt" if event.startswith("socket.") else "offline_process_attempt", event)

    def check(self):
        if self.attempts:
            raise self.refusal(self.attempts[0])


class ReferencePrompt(StrictModel):
    id: Label
    prompt: Prompt

    @model_validator(mode="after")
    def check_retention(self):
        if redact_investigation(self.prompt) != self.prompt:
            raise ValueError("This local reference lane requires retainable prompts")
        return self


class LocalPlan(StrictModel):
    target_id: Label
    cases: list[ReferencePrompt] = Field(min_length=1, max_length=20)
    max_new_tokens: Annotated[int, Field(strict=True, ge=1, le=32)]
    threads: Annotated[int, Field(strict=True, ge=1, le=16)] = 2

    @model_validator(mode="after")
    def check_cases(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Reference case IDs must be distinct")
        return self


class TimingPlan(LocalPlan):
    repetitions: Annotated[int, Field(strict=True, ge=1, le=8)] = 2
    warmup_repetitions: Annotated[int, Field(strict=True, ge=0, le=2)] = 1


class ReplayPrompt(ReferencePrompt):
    expected_answer: Prompt


class CaptureSite(StrictModel):
    layer: Annotated[int, Field(strict=True, ge=0, le=255)]
    token_index: Annotated[int, Field(strict=True, ge=-1, lt=512)] = -1
    component: Literal["residual", "attn", "mlp"] = "residual"


class ReplayPlan(LocalPlan):
    cases: list[ReplayPrompt] = Field(min_length=1, max_length=20)
    site: CaptureSite
    minimum_correct: Annotated[int, Field(strict=True, ge=1, le=20)]
    activation_atol: FiniteFloat = Field(ge=0, le=1e-3)

    @model_validator(mode="after")
    def check_decision_rule(self):
        if self.minimum_correct > len(self.cases):
            raise ValueError("The minimum correct count exceeds the frozen case count")
        return self


class Activation(StrictModel):
    layer: int
    token_index: int
    component: Literal["residual", "attn", "mlp"]
    values: list[FiniteFloat] = Field(min_length=1, max_length=65536)
    digest: Sha256Digest

    @model_validator(mode="after")
    def check_vector(self):
        if compute_request_hash(self.values) != self.digest:
            raise ValueError("The retained activation digest does not match")
        return self


class ReplayObservation(StrictModel):
    id: Label
    input_digest: Sha256Digest
    input_token_ids: list[int] = Field(min_length=1, max_length=512)
    output_token_ids: list[int] = Field(min_length=1, max_length=32)
    text: str
    output_digest: Sha256Digest
    activation: Activation

    @model_validator(mode="after")
    def check_output(self):
        if self.output_digest != compute_request_hash([self.output_token_ids, self.text]):
            raise ValueError("The retained output digest does not match")
        return self


class ReplayBundle(StrictModel):
    schema_version: Literal["dx2-local-replay.v1"] = "dx2-local-replay.v1"
    model_id: str
    revision: str
    checkpoint_digest: Sha256Digest
    runtime_fingerprint: Sha256Digest
    plan: ReplayPlan
    environment: dict
    observations: list[ReplayObservation]
    decision: Literal["PASS", "FAIL"]
    bundle_digest: Sha256Digest

    @model_validator(mode="after")
    def check_scope(self):
        if [case.id for case in self.plan.cases] != [row.id for row in self.observations]:
            raise ValueError("The reference must retain each frozen case in order")
        for case, row in zip(self.plan.cases, self.observations, strict=True):
            site = self.plan.site
            token_index = len(row.input_token_ids) - 1 if site.token_index == -1 else site.token_index
            if (row.input_digest != compute_request_hash(case.model_dump(mode="json"))
                    or (site.layer, token_index, site.component) != (row.activation.layer, row.activation.token_index, row.activation.component)
                    or token_index >= len(row.input_token_ids) or len(row.output_token_ids) > self.plan.max_new_tokens):
                raise ValueError("The retained input, generation bound or activation locator differs from the frozen plan")
        if self.decision != decide(self.plan, self.observations):
            raise ValueError("The retained decision differs from the frozen rule")
        if self.bundle_digest != compute_request_hash(self.model_dump(mode="json", exclude={"bundle_digest"})):
            raise ValueError("The replay bundle digest does not match")
        return self


def installed_dependency(name):
    try:
        package = distribution(name)
    except PackageNotFoundError as exc:
        raise ReferenceError("prerequisite_missing", f"dependency:{name}") from exc
    if not package.files:
        raise ReferenceError("prerequisite_missing", f"dependency_inventory:{name}")
    files = {}
    for record in package.files:
        if record.hash is None or record.name in {"direct_url.json", "INSTALLER", "REQUESTED"}:
            continue
        # Eager inference uses the installed Python and native runtime. The Torch wheel
        # also ships a development SDK for building extensions and compiling C++.
        if record.parts[:2] in {("torch", "include"), ("torch", "share")}:
            continue
        path = package.locate_file(record)
        if not path.is_file():
            raise ReferenceError("prerequisite_missing", f"dependency:{name}/{record}")
        files[str(record)] = file_digest(path)
    if not files:
        raise ReferenceError("prerequisite_missing", f"dependency_inventory:{name}")
    return {"version": package.version, "file_count": len(files), "digest": compute_request_hash(files)}


def replay_environment():
    root = Path(__file__).resolve().parent
    code = ["checkpoint_replay.py", "local_reference.py", "forensics_adapter.py", "fresh_inference.py", "model_registry.py"]
    host = platform.uname()
    return {"python": sys.version, "platform": sys.platform, "architecture": host.machine,
            "os_release": host.release, "os_version": host.version,
            "dependency_scope": "eager_runtime_without_torch_development_sdk.v1",
            "dependencies": {name: installed_dependency(name) for name in REPLAY_DEPENDENCIES},
            "code": {name: file_digest(root / name) for name in code}}


def verify_environment(expected, actual):
    for section in ("dependencies", "code"):
        if expected.get(section, {}).keys() != actual[section].keys():
            raise ReferenceError("prerequisite_changed", f"environment:{section}")
        for name, identity in actual[section].items():
            if expected[section][name] != identity:
                raise ReferenceError("prerequisite_changed", f"environment:{section}/{name}")
    if expected != actual:
        raise ReferenceError("prerequisite_changed", "environment:python_or_platform")


def decide(plan, rows):
    correct = sum(case.expected_answer == row.text for case, row in zip(plan.cases, rows, strict=True))
    return "PASS" if correct >= plan.minimum_correct else "FAIL"


def observe_reference(adapter, plan, generate):
    rows = []
    for case in plan.cases:
        adapter.set_inputs(prompt=case.prompt)
        input_ids = adapter.tokens[0].tolist()
        site = plan.site
        index = len(input_ids) - 1 if site.token_index == -1 else site.token_index
        with observe_fresh_forwards(adapter.model) as forwards:
            activation, = adapter.capture(layers=[site.layer], token_indices=[index], component=site.component).values()
        if forwards.count != 1:
            raise ReferenceError("fresh_forward_count_mismatch", "capture")
        values, = activation
        output_ids = list(generate(adapter, plan.max_new_tokens))
        text = adapter.tokenizer.decode(output_ids, skip_special_tokens=True, clean_up_tokenization_spaces=False)
        rows.append(ReplayObservation(
            id=case.id, input_digest=compute_request_hash(case.model_dump(mode="json")), input_token_ids=input_ids,
            output_token_ids=output_ids, text=text, output_digest=compute_request_hash([output_ids, text]),
            activation=Activation(layer=site.layer, token_index=index, component=site.component, values=values,
                                  digest=compute_request_hash(values)),
        ))
    return rows


def build_bundle(entry, adapter, plan, environment, rows):
    raw = {"schema_version": "dx2-local-replay.v1", "model_id": entry.model_id, "revision": entry.revision,
           "checkpoint_digest": entry.artifact_digest, "runtime_fingerprint": adapter.runtime_fingerprint,
           "plan": plan.model_dump(mode="json"), "environment": environment, "decision": decide(plan, rows),
           "observations": [row.model_dump(mode="json") for row in rows]}
    return ReplayBundle.model_validate({**raw, "bundle_digest": compute_request_hash(raw)})


def compare_replay(bundle, rows):
    if [row.id for row in rows] != [row.id for row in bundle.observations]:
        raise ValueError("Replay observations must cover the frozen reference cases in order")
    first = None
    comparisons = []
    for want, got in zip(bundle.observations, rows, strict=True):
        left, right = want.activation, got.activation
        site_equal = (left.layer, left.token_index, left.component, len(left.values)) == (
            right.layer, right.token_index, right.component, len(right.values))
        differences = [abs(a - b) for a, b in zip(left.values, right.values, strict=True)] if site_equal else []
        error = max(differences, default=None)
        activation_ok = error is not None and isfinite(error) and error <= bundle.plan.activation_atol
        input_equal = (want.input_digest, want.input_token_ids) == (got.input_digest, got.input_token_ids)
        output_equal = want.output_digest == got.output_digest
        if first is None:
            if not input_equal:
                first = f"{want.id}/input"
            elif not output_equal:
                first = f"{want.id}/output"
            elif not activation_ok:
                index = next((i for i, delta in enumerate(differences) if delta > bundle.plan.activation_atol), None)
                first = f"{want.id}/activation" if index is None else f"{want.id}/activation/{index}"
        comparisons.append({"id": want.id, "input_exact": input_equal, "output_exact": output_equal,
                            "activation_exact_digest": left.digest == right.digest,
                            "activation_max_absolute_error": error if error is not None and isfinite(error) else None,
                            "activation_within_tolerance": activation_ok})
    decision = decide(bundle.plan, rows)
    if first is None and decision != bundle.decision:
        first = "decision"
    return {"schema_version": "dx2-local-result.v1", "bundle_digest": bundle.bundle_digest,
            "status": "matched" if first is None else "diverged", "first_mismatch": first,
            "activation_atol": bundle.plan.activation_atol, "reference_decision": bundle.decision,
            "replayed_decision": decision, "observations": comparisons,
            "maximum_activation_absolute_error": max((row["activation_max_absolute_error"] for row in comparisons
                                                    if row["activation_max_absolute_error"] is not None), default=None)}

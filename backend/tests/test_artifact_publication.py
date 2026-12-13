"""Part 12. Real worker and control transactions with fault injection at the S3 boundary."""

from contextlib import closing
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from uuid import UUID

import pytest

from backend.core.auth import Role
from backend.core.evidence import S3ArtifactStore
from backend.core.investigation_worker import InvestigationWorker
from backend.core.storage import ControlPlaneStore
from backend.tests.test_investigation_interventions import (
    RIGHTS, ControlledAdapter, execute, internal_plan, new_investigation, open_workspace, save_plan,
)
from backend.tests.test_investigation_observability import (
    SYNTHETIC_SECRET, completed_run, deployment, registered_target,
)
from backend.tests.test_investigation_queue_recovery import queued
from backend.tests.test_investigations_api import comparison


class MissingKey(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class Bucket:
    def __init__(self):
        self.objects = {}
        self.reads = []

    def store(self):
        return S3ArtifactStore(self, bucket="part12")

    def put_object(self, *, Bucket, Key, Body, ContentType, Metadata):
        assert Bucket == "part12" and ContentType == "application/json"
        self.objects[Key] = Body, Metadata

    def get_object(self, *, Bucket, Key):
        self.reads.append(Key)
        if Key not in self.objects:
            raise MissingKey
        body, metadata = self.objects[Key]
        return {"Body": BytesIO(body), "Metadata": metadata}

    def delete_object(self, *, Bucket, Key):
        self.objects.pop(Key, None)

    def key(self, manifest):
        key, = [k for k in self.objects if k.endswith("/" + manifest["id"] + ".json")]
        return key


def verify_bytes(client, bucket, manifest):
    body, _ = bucket.objects[bucket.key(manifest)]
    assert manifest["digest"] == "sha256:" + sha256(body).hexdigest()
    for url in (manifest["url"], manifest["export_url"]):
        response = client.get(url)
        assert response.status_code == 200
        assert response.content == body
    return response.json()


@pytest.mark.parametrize("fault,status,error", [
    ("deleted", 404, "missing"),
    ("whitespace", 422, "digest_mismatch"),
    ("swapped_metadata", 422, "digest_mismatch"),
    ("offline", 503, "unavailable"),
])
def test_one_damaged_arm_after_restart(deployment, comparison, monkeypatch, fault, status, error):
    bucket = Bucket()
    with deployment(artifacts=bucket.store()) as (client, _):
        run = completed_run(client, comparison, sensitive=True)
        tenant = client.get("/session").json()["tenant_id"]
    damaged, intact = run["artifacts"]
    for key, (body, _) in bucket.objects.items():
        assert key.startswith(tenant + "/investigations/")
        assert SYNTHETIC_SECRET.encode() not in body
    key = bucket.key(damaged)
    body, metadata = bucket.objects[key]
    if fault == "deleted":
        del bucket.objects[key]
    elif fault == "whitespace":
        bucket.objects[key] = body + b" ", metadata
    elif fault == "swapped_metadata":
        bucket.objects[key] = body, bucket.objects[bucket.key(intact)][1]
    else:
        get = bucket.get_object

        def offline(**kwargs):
            if kwargs["Key"] == key:
                raise TimeoutError
            return get(**kwargs)

        monkeypatch.setattr(bucket, "get_object", offline)

    with deployment(artifacts=bucket.store(), role=Role.REVIEWER, inline=False) as (client, foreign):
        for url in (damaged["url"], damaged["export_url"]):
            before = len(bucket.reads)
            assert client.get(url, headers=foreign).status_code in (403, 404)
            assert len(bucket.reads) == before
            response = client.get(url)
            assert response.status_code == status
            assert response.json()["error"] == error
        saved = client.get(run["status_url"]).json()
        manifests = {item["id"]: item for item in saved["artifacts"]}
        assert manifests[damaged["id"]]["availability"] == error
        assert manifests[damaged["id"]]["digest"] == damaged["digest"]
        assert manifests[intact["id"]]["availability"] == "available"
        verify_bytes(client, bucket, intact)


def run_worker(queued, bucket):
    with closing(ControlPlaneStore(queued.path)) as store, closing(registered_target(UUID(queued.tenant))) as service:
        worker = InvestigationWorker(store, bucket.store(), service, expires_in_days=30)
        worker.run_once()
        return store.get_investigation_run(*queued.scope)


@pytest.mark.parametrize("fault", ["rejected", "lost", "corrupt"])
def test_unverified_second_upload_cannot_publish_success(queued, monkeypatch, fault):
    bucket = Bucket()
    put = bucket.put_object

    def upload(**kwargs):
        if bucket.objects:
            if fault == "rejected":
                raise OSError("upload rejected")
            if fault == "lost":
                return
            kwargs["Body"] += b" "
        put(**kwargs)

    monkeypatch.setattr(bucket, "put_object", upload)
    run = run_worker(queued, bucket)
    assert run["status"] == run["attempts"][0]["status"] == "failed"
    assert run["outcome"] == "inconclusive"
    retained, = run["artifacts"]
    observation, = run["observations"]
    publication, = [s for s in run["_trace"]["spans"] if s["operation"] == "artifact_publication"]
    assert publication["artifact_id"] == observation["artifact_id"] == retained["id"]
    assert publication["digest"] == retained["digest"]


@pytest.mark.parametrize("arm", [1, 2])
def test_database_failure_rolls_back_manifest_observation_and_publication(queued, monkeypatch, arm):
    bucket = Bucket()
    save = ControlPlaneStore._save_run

    def fail_after_write(store, scope, status, data):
        save(store, scope, status, data)
        if len(data.get("artifacts", [])) == arm:
            assert status == ("succeeded" if arm == 2 else "running")
            raise SystemExit("crash before commit")

    monkeypatch.setattr(ControlPlaneStore, "_save_run", fail_after_write)
    with pytest.raises(SystemExit, match="before commit"):
        run_worker(queued, bucket)
    assert len(bucket.objects) == arm
    with closing(ControlPlaneStore(queued.path)) as store:
        run = store.get_investigation_run(*queued.scope)
        assert run["status"] == run["attempts"][0]["status"] == "running"
        assert len(run.get("artifacts", [])) == len(run["observations"]) == arm - 1
        assert sum(s["operation"] == "artifact_publication" for s in run["_trace"]["spans"]) == arm - 1
        assert not store.abandoned_uploads(bucket.store().namespace)


def test_crash_after_second_put_reconciles_only_abandoned_upload(queued, monkeypatch):
    bucket = Bucket()
    put = bucket.put_object

    def crash(**kwargs):
        put(**kwargs)
        if len(bucket.objects) == 2:
            raise SystemExit("worker died after upload")

    with monkeypatch.context() as patch:
        patch.setattr(bucket, "put_object", crash)
        with pytest.raises(SystemExit, match="worker died"):
            run_worker(queued, bucket)
    with closing(ControlPlaneStore(queued.path)) as store:
        partial = store.get_investigation_run(*queued.scope)
        assert partial["status"] == "running"
        manifest, = partial["artifacts"]
        key = bucket.key(manifest)
        original = bucket.objects[key]
        deadline = datetime.fromisoformat(partial["attempts"][0]["lease_expires_at"])
        store.reconcile_expired_investigation_leases(now=deadline)
    with monkeypatch.context() as patch:
        def offline(**kwargs):
            raise TimeoutError

        patch.setattr(bucket, "delete_object", offline)
        assert run_worker(queued, bucket)["status"] == "interrupted"
        assert len(bucket.objects) == 2
    for _ in range(2):
        saved = run_worker(queued, bucket)
        assert saved["status"] == "interrupted"
        assert saved["artifacts"] == [manifest]
        assert bucket.objects == {key: original}


@pytest.mark.parametrize("retain", [False, True])
def test_selected_capture_bytes_and_tensor_permissions(open_workspace, internal_plan, retain):
    class Capture(ControlledAdapter):
        def capture(self, *, layers, token_indices):
            return {"layer.3": [[1.0, 2.0, 3.0, 4.0]]}

    bucket = Bucket()
    rights = (*RIGHTS, "export_tensors")
    internal_plan.update(inputs=internal_plan["inputs"][:1], repetitions=1, seeds=[7], retain_raw_tensors=retain)
    with open_workspace(Capture, rights=rights, artifacts=bucket.store()) as (client, _):
        investigation = new_investigation(client)
        plan = save_plan(client, investigation, internal_plan)
        run = execute(client, investigation, plan["version"])
        assert run["status"] == "succeeded"
    with open_workspace(Capture, rights=rights, artifacts=bucket.store()) as (client, _):
        artifacts = client.get(run["status_url"]).json()["artifacts"]
        assert {bucket.key(item) for item in artifacts} == set(bucket.objects)
        payloads = [verify_bytes(client, bucket, item) for item in artifacts]
        summaries = [p["activation_summaries"] for p in payloads if "activation_summaries" in p]
        assert summaries == [{"layer.3": {"element_count": 4, "mean": 2.5, "min": 1, "max": 4}}]
        tensors = [p["tensors"] for p in payloads if "tensors" in p]
        assert tensors == ([{"layer.3": [[1, 2, 3, 4]]}] if retain else [])
    if retain:
        raw, = [item for item in artifacts if item["redaction_class"] == "raw_tensors"]
        with open_workspace(Capture, rights=RIGHTS, artifacts=bucket.store()) as (client, _):
            before = len(bucket.reads)
            for url in (raw["url"], raw["export_url"]):
                assert client.get(url).status_code == 403
            assert len(bucket.reads) == before

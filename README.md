# EVALS

Evidence-based release assurance for tool-using agents.

## v0.4.1 scientific credibility & persistent review

See the [v0.4.1 PRD](EVALS_PRD_v0.4.1.md), [execution plan](context.md#11-session-handoff--resume-state-2026-12-16),
[scientific validation](docs/v0.4.1/scientific-validation.md), and
[v0.4.1 release evidence](docs/v0.4.1/release-evidence.md). To initialize the
persistent review environment (`data/review-env/evals_review.db`) with separate
author/reviewer identities and pinned checkpoints, run:

```powershell
python scripts/setup_review_env.py
```

## v0.4 model forensics roadmap

Start with the [approved product requirements](EVALS_PRD_v0.4.md) and the
[20-part execution guide](docs/v0.4/context.md). The [implementation audit](docs/v0.4/implementation-audit.md)
records the tested baseline. Track future work in the [delivery checklist](tasks/todo.md)
and record independent v0.3 validation using the [pilot kit](docs/v0.3/pilot-kit.md).

## Install the CLI and simulator

Requires Python 3.10 or later. From this checkout:

```powershell
python -m pip install .
evals --help
evals init
```

The distribution is named `evals-assurance`; the command is `evals`.
The wheel includes the CLI, schemas, simulator, and core assurance components.

Optional dependencies:

```powershell
python -m pip install ".[server,test]"
# Install separately when provisioning a model worker:
python -m pip install ".[forensics]"
```

## Local simulator

```python
from uuid import uuid4
from backend.core.simulator import RefundCrmSimulator, SimulatorFixture

simulator = RefundCrmSimulator(
    tenant_id=uuid4(),
    trial_id=uuid4(),
    fixture=SimulatorFixture(fixture_id="synthetic@1", customers=[], orders=[]),
)
print(simulator.snapshot().state_hash)
```

## Run the control plane and frontend

For a seeded local walkthrough with release decisions, replay, and GPT-2
forensics, see [Run the EVALS demo](DEMO.md).

In the source checkout, configure `EVALS_TOKEN_SIGNING_SECRET` with at least
16 characters, then start the API:

```powershell
python -m uvicorn backend.api.app:get_app --factory --host 127.0.0.1 --port 8000
```

For the frontend, run `bun install` at the repository root and open
`http://127.0.0.1:8000/app/`. Connect using an authorized control-plane token.
Frontend assets are served from the checkout.

Investigations is the landing view. Connect as a developer or admin and select
an approved model to run a baseline and changed prompt against an expected
output. The workspace stores each plan, run, and paired text result in SQLite
at `EVALS_DB_PATH` (default `data/evals.db`). Open a saved investigation to
inspect the result or rerun its frozen plan.

To enable the bundled GPT-2 comparison target, install the `forensics` extra,
cache the pinned checkpoint and tokenizer locally, and set
`EVALS_FORENSICS_MODEL_REVISION` and `EVALS_FORENSICS_TENANT_ID` to the
checkpoint commit and authorized tenant UUID. Open **Deployment assurance**
and choose **Load refund assurance sample** to use the refund fixture.

See the [v0.3 implementation log](context.md#9-v03-investigation-architecture--pilot-log-merged-from-docsv03contextmd)
for separate worker, retained evidence, and collector setup.

## Separate investigation workers

For PostgreSQL control storage, install `.[server,postgres,artifact-s3]`. Set
`EVALS_DB_PATH` to a `postgresql://` connection URL, set
`EVALS_INVESTIGATION_WORKER=external`, and configure
`EVALS_INVESTIGATION_ARTIFACT_STORE=s3` with the bucket and credentials in
`.env.example`. Give the API and worker the same settings and approved targets.
The application account needs permission to create tables, indexes and functions
in its selected schema. Start the API normally and run a separate supervisor:

```powershell
python -m backend.core.investigation_worker
```

The run row is also its queue entry. Submission commits that row, its initial
trace and its idempotency receipt in one transaction. PostgreSQL serializes the
short claim/publication transactions with a transaction-scoped advisory lock;
inference runs without a database lock. SQLite remains supported for local use.
Existing SQLite files are not automatically copied into PostgreSQL.

The supervisor spawns an inference process, kills it at its frozen runtime
deadline, and leaves partial evidence attached to an interrupted run. An unknown
provider completion is never retried automatically; submit a new linked rerun.
Plans may also declare `resource_limit.max_cpu_seconds` and
`resource_limit.max_memory_mb` (MiB). These limits require external workers.
The parent samples process-tree CPU time and RSS every 100 ms and terminates the
process when a limit is reached. RSS is a sampled process limit, not an
instantaneous allocation cap or a GPU VRAM limit. Provision GPU/container limits
separately. Attempts retain their budget, elapsed runtime, sampled usage and stop
reason. Very short processes may finish before a sample and report unavailable
usage. See the [psutil process API](https://psutil.io/).

To verify PostgreSQL transactions against a disposable database, set
`EVALS_TEST_POSTGRES_DSN` to its connection URL and run
`python -m pytest backend/tests/test_postgres_queue.py -q`. Each test creates and
removes its own schema. Those tests use an artifact double; live S3 and collector
deployment verification are separate checks. PostgreSQL transaction behavior
follows [Psycopg transaction contexts](https://www.psycopg.org/psycopg3/docs/basic/transactions.html).

## Investigation traces and a local collector

Each run retains its submission root and worker/inference context across process
boundaries. Open **Trace and retained artifacts** to inspect availability,
capture/intervention spans, missing operations and integrity diagnostics. Checks
match the frozen input/arm/repetition and accepted attempt, then verify parent
chains and artifact digests against retained manifests. A missing root, duplicate
identity, parent cycle, mismatched revision or wrong publication reference is
reported as incomplete evidence. Failed capture attempts retain their own timing
and failure reason. Reruns and finding revisions link to their original traces.

Set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` to the full receiver URL to enable the
API's retained-trace exporter. Retryable HTTP responses (including 408) and
transport failures leave traces pending across restart. Partial success and
permanent rejection are recorded without resending the batch. Structurally
invalid traces remain inspectable with an `invalid_trace` export outcome and are
not sent to a collector. Export validates the graph and redacts allowed fields
again before encoding OTLP JSON. These response rules follow the
[OTLP specification](https://opentelemetry.io/docs/specs/otlp/#otlphttp-response).

For a local pilot archive, install the official OpenTelemetry Collector Contrib
**v0.166.0** executable and run the bundled configuration:

```powershell
$env:EVALS_COLLECTOR_LISTEN = "127.0.0.1:4318"
$env:EVALS_COLLECTOR_ARCHIVE = "$PWD/data/collector/traces.json"
otelcol-contrib --config deploy/otel-collector.yaml
```

In the API's shell set
`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://127.0.0.1:4318/v1/traces` before starting
the API. The archive appends across collector restarts. Its
[file exporter](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/v0.166.0/exporter/fileexporter/README.md)
is an alpha component, buffers writes and does not fsync. This local setup verifies
process restart, not host-crash durability. Configure archive access and retention
independently; the API's 30-day retention does not delete collector files. Use an
operator-provided durable telemetry backend for a production deployment.

Set `EVALS_TEST_OTELCOL` to the installed executable's absolute path to enable
`python -m pytest backend/tests/test_live_trace_collector.py -q`. It starts two
collector instances in sequence, verifies both original and rerun trace IDs in
the retained archive and checks redaction. Temporary listeners and processes are
closed after the test. Model-only targets still report tool activity unavailable;
this change does not invent tool spans for adapters that do not collect them.

## Retention

Raw artifacts default to 30 days. Reads reject artifacts exactly at expiry.
`ArtifactStore.purge_expired()` removes expired payloads and metadata; the
running API invokes it at startup and every 60 seconds. Local standalone callers
can invoke the same operation for maintenance. The current artifact store is
in memory, and restarting the process discards its contents.

## Forensics, datasets & mechanistic interpretability

Beyond deployment assurance campaigns, the control plane exposes:
- **Multi-model forensics & diagnostics:** `POST /forensics/causal-sweep`, `POST /forensics/drift` (output flip rate, probability drift, linear CKA), `POST /forensics/logit-lens`, and `GET /investigations/{id}/bundle` (`json`/`zip`).
- **Versioned datasets & reusable templates:** `POST /datasets`, `GET /datasets`, `GET /datasets/{id}/versions/{v}`, `POST /datasets/{id}/versions/{v}/sample`, and `/forensics/templates` (`POST`, `GET`, `instantiate`).
- **SAE feature explorer (`MI2`):** `POST /forensics/sae/analyze` (`L0` sparsity, reconstruction error, co-activation), `POST /forensics/sae/steer`, and `POST /forensics/sae/features/search`.

See [context.md](context.md) for the full roadmap and [EVALS_PRD_v0.3.md](EVALS_PRD_v0.3.md) for product requirements.

## Full test suite

From the repository root, install dependencies with Bun and Python (`uv` / `.venv311`), then run all suites:

```powershell
bun install
.venv311\Scripts\python.exe -m pytest -q backend/tests/
bun test frontend/tests/ shared/tests/
```
Synthetic JSON fixtures under `data/tests/` belong in Git; local databases and
other data remain ignored. Parts 1–8 fixtures were reconstructed from the existing
test contracts because their original files were absent from the checkout and
Git history. Parts 9–13 retain the existing local vectors.

The UI can create and monitor campaigns, but starting the API does not launch
a candidate worker. A complete live run still needs a worker that leases trials,
executes the pinned candidate in an isolated runtime, and submits independent
evidence. The pilot tests exercise the local components with synthetic inputs.

## Pilot acceptance

Install the distribution before running packaging acceptance:

```powershell
.venv311\Scripts\python.exe -m pytest -q backend/tests/test_pilot_acceptance.py backend/tests/test_retention_and_packaging.py
bun test frontend/tests/
```

The pilot suite exercises simulator, faults, evidence, policy, CI, replay,
finding-to-contract, and sandbox-policy boundaries using synthetic fixtures.
OS/container containment and real-model/GPU validation still require the
corresponding deployment integrations.

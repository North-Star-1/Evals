# EVALS

Evidence-based release assurance for tool-using agents.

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

In the source checkout, configure `EVALS_TOKEN_SIGNING_SECRET` with at least
16 characters, then start the API:

```powershell
python -m uvicorn backend.api.app:get_app --factory --host 127.0.0.1 --port 8000
```

For the frontend, run `npm install` at the repository root and open
`http://127.0.0.1:8000/app/`. Connect using an authorized control-plane token.
Frontend assets are served from the checkout.

## Retention

Raw artifacts default to 30 days. Reads reject artifacts exactly at expiry.
`ArtifactStore.purge_expired()` removes expired payloads and metadata; the
running API invokes it at startup and every 60 seconds. Local standalone callers
can invoke the same operation for maintenance. The current artifact store is
in memory, and restarting the process discards its contents.

## Full test suite

From the repository root, install the package and workspace dependencies, then
run all three suites:

```powershell
python -m pip install ".[server,test]"
npm.cmd ci
python -m pytest backend/tests -q
npm.cmd test --workspace frontend
npx.cmd --yes bun test shared/tests
```

The last command uses Bun through npm when Bun is not installed globally.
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
python -m pytest -q backend/tests/test_pilot_acceptance.py backend/tests/test_retention_and_packaging.py
npm test --workspace frontend
```

The pilot suite exercises simulator, faults, evidence, policy, CI, replay,
finding-to-contract, and sandbox-policy boundaries using synthetic fixtures.
OS/container containment and real-model/GPU validation still require the
corresponding deployment integrations.

# EVALS

EVALS helps developers investigate model behavior and verify checkpoint changes. Run controlled experiments, compare a candidate against a pinned reference, and inspect the evidence behind a release decision.

## Local workspace

Double-click **Start EVALS.cmd** for local access without pasting a workspace token. Choose **Models** to import a checkpoint from Hugging Face or GitHub Releases. This mode trusts users on this computer. Keep the loopback port private. Follow [the Windows setup and model import guide](docs/v0.5/local-workspace.md) for the Graphite Lab website, workspace, API, external worker and private model setup. For the current scope and qualification limits see [the v0.5 capability review](docs/v0.5/capability-review.md).

## Quick start

Use Python 3.10 or later. From the repository root, create an environment and install the CLI, API, and test dependencies. These commands use PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install ".[server,test]"
evals --help
```

For a guided local run with seeded data, follow the [Windows demo](DEMO.md). To run model interventions, install the `forensics` extra and configure an approved checkpoint using the [model registration guide](docs/v0.5/model-versioning.md).

## Run the web app

Install Bun and run `bun install` from the repository root. Set `EVALS_TOKEN_SIGNING_SECRET` to a private random value of at least 16 characters in the API environment. See [.env.example](.env.example) for storage and worker settings.

```powershell
python -m uvicorn backend.api.app:get_app --factory --host 127.0.0.1 --port 8000
```

Open [the local app](http://127.0.0.1:8000/app/) and connect with an authorized token. In Investigations, select an approved model and compare a baseline prompt with a changed prompt. Open the saved run to inspect its evidence or rerun the frozen plan.

The local launcher uses the review registry. See the [validation lab](docs/v0.5/validation.md) for offline adapter and worker checks.

## Architecture

| Component | Responsibility |
| --- | --- |
| [API](backend/api/) | Authenticates requests, stores investigation plans, and queues runs |
| [Core and workers](backend/core/) | Executes experiments, compares checkpoints, and verifies evidence |
| [Frontend](frontend/) | Displays investigations, drift, and decision history |
| [SDK](backend/sdk/) and [CLI](backend/cli/) | Integrate verification into developer workflows and CI |
| [Schemas](schemas/v0.5/) | Define versioned integration and API contracts |

Local investigations use SQLite by default. For external investigation workers, configure the same approved targets, database, and artifact store on the API and worker. Set `EVALS_INVESTIGATION_WORKER=external` and start the supervisor with `python -m backend.core.investigation_worker`.

## Tests

```powershell
python -m pytest -q -rs backend/tests
npm run test --workspace @evals/frontend
bun test shared/tests
```

The [acceptance guide](docs/v0.5/acceptance-tests.md) lists additional setup for PostgreSQL, Chromium, and trained checkpoint tests. The test summary shows which optional profiles ran.

## v0.5 documentation

- [Architecture](docs/v0.5/architecture.md) and [checkpoint comparison](docs/v0.5/checkpoint-comparison.md)
- [SDK and CI](docs/v0.5/sdk-and-ci.md) and [continuous verification](docs/v0.5/continuous-verification.md)
- [Capability review](docs/v0.5/capability-review.md) and [release rehearsal](docs/v0.5/release-rehearsal.md)
- [Product requirements](EVALS_PRD_v0.5.md), [implementation status](docs/v0.5/context.md), and [delivery checklist](tasks/v0.5-todo.md)

# EVALS on Windows

Run PowerShell from the repository root. The launcher uses .venv if present. Only a fresh installation needs these dependencies.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[server,test,forensics]"
npm.cmd ci
```

## Local desktop mode

Double-click **Start EVALS.cmd**. With no arguments, the launcher prepares missing review settings, starts the loopback API and an external worker, then opens the workspace. Keep the terminal open. Use Ctrl+C when done. If an older instance is running, stop its API and worker first. Restarting the launcher loads the updated backend. The registry and database persist. Existing registered checkpoints remain available.

[Workspace](http://127.0.0.1:8000/app/) · [Website](http://127.0.0.1:8000/) · [Health](http://127.0.0.1:8000/health)

**Local identity.** The launcher binds to 127.0.0.1:8000 with proxy headers disabled. The UI automatically requests a one-hour developer session and renews it in memory. Anyone with access to this local computer can act as the developer. Do not tunnel the port, use a reverse proxy or share the computer with untrusted users in this mode. The normal ASGI factory requires bearer authentication. Use the separate API command with --require-token to disable automatic access. To use a reviewer account, choose Use a workspace token and supply a reviewer token.

If port 8000 is busy, run `python preview.py desktop --port 8100`. Use the same port when opening the workspace manually.

## Connect and investigate

1. Choose **Models**. Paste a Hugging Face model link or a GitHub release link, then enter a read-only token from the matching provider. Choose **Connect model**. The repository key is for download only. Do not enter a provider key in the workspace access-token field.
2. A Hub repository root resolves main. A /tree/REVISION link pins another revision. A GitHub root resolves the latest published release. A /releases/tag/TAG link selects a release. Use simple tags or branch names without slashes. Repository source code, archives and Git LFS pointers do not substitute for individual release assets. The token goes to the local server and downloader, not into the model registry, query string or browser storage. Keep the panel open to watch progress. Only one import runs at a time per API process.
3. Once registered, choose **Design experiment** or **Inspect model**. Design a behavioral comparison by entering a question, two prompts and the expected exact answer. The Inspect step copies the recipient and donor prompts into empty fields for that same model. Verify positions for the actual tokenizer. An approved internal checkpoint enables white-box capabilities. The import itself does not run inference.
4. **Test hypothesis** lets you patch or ablate at one site with matched controls or run a multi-site sweep. Select a score target including any leading space. Controlled tests save their plan. A quick capture without a score token is a temporary forensics job, not a frozen test.
5. **Visualize** opens the active result. Inspect the signed effects, scores, missing cells and controls. Use **Reproduce** to review the saved run and select **Rerun saved plan**. A rerun by the original author does not establish independent reproduction.

The UI importer is enabled for the local developer identity. Authenticated HTTPS installations can opt in explicitly for admins of a single tenant with EVALS_UI_IMPORT_TENANT set to the tenant UUID. Configure one API process with a shared writable EVALS_MODEL_REGISTRY_PATH, HF_HUB_CACHE, installed scripts and matching external worker. Use a dedicated registry/cache per deployment. Checkpoints and evidence are shared within that workspace, not isolated per user. Import progress lives in API memory. If the page reloads, reopen Models to check the persisted registration. Unsupported imports must be retried.

## Separate terminals (optional)

Use setup once if the local registry is missing. To start without Qwen, use setup --empty. The no-argument launcher handles this automatically.

```powershell
& '.\Start EVALS.cmd' setup
& '.\Start EVALS.cmd' api
```

In a second shell at the same location run the worker.

```powershell
& '.\Start EVALS.cmd' worker
```

In a third shell, only if testing manual access, copy a developer token. Add --role reviewer for the reviewer.

```powershell
& '.\Start EVALS.cmd' token | Set-Clipboard
```

## Optional command-line import

Use this alternate operator workflow only while both services are stopped. Use a trusted base-model export with a supported transformer architecture. Supply a full lowercase commit SHA, a unique short target ID and a least-privilege repository read token at the hidden terminal prompt. Replace the uppercase identifiers in these examples. Choose one source.

```powershell
.\.venv\Scripts\python.exe -m scripts.private_models hf OWNER/MODEL FULL_COMMIT_SHA my-model
.\.venv\Scripts\python.exe -m scripts.private_models github OWNER/REPO FULL_COMMIT_SHA my-model --tag RELEASE_TAG
```

Hugging Face uses the repository root at the pinned revision. GitHub uses individual release assets attached to a matching tag, not Git LFS pointers, source code or ZIP files. Publishing a release under a tag does not prove its assets were built from that commit. Verify the source independently. Both paths require model.safetensors, config.json and tokenizer.json. Only allowlisted model and tokenizer files are staged. Single-file CPU float32 profiles only, up to 8 GiB of staged files. Allow additional scratch space for output and cache. The importer rejects an existing destination or duplicate target. Arbitrary code, sharded weights, adapter stacks, quantized checkpoints and native Neutrino runtimes are outside this importer. A successful registration checks inventory, hashes and architecture metadata. Runtime support still depends on tokenizer, hook compatibility, memory and the experiment. The checkpoint remains on disk and is visible to authorized users in this review tenant. Never commit local data or credentials.

Restart API and worker and reconnect. Choose Models to inspect the available targets and operations. For a fresh behavioral comparison, choose Investigations, enter two prompts and a single expected output, and run the comparison. This is exact-match scoring. For Model forensics, select an approved target, choose White box and Check capabilities. Select valid layers and token positions for that tokenizer. Start with one prompt and Capture activation summaries. Patch requires a donor and aligned positions. Ablation does not. Set a score target and choose Run causal sweep to compare controlled effects. Select a measured bar to inspect the evidence. Missing or failed controls stay in the table. Discovery alone does not establish a mechanism.

## Hosted model API

For a trusted HTTPS endpoint compatible with POST /chat/completions, replace the ordinary start commands with the following, in separate terminals.

```powershell
& '.\Start EVALS.cmd' api --hosted
& '.\Start EVALS.cmd' worker --hosted
```

Give both processes the same provider base URL (often ending in /v1), model ID, expected provider revision if known, and API key. The operator enters the key locally. It is held in the process environment and inherited by worker subprocesses. Do not paste it into the website. A repository read token and a hosted endpoint key are different. A repository URL is not an inference endpoint. The existing adapter requires support for chat messages, seed, temperature and max_tokens. Provider requests send prompts to that endpoint and may cost money. Text comparison and verified metadata depend on the response. A hosted chat API does not provide internal layer access. One hosted endpoint may be configured alongside local checkpoints.

See [capability review](capability-review.md) for deployment and scientific limits. Signed release decisions require their own reviewed contracts, calibration and independent verification.


See the [validation lab](validation.md) for local checkpoint and worker checks.

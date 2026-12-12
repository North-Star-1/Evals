# Run the EVALS demo on Windows

The demo creates two synthetic refund campaigns, then runs activation capture,
ablation, and activation patching on CPU. It starts a localhost server with its
own database, artifact store, and signing secret. Each run creates fresh IDs.

## 1. Prepare the checkout

Run these commands in PowerShell. The second line creates a virtual environment
if you do not already have one. The launcher uses the virtual environment
directly, so PowerShell activation is optional.

```powershell
cd C:\Evals\Evals
if (-not (Test-Path .\.venv\Scripts\python.exe)) { python -m venv .venv }
.\.venv\Scripts\python.exe -m pip install ".[server,test,forensics]"
npm.cmd ci
```

## 2. Cache the small forensics checkpoint

```powershell
$env:HF_HOME = "$PWD/data/demo-hf"
.\.venv\Scripts\python.exe -c "from huggingface_hub import snapshot_download; snapshot_download('hf-internal-testing/tiny-random-gpt2', revision='71034c5d8bde858ff824298bdedc65515b97d2b9', allow_patterns=['config.json','tokenizer.json','tokenizer_config.json','vocab.json','merges.txt','model.safetensors','special_tokens_map.json'])"
```

This checkpoint has random weights. It runs real PyTorch inference and exercises
the same GPT-2 forward hooks, permissions, and reporting used by the forensics
adapter. Its probability changes demonstrate the measurement workflow.

## 3. Start the demo and sign in

```powershell
.\.venv\Scripts\python.exe -m backend.tests.demo_walkthrough --tiny-forensics --keep-open
```

Open [the local workspace](http://127.0.0.1:8765/app/) when the console prints
the workspace token. Paste that token into the page and click **Connect**.
Keep PowerShell open. Save the campaign, trial, decision, and forensics job IDs
from this run for the next steps. If port 8765 is busy, add `--port 8767` and
open the address printed in your terminal.

## 4. Walk through the release decision

1. Under **Projects** and **Risk contracts**, inspect the seeded projects and
   approved contracts. The launcher registered a pinned synthetic candidate,
   sent the draft for review, and approved it with a reviewer identity.
2. Under **Campaigns**, paste the `PASS` campaign ID into **Campaign ID** and click
   **Monitor**. The launcher leased and completed 60 scripted simulator trials.
3. Under **Release reports**, paste the corresponding decision ID and click
   **Load report**. Check the signature status, the 60 valid trials, and the
   roughly 4.87% upper failure bound. Repeat with the `BLOCK` decision ID.
4. Under **Failure explorer**, paste the `BLOCK` campaign ID and click **Load
   trials**. Select a trial marked `fail`. Inspect verifier findings, the
   lost acknowledgment in the timeline, and expected versus actual state.
   The initial refund committed before the timeout. Retrying without the
   same idempotency key produced a second simulated refund, so the gate blocked.
5. To replay an actual recorded response, run this in another PowerShell window
   using the demo token and the trial ID you inspected. The first timed-out
   call appears in the fault timeline. The successful retry has a recorded
   response available for replay.

   ```powershell
   $demoToken = Read-Host "Paste the local workspace token"
   $demoTrial = Read-Host "Paste the trial ID"
   Invoke-RestMethod -Method Post `
     -Uri "http://127.0.0.1:8765/trials/$demoTrial/replay" `
     -Headers @{ Authorization = "Bearer $demoToken"; "Idempotency-Key" = [guid]::NewGuid().ToString() } `
     -ContentType "application/json" -Body '{"mode":"recorded_tool_replay"}'
   ```

## 5. Walk through model forensics

1. Open **Model forensics**, select the GPT-2 target and **White box**, then
   click **Check capabilities**. You should see permission to capture activations
   and run interventions.
2. Paste the printed capture job ID into **Forensics job ID** and click
   **Refresh result**. The verified run returned 32 values summarized for layer
   0, token position 0. Raw tensors were disabled.
3. Load the ablation and patch job IDs the same way. The verified run measured
   a control probability around 0.00104549 for next token `a`. Ablation changed
   it by about −0.00000919 and patching by about −0.00000802. The report shows
   nonpositive effects under the counterexample seeds. These numbers describe
   the selected prompt, layer, token position, and checkpoint.
4. To submit your own capture, enter `The capital of France is` as the
   experiment prompt, set layer and token position to `0`, then click
   **Capture activation summaries**. Refresh until the job completes.
5. To repeat the interventions, keep that scope, enter `a` as the score target
   and `7` as the seed, select **Ablate selected activation**, and click
   **Compare with controls**. For patching, select **Patch from donor prompt**
   and use `Berlin is in Germany` as the donor. Refresh the result after each job.

Press Enter in the launcher terminal to stop the demo. Rerunning it creates new
campaigns and results.

## Full GPT-2 option

The full checkpoint download did not finish during verification. To try that
variant once the weights are cached, use the following commands. This downloads
roughly 523 MiB of weights in addition to the tokenizer files.

```powershell
$env:HF_HOME = "$PWD/data/demo-hf"
.\.venv\Scripts\python.exe -c "from huggingface_hub import snapshot_download; snapshot_download('openai-community/gpt2', revision='607a30d783dfa663caf39e06633721c8d4cfcd7e', allow_patterns=['config.json','generation_config.json','tokenizer.json','tokenizer_config.json','vocab.json','merges.txt','model.safetensors'])"
.\.venv\Scripts\python.exe -m backend.tests.demo_walkthrough --forensics --keep-open
```

The full model variant selects layer 0 and position 4, compares the probability
of ` Paris` (keep the leading space), and uses `The capital of Germany is` as the
patch donor. Passing this demo would establish execution for this experiment.
Validating a product finding requires a separate experimental design and review.

## What the demo covers

The live API and simulator demonstrated contract approval, trial leases, evidence
ingestion, signed release decisions, failure inspection, and recorded replay.
The forensics job API completed three actual CPU model jobs on the tiny checkpoint.
In Edge, sign-in, campaign monitoring, evidence inspection, both release reports,
and all three forensics results were exercised. A fresh activation capture was
also submitted from the browser and completed. The automated suites passed
393 backend, 48 frontend, and 24 shared tests.
The automated suites also cover GitHub check payload validation and the
finding-to-contract workflow using synthetic inputs. Deployment work still
includes a real isolated candidate worker, live GitHub checks, durable artifact
storage, and production model validation.

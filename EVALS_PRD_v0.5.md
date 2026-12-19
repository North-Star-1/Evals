# EVALS v0.5 · Continuous Model Verification

16 December 2026 · Product and engineering specification · Implementation pending

[Execution guide](docs/v0.5/context.md) · [Acceptance tests](docs/v0.5/acceptance-tests.md) · [Delivery checklist](tasks/v0.5-todo.md)

## Product decision

Deliver one end-to-end release gate first. A reviewer selects a supported finding, freezes its controlled experiment as a versioned Risk Contract, and requests a subscription to a model family. Each newly registered checkpoint in scope produces a signed decision with the paired measurements needed to challenge it. The release engineer can distinguish a smaller intervention effect from a broken experiment.

Ship CPU float32 first. Require a trained GPT-2 derivative, unchanged control and incompatible Qwen challenge. Qualify additional runtimes separately. Require all six collector scopes below for the full v0.5 label. If delivery must narrow, offer an explicitly scoped preview after Part 15. Defer production remote execution, learned alignment, new circuit claims, SAE training, new head edits, general streaming infrastructure and autonomous remediation.

**Product test.** Starting from a reviewed revision, an engineer completes the workflow without writing a scorer or editing JSON. A different engineer verifies the decision from authorized evidence, identifies the first divergent group and arm, and reproduces the result. A missing prerequisite is visible even when behavioral outputs match.

## Requirements

| ID | Engineer outcome | Acceptance evidence |
|---|---|---|
| V01 | Register and distinguish a checkpoint, derivative or adapter stack | Parts 02–05 identify bytes, lineage, verified operations and unavailable comparisons. |
| V02 | Investigate behavioral and internal differences on paired inputs | Parts 06–10 retain comparable measurements, repeat noise and explicit mapping limits. |
| V03 | Protect a reviewed finding without rewriting its experiment | Parts 11–13 bind independent approval, effect direction, controls, sample and decision boundary. |
| V04 | Verify every subscribed revision automatically | Parts 07 and 14 recover from interruption and duplicate events with one accepted result per cell. |
| V05 | Explain an outcome and challenge its evidence | Parts 15–16 link history to both checkpoints, per-group effects, exclusions and reviewer evidence. |
| V06 | Distinguish a valid evaluation from a model passing it | Parts 10, 17 and 18 qualify each collector separately. |
| V07 | Enforce current results in CI | Parts 19–20 reject stale checks, preserve old clients and demonstrate rollback. |

## User journey

- **Finding.** Show revision, hypothesis, discovery and validation lineage, reviewer, control failures and expiry. Enable “Protect finding” only for an eligible intervention claim with independent agreement and linked reproduction. Explain each disabled field. Never upgrade a behavioral claim.
- **Contract.** Prefill the exact source version and reference. Lock dataset digest, split and semantic groups, templates, labels, seeds, sites, token roles, donor mapping, intervention and controls. Display direction, units, tolerances, coverage, error budget, allowed loss and boundary examples. Show estimated passes, memory and schedule cost. A separate approver sees a diff and signs the canonical version. Editing creates a draft successor. Retirement stops future runs.
- **Registry and comparison.** Display lineage branches, effective configuration and per-operation compatibility before submission. Side-by-side views synchronize by group and token role. Show output differences, probabilities, margins, trajectory, attention, activation similarity and matched effects with units. Mark unmapped cells explicitly. Selecting a cell opens both arm records and trace links. A changed site opens a new exploratory investigation.
- **Drift dashboard.** Filter timeline by family, contract version, candidate, profile and date. Show changed answers over eligible pairs, missing groups, decision history, layer heatmap, intervention deltas and uncertainty. Distinguish disused, expired and pending results. Separate baselines on reapproval. Provide keyboard navigation, textual tables, accessible status labels, stable deep links and a redacted reviewer view.

## Release criteria and operating signals

- Require all twenty acceptance records, current upstream prerequisites, a real independent reviewer, all three reference outcomes, and no unresolved evidence-integrity or isolation defect. Synthetic fixtures and automated identities cannot replace human agreement. Do not assign legacy L5 without the existing campaign proof.
- Require all six scoped collector reports with independent reproduction, explicit unsupported fields and separate method qualification. Keep any missing scope out of support claims. A missing mandatory scope holds the full release.
- Run backend, browser, frontend, migration, API compatibility, CI and offline verifier suites. Record skipped cases and reasons. Require clean hook teardown and subsequent inference after injected failures. Exercise duplicate delivery, lease loss, revocation, redaction, path traversal and corrupted archives.
- Record submission-to-decision time, queue delay, peak RSS, measured VRAM, attempts, retained bytes, eligible groups, inconclusive reasons, false blocks on unchanged controls and independent agreement with denominators. Set resource caps from measured development profiles before validation. Require CPU completion under approved caps and no silent fallback. Advertise RTX 4060 Laptop GPU support only after measured execution within its 8 GB envelope and independently qualified tolerances.
- Pilot with one opt-in tenant in advisory mode. Enable required checks after successful shadow decisions and rollback rehearsal. On integrity failure pause submissions, block new reliance, retain signed history and record operator recovery. Keep the v0.3 human pilot separate.

## Product positioning

These are integration choices based on published interfaces. No competitor was benchmarked. The product bet is a chain of independently checkable decisions across revisions. Model comparison itself is already available elsewhere.

| Approach | Reusable capability and boundary |
|---|---|
| [Goodfire Silico](https://www.goodfire.com/silico) | Goodfire describes model diffing and causal analysis in an interpretability agent. Accept proposed sites as discovery leads with provenance. Require local controlled validation before gating. |
| [TransformerLens](https://transformerlensorg.github.io/TransformerLens/content/news/release-4.0.html) | Hook points and TransformerBridge offer a parity oracle for supported models. Compare hook locations, preprocessing, logits and cleanup before adopting an optional adapter. |
| [NNsight / NDIF](https://nnsight.net/ndif/jobs/) | Remote traces have job identities and polling. Reserve executor receipts for future providers. Provider completion cannot establish local weight identity or permission to export prompts. |
| [Neuronpedia](https://docs.neuronpedia.org/api/) | Feature lookup, activation tests and steering support exploration. Link exact model and feature-set revisions where permitted. Feature numbers alone cannot identify equivalent mechanisms. No default uploads. |
| [MURANO](https://github.com/UKPLab/murano) | Paired datasets, activation recording, steering and experiment pipelines overlap with investigation design. Evaluate importing declarative pairs and seeds. Require stable group IDs and independently resolved sites. |
| [Inspect AI](https://inspect.aisi.org.uk/eval-sets.html) | Restartable evaluation sets and retries inform campaign recovery. Offer a behavioral result adapter with sample provenance. Distinguish retried attempts from independent samples. |
| [pyvene](https://stanfordnlp.github.io/pyvene/docs/index.html) | Intervention configurations support a second implementation for parity tests. Translate an allowlisted subset and verify source, recipient and hook semantics before trusting numbers. |
| [Circuit Tracer](https://github.com/decoderesearch/circuit-tracer) | Attribution graphs use pretrained transcoders and include error nodes. Retain graph and transcoder digests as hypothesis sources. Require a separate intervention test for any causal claim. |

No new framework is mandatory for the core path. Prioritize TransformerLens or pyvene as optional independent numerical checks, then dataset and behavioral imports. Record licenses, versions, resource use and parity failures before shipping an integration.

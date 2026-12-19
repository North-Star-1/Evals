# Architecture and persistence

## System boundary

The authenticated API resolves rights, canonicalizes the requested experiment and returns a durable receipt. A dispatcher resolves subscriptions and creates parent runs. Existing investigation workers execute bounded child plans. A reducer reads accepted observations, applies the frozen decision policy and publishes a signed report. The dashboard and CI read the same report. The API process must never load model weights.

[Execution and recovery](continuous-verification.md) · [Public API](sdk-and-ci.md) · [Contract rules](regression-contracts.md)

## Baseline and ownership

Static audit of Evals at `af7c8cc3a4608f396ad64ed7d5d33e2701b8d010`. Dedicated local branch `codex/v0.5-continuous-verification` starts there. Findings below distinguish repository records from proposed behavior. The planning audit did not rerun suites or trained models.

Read the v0.4 PRD, context, architecture, release evidence, model registry, benchmark collectors, evidence and replay guides, and tasks/todo.md. The PRD and guides describe intended work. Use the later evidence and source for implementation status. For example, the registry guide still calls Qwen pending. The release record reports two trained CPU investigations, 24 discovery cells and ten validation groups per checkpoint, four verified archives and 692 backend passes on a working tree based on 696c964. Those observations do not certify this HEAD. Task 20B, Gate 4 and pilot checks remain open in the checklist. Neither past effect sizes nor exploratory sites become acceptance thresholds.

| Area and source | Existing behavior | v0.5 change |
|---|---|---|
| backend/core/model_registry.py, ApprovedCheckpoint and resolve_approved_checkpoint | Operator manifest pins tenant, revision, tokenizer, allowed files, rights, operations and caps. The loader expects a known file set including model.safetensors. | Preserve authorization. Add immutable lineage and composition identity, derived local snapshots, per-profile proofs and pair compatibility. |
| backend/api/app.py around 2198–2350, findings.py, finding_evidence.py | Evidence, reviews and linked reruns address revisions. Investigation contracts check explicit revision, supported interpretation, latest agreement and evidence before retaining FindingSource. | Compile these citations into controlled execution parameters. Revalidate them throughout the lifecycle. |
| contracts.py, storage.py, release_gate.py | Draft, review, active and retired contracts, serialized records and campaign checks for critical failures, strata and sample completeness. | Add a discriminated paired protocol. Independent groups cannot be encoded as arbitrary campaign trials. Preserve old evaluator and decision bytes. |
| investigation_worker.py, forensics_worker.py, diagnostic_experiments.py | Claims, isolated inference, diagnostic cell recording, artifact publication and worker fencing provide execution primitives. | Add a durable parent coordinating pinned child plans and matching accepted observations across revisions. |
| benchmarks.py, reference_metrics.py, docs/v0.4/benchmark-collectors.md | BE2, MI1 restoration, MI3 trajectory and DX1 have scoped evidence. drift() evaluates supplied arrays including scalar Wasserstein distances and optional firing deltas. | Measure both checkpoints and a repeat. Keep CKA distinct from existing drift arithmetic. Require a real collector for each new scope. |
| frontend/src/findings.js, investigations.js, explorer.js and explorer_dom.js | Revision review and JSON contract submission coexist with single-run token, layer, attention, trajectory and sweep views. | Prefill a typed contract, link two synchronized views, expose history and missing measurements. |
| backend/core/ci_adapter.py and app.py around 2871 | GitHubCiAdapter checks tenant, head, manifest and decision, prohibits auto-merge. Existing regression protection uses changed/control campaign traces and current source agreement. | Add trusted paired-decision verification and an Action. Keep existing campaign proof semantics. A green check alone confers no evidence level. |

**Dependency agreement.** The v0.4 owner closes release validation, human reviews and pilot accounting. The v0.4.1 PRD in the separate scientific-credibility checkout is a dependency proposal. Consume its versioned readout-replacement flags, strength and reverse controls, frozen search/selection/stopping rules, review status, authenticated manifests, redaction policy and measured cost fields. Agree on a redacted valid fixture and negative fixtures for direct replacement, expired review and invalid signature. Pin accepted versions after merge. Until then, design interfaces against fixtures and keep production approval disabled. Do not copy pending changes or modify that checkout. Reconcile the branch with the accepted baseline before integrating. If an older finding lacks required proof, offer a linked revalidation draft, preserving history.

## Persistence

**Database.** Add migrations and upgrade fixtures for SQLite and PostgreSQL. Namespace every relation by tenant and enforce project scope on links. Use composite foreign keys or explicit scoped resolver checks for existing JSON records.

- `model_families`, `model_versions`, `version_edges`, `capability_proofs` store immutable identities, typed parent order and profile-specific probe receipts. Index family and registration time. Deduplicate payload bytes separately from version IDs.
- `mechanistic_contract_versions` references the Risk Contract, exact finding revision, review, source plan, reference and canonical policy. Unique project, slug and version. Append approvals and retirements. Protect older workers by routing new kinds only to capable consumers.
- `verification_subscriptions`, `verification_outbox` and `verification_runs` store triggers, immutable membership, status, trace and rerun links. Unique subscription, event, candidate and contract version within tenant. Index due time and lease expiry. Commit event with registration and receipt with parent creation.
- `verification_children` links existing investigation runs by role and shard. `comparison_results` stores metric, mapping, group, accepted attempt locators and artifact hashes. `verification_decisions` appends signed report digests, supersession and evidence expiry. Index candidate and contract history. Keep large tensors outside SQL.
- Deploy readers first. Import legacy targets as references with unknown ancestry where necessary. Never infer reviewed status, migrate old digests or auto-enroll contracts. Rehearse mixed versions, backup, restore and rollback. Pause triggers, drain or cancel work and retain readers and evidence.

## Trust and retention

Sign canonical report bytes with an operator-held key using the accepted v0.4.1 trust format. Include schema, decision ID, timestamps, signer key ID, identities, contract and scorer digests, arm locators, eligibility counts, estimates, intervals, thresholds, reason codes, trace, artifact digests, environment and limitations. Verify against separately distributed trust roots with rotation and revocation policy. Recompute from accepted observations before signing. Verify archive paths, sizes, duplicate entries and hashes before parsing. Separate integrity, numerical replay, current permission and human agreement. Reject cross-tenant joins and recheck both targets at every read and export. Redact prompts, tensors and secrets from logs. Restrict raw export by rights and TTL. Preserve dated decisions after expiry while disabling fresh reliance. Previously exported copies cannot be recalled.

## Failure boundaries

| Failure | Durable outcome | Recovery |
|---|---|---|
| Registry commit succeeds, dispatcher crashes | Unacknowledged event and stable ID | Resume delivery after probe completion. |
| Child publishes after losing lease | Rejected attempt and audit event | Reconcile ownership before accepting a successor. |
| Artifact is missing or its digest changes | Ineligible evidence and retained reason | Suspend reliance and require a fresh linked run. |
| Report signer unavailable | Unsigned pending result, CI closed | Recheck eligibility before retrying signature publication. |
| Rights change during reduction | No protected payload leaves the worker | Reauthorize all inputs before any retry. |

Persist accepted result and publication intent together. An outbox consumer may retry publication only for the same report digest. A reviewer must see the original decision date, the current trust assessment and the reason for any change.

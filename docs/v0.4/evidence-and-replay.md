# Evidence, findings and reproduction

[Parts 03–04](context.md#part-03) · [Part 19](context.md#part-19) · [Pilot sign-off](../v0.3/part16-reproduction.md)

## Claim-level evidence

Use the existing level names. Determine the strongest justified claim for each cited measurement. Record independent review and regression protection separately so that a reviewed behavioral result cannot acquire an internal mechanism claim. A diagram label describes the view’s purpose only. Show the actual evidence status alongside it.

| Level | Minimum proof |
|---|---|
| L0 observed | Identifiable retained observation with scope, model and availability |
| L1 reproduced | Linked comparable repeat with matched scores within tolerance |
| L2 localized | Verified component or position measurement with a location and observational limits |
| L3 intervention-tested | Complete matched intervention with passing sham, exact site, checkpoint, retained scores and declared controls |
| L4 independently verified | Distinct authorized engineer reviews the same plan and evidence, completes an independent rerun and records the comparison |
| L5 regression protected | Exact reviewed revision linked through an approved contract and verified changed and control cases |

The release report records L5 when a finding-linked campaign blocks a verified failure in the `changed` stratum and has a verified pass in the `control` stratum. The two retained trials must start from the same recorded state and have different final states. Both traces must identify the approved contract digest. At decision time, the linked agreement and its source evidence must still be current. The report preserves the trial links alongside the exact source finding revision.

Preserve the underlying claim kind at every level. A causal sweep with a shared sham cannot label every cell L3. A negative or null intervention can be tested without supporting the hypothesis. Generalization requires the [validation criteria](statistical-validation.md). Mark missing or expired evidence explicitly while preserving historical decisions and their dates.

## Citation contract

Extend the existing finding resolver with the plan version, run, cell ID, input, repetition, seed, arm, metric, unit, observed revision and artifact digest. Require a single matched set per measurement and verify membership in the same authorized investigation. A validation claim links to its discovery source and validation arms. Preserve the original behavioral pair and three-arm intervention citation formats.

A reviewer opens a revision-specific link, follows the trace to retained evidence, compares a linked rerun and records agreement, disagreement or unavailable evidence. Editing a claim creates a new revision. Generate a draft risk contract only from the eligible reviewed revision and retain the separate contract approval step.

## Export contract

1. Authorize the tenant, project, investigation and run. If run_id is omitted, select the sole completed run only. Return a choice requirement for multiple runs. For no completed run, allow a metadata-only preview labeled incomplete. Exclude other runs unless explicitly linked and authorized.
2. Resolve model ID and requested revision from the target snapshot, observed revision from the run, and the frozen plan by that run’s version. Include runtime fingerprints, dependency versions, tokenizer, device, precision, seeds, input and template digests, limits, component and metric settings. Missing identity is an explicit limitation.
3. Include redacted plan, trace spans, observation locators, control outcomes, artifact manifests, permitted evidence bytes, finding revision and reviewer decisions where available. Preserve original digests separately from digests of exported redacted files. Record omissions. Never export credentials, protected execution inputs or tensors without current permission.
4. Use one canonical manifest for JSON and ZIP with schema version, run, source links, profile, per-file relative path, byte length, SHA-256, evidence scope and replay eligibility. Hash the payload files before writing the manifest. Anchor its digest to the retained export record. File hashes alone do not establish authorship.
5. Verify paths and bytes before reading payloads. Reject duplicate or escaping paths, missing required entries and mismatched hashes. Use trusted installed verifier code. The existing generated reproduction.py only prints metadata. Label any helper according to what it actually verifies.

## Reproduction states

| State | User-facing action |
|---|---|
| Integrity verified | Inspect the authorized snapshot and verify digests locally |
| Linked rerun available | Submit a new run through the target’s current policy with the frozen source plan |
| Incomplete or unavailable | List exactly which inputs, rights, artifacts, runtime or revisions are missing |
| Mismatch | Preserve both runs and show the first divergent arm and maximum difference |

v0.4 requires offline archive verification and an authorized linked rerun. Full disconnected deterministic model replay remains DX2 work. Never silently call a remote provider to fill an offline gap. Revocation must block new reads and exports. Record that externally saved copies cannot be recalled by the application.

Export with `GET /investigations/{id}/bundle?run_id={run_id}&format=zip`. Save the SHA-256 value from `X-Evals-Manifest-Digest` with the review record. Verify the ZIP using the installed project code.

```powershell
.venv/Scripts/python.exe -m backend.core.bundles investigation.zip --manifest-digest $manifestDigest
```

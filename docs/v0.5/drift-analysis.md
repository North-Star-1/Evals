# Drift dashboard and investigation

## Reference verification workflow

1. Use the link from a mechanism finding or open **Reference verification** and enter its exact finding ID and revision. Use the existing finding review flow to obtain a current agreement on an independent reproduction. A separate source operator exports the signed source and stages it in the configured source store. See the [GPT-2 source workflow](gpt2-capital-reference.md).
2. Select the registered reference and enter the frozen policy and its disjoint development study. The wizard can preview the calibration digest. Include `paired_activation_limit` when the paired run needs its own activation budget. The signed contract binds that limit and the worker also enforces both checkpoint operator caps. Compile, submit for independent contract approval, and activate the approved version.
3. Create a fixture surveillance subscription and register the changed candidate with derivative lineage and the unchanged candidate as an alias. Open each registration receipt and its verification run. For an explicitly registered incompatible candidate, use **Challenge compatibility**. The challenge records metadata mismatches without consuming holdout access.
4. Compare the eligible groups, paired effect and loss, and individual arms. Publish the signed decision as an approver. Download the signed bundle with `GET /v1/release-decisions/{decision_id}/bundle`, or use the browser download.
5. A different authorized operator can request a linked rerun and download it with `GET /v1/verifications/{run_id}/receipt`. Transfer the signed files and distribute approved public trust roots separately.

```powershell
python -m backend.core.mechanistic_bundle release.json --tenant <tenant-id> --decision-id <decision-id> --decision-trust decision-trust.json --approval-trust approval-trust.json --rerun rerun.json
```

Omit `--rerun` to verify and replay the original decision on its own. For a measured component the verifier rejoins the retained arms, regenerates the effect estimates, and checks the signed verdict. For an unavailable component it retains the signed reason. A supplied rerun must have a different actor, execution, and worker receipts. The verifier checks every score against the frozen tolerance before comparing the verdict. It reports expiry against the local clock. Current source review, rights, or revocation after download are evaluated when the release is reopened in the control plane.

## Release questions

| User question | Display | Drill-down |
|---|---|---|
| Which revision first changed? | Branching lineage timeline with candidate, reference and profile IDs | Open the exact historical report and its present trust state. |
| Did behavior change? | Paired accuracy, directional answer flips and candidate margin deltas | Show eligible and excluded examples with both decoded outputs. |
| Where did internal signals move? | Layer-pair CKA, attention divergence and same-reference repeat | Show aligned row count, role mapping, units and missing-data reasons. |
| Did the tested dependency weaken? | Reference and candidate effects, loss interval and allowed loss | Open clean, changed, sham, patch and matched control arms. |
| Can the release proceed? | Required contracts, unresolved prerequisites and signed verdict | Open the decision rule, verification evidence and linked rerun. |

## Reading history

Open **Drift dashboard** with a signed decision ID, or use **Open drift dashboard** on the signed reference report. The dashboard shows the registered candidate lineage and a group table of signed effects and loss. Group links carry the exact decision, run, and group IDs. The aggregate route `GET /v1/release-decisions/{decision_id}/drift` rechecks tenant access and current decision evidence on each load. The table marks pending and expired values explicitly.

History uses verified publications for the selected tenant, project, and model family. Changes to the reference, contract version, protocol, or execution profile appear as a break in the series. Reruns link back to their original decisions when present in history. Repeat publications for the same measured runs appear once. Pending, expired, and completed inconclusive decisions have separate statuses.

The CI publication response provides the dashboard URL in its `Link` header. From the selected group, **Open raw group measurements** fetches `GET /v1/release-decisions/{decision_id}/drift/raw` with the exact `run_id` and `group_id`. The endpoint requires contract read and tensor export permissions, current export rights for both pinned checkpoints, and evidence whose digest matches the current signed decision. When export rights are revoked, authorized users can still follow the aggregate links and read retained signed losses labeled as historical. Expired group scores are unavailable.

## Investigation workflow

Open a failing decision from CI. Restore project, run, comparison, metric, group and site using opaque IDs. Show the signed rule and the groups with the largest loss contributions. Sorting must leave the frozen estimate unchanged. Select a group to inspect the matched controls and a trace. Offer a linked reproduction and a separate exploratory follow-up. Editing a layer or token starts a derived plan.

Use distinct legends for signed losses and similarities. Provide a table equivalent for heatmaps and a keyboard path from timeline to evidence. Reauthorize deep links on every load. Redacted views retain permitted aggregate evidence and explain omissions. A missing raw tensor right must never expose values through tooltips, downloads or accessibility text.

[Metric definitions](checkpoint-comparison.md) · [Decision criteria](regression-contracts.md)

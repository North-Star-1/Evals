# Part 16 · Independent reproduction checklist

Use this with [context.md](../../context.md#9-v03-investigation-architecture--pilot-log-merged-from-docsv03contextmd) and the [automated cases](../../backend/tests/test_intervention_reproduction.py). Two test accounts exercise attribution. A second engineer must perform and sign off on the trained run.

## P16-H1 · Reopen and rerun

1. The author shares the saved run link and Part 14 verification records with an authorized second engineer. Use the [trained worker setup](../../context.md#11-session-handoff--resume-state-2026-12-13) and the original frozen plan.
2. In a fresh session, the engineer opens the link and records the source ID, plan version, checkpoint revision, tokenizer, adapter, device, precision, target token, expected direction and absolute tolerance before execution. Check prompts, donor alignment, layer, seeds and budgets against the plan.
3. Rerun from the source. Reopen both runs. Expect distinct run IDs and submitters, the same plan version, a link to the source and unchanged original observations.
4. Match baseline, sham and intervention by input, repetition and seed. Record both scores and absolute differences. For the documented two-input, single-seed GPT-2 trial expect six comparisons, each at most 0.001. Verify all cited score artifacts are readable.

## P16-H2 · Interpret the measurements

For each input and seed, subtract baseline from sham and from intervention. Check both runs' absolute sham effects against the frozen tolerance. Report each intervention effect, including zero, and flag counterexamples to the declared direction. Compare planned and scored counts separately for held-out and repeatability inputs. Record missing arms and reasons. Exclude incomplete pairs and failed controls from means. State uncertainty limits when no interval is available. Repeated seeds on one prompt do not establish generalization.

## P16-H3 · Inspect safeguards and record the decision

Inspect the [Part 14 tests](../../backend/tests/test_trained_checkpoint_worker.py) and retained worker evidence. Confirm hook cleanup after success and failure, enforcement of resource caps and denial of unauthorized raw export. Attach the relevant records.

Record reviewer, date, source and rerun links, plan version, measurement table, maximum difference, limitations and decision. Keep M3 open for missing checks, unknown or drifting versions, unavailable evidence, failed controls, missing measurements or any difference above tolerance. Preserve both runs and state why. A reproducible null or opposite-direction effect can pass reproduction even when the hypothesis lacks support.

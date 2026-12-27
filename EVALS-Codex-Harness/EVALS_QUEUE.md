# EVALS queue
Use headings with a status: DRAFT, READY, IN_PROGRESS, BLOCKED, DONE.
These are EXAMPLES, not a repository audit. Fill in paths and replace placeholders
before marking an entry READY. Only mark work you actually authorize.

## DONE | 15 runtime | Neutrino registration and paired worker
- Route: routine follow-up to the existing paired worker
- Branch: integration/v0.5-governance-hardening
- Scope: Neutrino runtime, paired worker, runtime tests and Part 15 evidence
- Acceptance: Register the pinned container through the API and run three fresh paired branches on the development fixture.
- Focused check: CUDA Python with the staged Fermion loader and `EVALS_TEST_NEUTRINO_MODEL`, `EVALS_TEST_NEUTRINO_CACHE`, and `EVALS_TEST_NEUTRINO_PAIRED=1`, running `python -m pytest -q backend/tests/test_neutrino_runtime.py`.
- Regression check: `python -m pytest -q backend/tests/test_neutrino_runtime.py backend/tests/test_v05_part04_capabilities.py backend/tests/test_v05_part12_paired.py`.
- Notes: The final CUDA suite passed all four tests, including the real intervention proof and three-branch development comparison. The paired run used a 12,288 MiB host ceiling. The final CPU regression passed 22 tests with five environment-dependent skips. Both commands exited 0. See [A15 evidence](../docs/v0.5/acceptance-tests.md#a15).

## DONE | 15B calibration follow-up | Neutrino reciprocal development study
- Branch: integration/v0.5-governance-hardening
- Scope: Freeze token-aligned reciprocal development groups, score the pinned reference, reference repeat, and changed checkpoint on CUDA, and replay the ordinary calibration offline.
- Acceptance: Check eight arms and twelve fresh forwards per direction. Keep the ten independent groups, 0.25-nat allowance, effect floors, and 20-group primary analysis fixed. Retain the result and all three measurement records.
- Focused check: `python -m pytest -q backend/tests/test_neutrino_reciprocal_calibration.py`
- Result: 720 uncached forwards and exact agreement over 160 reference-repeat arms. The ordinary rule passed 0 of 128 no-loss trials at 10, 15, and 20 planned groups. All 12 study tests passed, including offline replay.
- Evidence: [Reciprocal development study](../docs/v0.5/evidence/neutrino-ordinary-v2/README.md)

## BLOCKED | 15B | Neutrino held-out challenge and Gate 3
- Depends on: Neutrino runtime DONE.
- Scope: Local candidate derivation, development calibration, and qualification evidence.
- Acceptance: Pin the changed container and its recipe, measure the frozen development groups on all three branches, and run the existing calibration rule. Gate 3 also requires the independent approval and held-out challenge.
- Calibration follow-up: Both the prior and reciprocal development studies returned 0% no-loss power at 10, 15, and 20 planned groups. Twenty is the current protocol maximum. Qualifying ordinary calibration remains open.
- Notes: The changed checkpoint passed byte verification and its 12-forward production intervention probe with `derived_from` lineage. The ten-group study qualified the exact-fixture rule and had 0% no-loss power against the ordinary rule's 80% minimum. The registry and capability regression passed 30 tests with 18 environment-dependent skips. No independent reviewer is assigned. The held-out challenge remains pending. See the [Part 15 tracker](../tasks/v0.5-todo.md#15--reference-workflow).

## DONE | 16 | Drift dashboard
- Branch: integration/v0.5-governance-hardening
- Scope: Tenant-scoped aggregates, signed decision history, rerun links, lineage, group heatmap, and raw group evidence authorization.
- Acceptance: Reopen a signed decision and exact group after restart with keyboard navigation. Mark expired and unavailable values. Follow the CI publication link to a failed group, revoke raw access, and reload while retaining signed aggregate navigation.
- Focused check: `python -m pytest -q backend/tests/test_v05_part16_drift.py` with `EVALS_TEST_CHROMIUM` set.
- Notes: Six A16 cases passed across SQLite, Postgres, and Chromium. The combined backend regression passed 44 tests with one optional trained GPT-2 test skipped. All 86 frontend and shared tests passed. See [A16 evidence](../docs/v0.5/acceptance-tests.md#a16).

## DONE | 17 | AD1, BE3 and BE1
- Branch: integration/v0.5-governance-hardening
- Scope: Extend the existing checkpoint benchmark registry, worker evidence and promotion path for the three methods.
- Acceptance: Run disjoint activation calibration and evaluation, binary confidence calibration, and visible-step controls on a pinned local checkpoint. Retain each positive report and the separate refusal for leakage, an omitted confidence label, and a missing paraphrase. Reject promotion across methods.
- Focused check: Set `EVALS_A17_QWEN_CACHE` and run `python -m pytest -q backend/tests/test_v05_part17_collectors.py -k live_qwen`.
- Regression check: Part 10 AD3, benchmark registry, reference checks, and the existing benchmark and comparison worker tests.
- Notes: The live Qwen3 test and 75 regression tests passed. The regression skipped the opt-in live case, which passed separately. Six JSON reports were retained, and the archived outcomes were recomputed on all three worker branches. Live registrations remain drafts pending independent review. [A17 evidence](../docs/v0.5/acceptance-tests.md#a17)

## DONE | 18 | OB4 and DX2
- Branch: integration/v0.5-governance-hardening
- Scope: Local checkpoint token streaming, retained tariffs, offline reference replay, and Part 18 evidence.
- Acceptance: Measure a pinned checkpoint with and without an explicit tariff, verify retained rates and exact token counts, and replay a frozen reference with network calls denied. Record missing dependency, changed input, and network refusal evidence.
- Focused check: Set `EVALS_A18_QWEN_CACHE` and run `python -m pytest -q backend/tests/test_v05_part18_reference.py`.
- Regression check: Reference checks, replay, Part 07 recovery, and Part 08 behavioral comparison.
- Notes: The live suite passed and the final contract checks passed three tests. The SQLite and PostgreSQL regression passed 94 tests with the separately run live case skipped. Six JSON artifacts preserve the priced and unpriced streams, the reference, registry fixture, matched offline replay, and refusals. [A18 evidence](../docs/v0.5/acceptance-tests.md#a18)

## DONE | 19 | SDK, CLI, trusted Action and extensions
- Branch: integration/v0.5-governance-hardening
- Scope: Versioned integration schemas, typed Python client, CLI, scoped CI publication, trusted workflow and operator-installed extension conformance.
- Acceptance: Exercise four verification exits, timeout receipts, revoked keys, wrong candidate, moved PR head, denied extension operations and stable schema fixtures.
- Focused check: `python -m pytest -q backend/tests/test_v05_part19_integration.py`.
- Regression check: Legacy CLI, authentication, Part 13 decisions, Part 14 triggers and Part 15 signed bundles.
- Notes: Ten A19 tests and 75 regression tests passed. The regression skipped one optional trained GPT-2 test. The local GitHub simulation verified stale-head failure without a merge request. An offline wheel install ran the packaged conformance example and included the SDK and schema files. [A19 evidence](../docs/v0.5/acceptance-tests.md#a19)

## DONE | 20 rehearsal | Release rehearsal
- Branch: integration/v0.5-governance-hardening
- Scope: Full suites, populated migration and rollback, producer pause, isolation, resource measurements, profile matrix, and release disposition.
- Acceptance: Reopen legacy and signed history from a populated backup with v0.5 producers paused. Record covered and excluded profiles and evaluate Gate 4 against the documented release criteria.
- Regression check: Full backend with PostgreSQL and Chromium, frontend, shared, and release rehearsal tests.
- Notes: Final backend passed 1,018 tests with 18 documented skips. The full Qwen3-enabled run passed 1,017 with 16 skips. SQLite and PostgreSQL restore, five Neutrino CUDA tests, the local OTLP collector, 62 frontend tests, and 24 shared tests passed. [A20 evidence](../docs/v0.5/acceptance-tests.md#a20)

## BLOCKED | Gate 4 | Release authorization
- Disposition: Signed local NO-GO verified against the working-tree inventory and recorded evidence. [Signed disposition](../docs/v0.5/evidence/part20/gate4-no-go.json)
- Blockers: Gate 3 closure, independent reproduction and approval of AD1, AD3, BE1, BE3, OB4, and DX2, and production shadow-decision, protected GitHub deployment, and opt-in advisory pilot evidence remain outstanding.

## DRAFT | 01 | Local rerun handoff
- Route: routine (use architecture for complex designs)
- Branch: <verify active branch>
- Scope: <implementation files and one permitted test file>
- Acceptance: One authorized rerun creates one queued investigation consumable by
  the local test worker. No real inference. Add a focused regression if missing.
- Focused check: <exact offline command>
- Regression check: <exact offline command>
- Notes:

## DRAFT | 02 | Reviewer separation
- Branch: <verify active branch>
- Route: architecture
- Depends on: 01 DONE
- Scope: <implementation files and one permitted test file>
- Acceptance: In an isolated fixture reject self-review; preserve the legitimate
  independent review path. Do not change actual review records or authorize a run.
- Focused check: <exact offline command>
- Regression check: <exact offline command including the preceding handoff test>
- Notes:

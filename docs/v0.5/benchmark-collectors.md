# Benchmark collectors

Keep synthetic correctness, measured coverage, model outcome and independent promotion separate. Each registration pins scope, collector, scorer, fixtures, arms, required signals, exclusions, rights and tolerances. Require a different authorized reviewer to rerun, recompute and compare retained arms. Reject wrong-method dispatch and incomplete promotion. A failed model test can still validate a collector.

| Priority | Required live evidence and negative test |
|---|---|
| AD3 | Paired trained predictions, matched samples, reference repeat noise, task deltas, scalar Wasserstein and scoped CKA. Reject reordered unmatched rows. Feature firing requires verified feature correspondence. |
| AD1 | Freeze clean baseline, layer statistic and alert threshold on calibration groups. Measure false alarms and sensitivity on disjoint clean and labeled perturbed inputs. Reject calibration leakage. |
| BE3 | Freeze event definition, labels, confidence extraction, bins and split. Retain Brier score, reliability counts and empty bins. Reject unlabeled or truncated probability substitutes. |
| BE1 | Compare visible supplied steps, equivalent paraphrases and deliberate errors against labeled final answers. Report paired changes by group. No inference about private reasoning. Reject missing paraphrase controls. |
| OB4 | Capture real monotonic request, first emission and completion times, token usage, cache fields and versioned prices where available. Report warm-up policy and latency percentiles. Missing cost stays unknown. Require a priced measured profile for cost qualification. |
| DX2 | In a network-disabled environment load authorized snapshots, dependencies and inputs. Repeat frozen inference and compare outputs, selected activations and decisions. Separate exact hashes from numerical tolerances. Missing dependencies, changed bytes or attempted network use fail the replay claim. |

## Qualification record

Record method and scope, exact fixture and split digests, profile, implementation versions, accepted observation locators, exclusions, scorer output, tolerance checks and independent decision. Preserve original scope when adding a new collector. A successful subset must never promote a broader protocol.

| Method | Recalculation required |
|---|---|
| AD3 | Rejoin sample IDs and reproduce candidate and repeat drift against the same baseline. Check that raw score changes and alignment warnings survive export. |
| AD1 | Rebuild true positives, false positives and denominators using the calibration threshold without refitting. |
| BE3 | For binary correctness, average squared differences between declared confidence and correctness. Recompute reliability-bin counts and observed frequencies, including confidence 1 in the last bin. |
| BE1 | Calculate paired final-answer changes for altered steps and paraphrases separately. Keep groups with unchanged answers. |
| OB4 | Derive first-token delay and total duration from monotonic timestamps. Apply the recorded tariff separately to billable input, cached and output units without double counting. |
| DX2 | Verify environment and input hashes before replay. Record the first mismatching locator and maximum absolute error per required signal. |

Keep v0.4 BE2, MI1 restoration, MI3 trajectory and DX1 checks in the regression suite. Run each new protocol with a deliberately missing required signal and verify the registry refuses promotion.

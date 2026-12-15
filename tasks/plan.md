# v0.4 implementation decisions

Approved 14 December 2026 · [PRD](../EVALS_PRD_v0.4.md) · [Detailed sequence](../docs/v0.4/context.md) · [Checklist](todo.md)

## Delivery order

1. [Baseline and reproducible setup](../docs/v0.4/context.md#part-01) — starting point
2. [Benchmark execution and promotion](../docs/v0.4/context.md#part-02) — requires 01
3. [Evidence classification](../docs/v0.4/context.md#part-03) — requires 01
4. [Correct bundle export](../docs/v0.4/context.md#part-04) — requires 03
5. [Statistical validity](../docs/v0.4/context.md#part-05) — requires 01
6. [Approved runtime registry](../docs/v0.4/context.md#part-06) — requires 02, 03
7. [Trained Qwen reference](../docs/v0.4/context.md#part-07) — requires 06
8. [Device selection and budgets](../docs/v0.4/context.md#part-08) — requires 06, 07
9. [Durable diagnostic execution](../docs/v0.4/context.md#part-09) — requires 03, 05, 08
10. [Frozen diagnostic plans](../docs/v0.4/context.md#part-10) — requires 04, 09
11. [Architecture and tokens](../docs/v0.4/context.md#part-11) — requires 06, 10
12. [Layer and residual inspection](../docs/v0.4/context.md#part-12) — requires 11
13. [Prediction evolution](../docs/v0.4/context.md#part-13) — requires 10, 12
14. [Attention and MLP inspection](../docs/v0.4/context.md#part-14) — requires 08, 12
15. [Heatmap to follow-up](../docs/v0.4/context.md#part-15) — requires 05, 11, 12, 13, 14
16. [Dataset and template workflow](../docs/v0.4/context.md#part-16) — requires 10, 15
17. [Controlled validation](../docs/v0.4/context.md#part-17) — requires 05, 15, 16
18. [Live benchmark collectors](../docs/v0.4/context.md#part-18) — requires 02, 13, 17
19. [Findings and linked replay](../docs/v0.4/context.md#part-19) — requires 04, 17, 18
20. [Release investigation](../docs/v0.4/context.md#part-20) — requires 19

## Decisions and consequences

| Decision | Reason | Risk and mitigation |
|---|---|---|
| Correct evidence and statistics first | Existing tests allow a false supported classification | Keep previous decisions readable and require reassessment before reuse |
| Extend investigation plans and the current queue | Reviewers need a stable chain from cell to finding | Version new plans and test byte-compatible legacy reads |
| Retain native Transformers hooks and isolated workers | GPT-2 works locally and the adapter supports multiple architectures | Reject unsupported sites and pin actual trained references before advertising support |
| Use CPU as reference | The available project environment is CPU-only | Bound grids and store timings. Qualify CUDA separately |
| Use stage-specific evidence | Location selection can inflate apparent effects | Freeze a separate validation plan and prohibit group overlap |
| Separate human pilot and engineering status | Human availability can vary | Prepare [pilot materials](../docs/v0.3/pilot-kit.md) now and record dated decisions later |

## Change management

One reviewable behavior per change. Keep existing clients on their current contract until the new client is usable. Add compatibility tests before switching routes. Keep the legacy reader and immutable evidence throughout rollback. Record the release candidate SHA and profile at every gate. Re-run affected cases after any fix. The [release matrix](../docs/v0.4/acceptance-tests.md) determines readiness.

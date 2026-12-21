# GPT-2 Reference Evidence — Forensic Audit

**Evidence Directory:** `C:\Evals\gpt2-controlled-derivative-review\reference-evidence\`  
**Inspection Mode:** Read-only (`verify_reference.py` opens SQLite with `?mode=ro`; no files modified).

---

## 1. Observed File Hashes (SHA-256)

| File | Observed SHA-256 |
|---|---|
| `review-request.json` | `DB3846619AE0A2F581820572F82863801CD6F674FB938E50D334572E1521F530` |
| `reference-review-evidence.zip` | `8C005BEAE79DBB1699C28338A8A5257AF72DE54C2B9896C84E36DE44C16CB706` |
| `local-review-ledger.sqlite` | `9E78428BE8E35D90AAF855982121DFBD1E29B0938BBD649BC662F51E4CD8C714` |
| `reference-summary.json` | `37B85095E1EAD7D16835A4D911D1A15C8556C34308CA765C6B9003E3FBE12101` |

---

## 2. Read-Only Verifier Output (`verify_reference.py`)

Executed `python verify_reference.py` in `C:\Evals\gpt2-controlled-derivative-review\reference-evidence\`:

```json
{
  "access_timestamp_order_verified": true,
  "archive": "reference-review-evidence.zip",
  "bundle_digest": "sha256:8c005beae79dbb1699c28338a8a5257af72de54c2b9896c84e36de44c16cb706",
  "derivative_executions": 0,
  "group_count": 10,
  "independent_review_pending": true,
  "ledger_runs": 2,
  "manifest_digest": "sha256:43a558c87749fd2c794443b564eb0e6e51fee8a2cd3c03f2dac37cf203cc914c",
  "maximum_repeat_arm_delta_nats": 0.0,
  "maximum_sham_delta_nats": 0.0,
  "reference_mean_effect_nats": 6.20556869506836,
  "review_freeze": "sha256:a41918e8b48495e85c038de6867250b19dbc5e58f9d88989c0f1941e32fb29a6",
  "total_arm_measurements": 160
}
```

---

## 3. Forensic Assessment of Findings & Guarantees

1. **Model & Revision:** Pinned GPT-2 revision `607a30d783dfa663caf39e06633721c8d4cfcd7e` (`reference_checkpoint_digest: sha256:9321c937799136247822fc8b34aec4708d6432eb3a997e7a805ed32426f7b742`), executed on `cpu` in `float32`. Candidate derivative artifact: `sha256:6c727db86fede67b5f91c1e8174c01a435f75c32e3efd380190fa71c216795d1` (`derivative_executions: 0`).
2. **Dataset & Groups:** 10 validation groups (`australia-afghanistan` through `ukraine-turkey`), 30 identity keys total (3 per group), `dataset_digest: 57c7e2fa13b7bb5c4c82ee20274831ae06a51a017918a33ddbc7767bc08cbc0f`.
3. **Measurements:** 80 arm measurements per run × 2 runs (`de2537a4-720a-41a7-8252-69b7a4bcd681` and local repeat `f8c460ff-1c4f-49fb-9ffb-e7225974e86f`) = 160 measurements. Mean patch-minus-matched-control effect: `6.20556869506836 nats`. Max repeat delta: `0.0 nats`. Max sham delta: `0.0 nats`.
4. **Integrity vs. Trustworthiness:**
   - **Cryptographic Integrity:** Internal SHA-256 hashes of `reference-review-evidence.zip` and `manifest.json` match `reference-summary.json`.
   - **Signatures & Provenance:** **Unsigned.** `independent_review` is `null` and `detached_source_signature` is `null` (`verify_reference.py:52-53`). Both runs have open submitter fields (`independent-review-brief.md`).
   - **Ledger Authority:** `local-review-ledger.sqlite` is a local experiment SQLite file bundled with the handoff, **not** an authoritative control-plane datastore.
   - **Governance Sufficiency:** **Insufficient to authorize a derivative evaluation.** All 8 `pending_authoritative_records` fields in `review-request.json` are `null`.

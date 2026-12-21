# Authenticated GPT‑2 capital reference

The experiment uses the ten ordered groups in `plan.review.json` under freeze `sha256:a41918e8b48495e85c038de6867250b19dbc5e58f9d88989c0f1941e32fb29a6`. The collection path scores only `openai-community/gpt2` at revision `607a30d783dfa663caf39e06633721c8d4cfcd7e`. It reuses the paired worker’s arm implementation to retain `clean`, `changed`, `patched`, `clean_sham`, `changed_sham`, `matched_control`, `reverse`, and `half_strength` for each planned cell. Both shams must pass the frozen absolute tolerance of 0.001 nats. The worker’s durable investigation lease identifies the executing attempt and records access before model inference.

The canonical plan retains the original development run ID, selected cell and artifact digest. The application rehashes the original local development search and reconstructs the selected cell identity. Findings identify its origin as `retained_local_development_search`. Each exported archive carries the original bytes and a signed provenance record. Authenticated submitter IDs and worker receipts belong to the newly collected reference and rerun.

## Operator configuration

- Set `EVALS_GPT2_CAPITAL_FREEZE_DIR` to the retained freeze directory. Keep the original `review-freeze.json`, `plan.review.json`, `development-search.json`, `checkpoint-registry.review.json`, `matched-controls.review.json`, and the ten frozen `controls.review` donor files. The server checks their byte digests against the pinned freeze.
- Set `EVALS_GPT2_CAPITAL_REFERENCE_TENANT` and `EVALS_GPT2_CAPITAL_REFERENCE_PROJECT` to the real authorized UUIDs in both the API and external worker. Approve the pinned GPT‑2 reference in `EVALS_MODEL_REGISTRY_PATH` as `gpt2-reference` for that tenant, with `intervention` and `observe`, `instrument`, and `intervene` rights. Stage the exact checkpoint bytes and frozen runtime through the normal offline checkpoint cache.
- Keep the frozen registry entry’s model, revisions, files, rights, resource caps, and device. The tenant and family IDs can change to bind the authorized deployment. EVALS verifies the live registration fingerprint and recomputes the original runtime fingerprint with the archived registration, preserving the canonical plan and its digest.
- For export, an authorized source operator configures `EVALS_CAPITAL_SOURCE_SIGNING_KEYS_FILE` in the API process as a JSON map keyed by tenant UUID with `key_id` and a raw Ed25519 `private_key` encoded as 64 lowercase hex digits. The separate `EVALS_CAPITAL_SOURCE_TRUST_FILE` holds the tenant’s approved public keys and revocations. Use a source operator account distinct from the finding author and independent reviewer. The contract approver must also be separate from the source author and reviewer.
- Run the API with `EVALS_INVESTIGATION_WORKER=external` and the normal investigation worker against the same authenticated control-plane and artifact stores. The reference workflow needs no paired verification executor or candidate registration.

## Authenticated requests

Use the real Bearer token for the actor indicated at each step and a stable `Idempotency-Key` on POST requests. The author and reviewer should each check their actor and tenant with `GET /session`.

| Actor | Request | Body or result |
| --- | --- | --- |
| Author | `POST /investigations` | `{"target_id":"gpt2-reference","project_id":"<authorized UUID>","question":"Does the frozen GPT-2 MLP attenuation reduce the matched capital margin?"}` |
| Author | `POST /investigations/{id}/capital-reference/plans` | Empty body. Returns the persisted exact plan and its version. |
| Author | `POST /investigations/{id}/capital-reference/runs` | `{"plan_version":<returned version>}`. Poll the returned `status_url`. |
| Author | `POST /findings` | Create a supported white-box mechanism finding with the returned run and its retained `diagnostic.cells` cell IDs and artifact digests. |
| Reviewer | `POST /findings/{id}/revisions/{rev}/reruns` | `{"run_id":"<author reference run UUID>"}`. Poll the returned `status_url`. |
| Reviewer | `POST /findings/{id}/revisions/{rev}/reviews` | `{"disposition":"agree","rationale":"<independent assessment>","expires_at":"<future UTC timestamp>"}`. The server compares the retained arms and derives the linked rerun ID. |
| Independent source operator | `GET /v1/findings/{id}/revisions/{rev}/capital-source` | Returns an outer ZIP containing `bundle.zip` and detached `signature.json`. The `X-Source-Manifest-Digest` header identifies the signed manifest. |

The operator can extract the two files into `EVALS_CAPITAL_SOURCE_DIR/<tenant>/<project>/<finding>/<revision>/<review>/`. The existing contract compiler independently verifies the signed package, current agreement, and evidence expiry. The export itself leaves contract and subscription state untouched. Derivative scoring requires the separate contract activation, subscription, reservation, and execution path.

## Checks

`backend/tests/test_gpt2_capital_reference.py` exercises the authenticated workflow with separate test actors, stubbed inference, and disposable keys and stores. Set `EVALS_TEST_GPT2_FREEZE_DIR` to the retained exact input directory if it is outside the default workspace location, then run `python -m pytest backend/tests/test_gpt2_capital_reference.py`.

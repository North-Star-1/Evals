# Database Migrations — Durable Governance & Reservation Schema

Additive, non-destructive migrations (`CREATE TABLE IF NOT EXISTS` + backward-compatible `ALTER TABLE` guards):

1. `trusted_signing_keys(tenant_id, key_id, purpose, public_key_pem, status, created_at, revoked_at)` — External trust root index.
2. `mechanistic_contracts(id, tenant_id, version, status, source_manifest_digest, contract_digest, created_by, approved_by, approval_signature_json, data_json, created_at)` — Immutable contract revisions.
3. `verification_subscriptions(id, tenant_id, subscriber_id, contract_id, contract_digest, model_family, max_runs, used_runs, status, expires_at, revoked_at)` — Entitlement & quota tracking.
4. `verification_runs(run_id, tenant_id, subscription_id, registration_event_id, dataset_digest, status, created_at)` — Queued/executed derivative runs.
5. `verification_reservations(run_id, tenant_id, subscription_id, group_id, cell_id, dataset_digest, reserved_at, first_access_at, completed_at, status, PRIMARY KEY(run_id, group_id), UNIQUE(subscription_id, group_id, cell_id))` — Atomic holdout allocation & double-consumption guard.
6. `release_decisions(id, tenant_id, campaign_id, status, data_json, created_at)` & `campaign_state(...)` — Durable persistence across API/worker restarts.

**Rollback:** All tables are additive; rolling back leaves existing `projects`, `candidates`, `contracts`, `investigations`, and `finding_revisions` intact.

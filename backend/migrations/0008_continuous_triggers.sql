CREATE TABLE IF NOT EXISTS verification_subscription_revisions (
    tenant_id TEXT NOT NULL,
    subscription_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, subscription_id, revision),
    FOREIGN KEY (tenant_id, subscription_id) REFERENCES verification_subscriptions (tenant_id, id)
);
CREATE TABLE IF NOT EXISTS verification_schedule_cursors (
    tenant_id TEXT NOT NULL,
    subscription_id TEXT NOT NULL,
    next_due_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, subscription_id),
    FOREIGN KEY (tenant_id, subscription_id) REFERENCES verification_subscriptions (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS verification_schedule_due ON verification_schedule_cursors(next_due_at);
CREATE TABLE IF NOT EXISTS verification_trigger_events (
    tenant_id TEXT NOT NULL,
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    identity_key TEXT NOT NULL,
    subscription_id TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, kind, identity_key),
    FOREIGN KEY (tenant_id, subscription_id) REFERENCES verification_subscriptions (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS verification_trigger_events_pending ON verification_trigger_events(status, created_at, id);
CREATE INDEX IF NOT EXISTS verification_trigger_events_subscription ON verification_trigger_events(tenant_id, subscription_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS verification_registration_run_unique
    ON verification_runs(tenant_id, event_id, subscription_id) WHERE trigger_event_id IS NULL;
CREATE INDEX IF NOT EXISTS verification_run_trigger ON verification_runs(tenant_id, trigger_event_id);

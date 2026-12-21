CREATE TABLE IF NOT EXISTS capability_proofs (
    tenant_id TEXT NOT NULL,
    id TEXT NOT NULL,
    model_version_id TEXT NOT NULL,
    registration_event_id TEXT NOT NULL,
    operation TEXT NOT NULL CHECK (operation IN ('behavioral', 'capture', 'intervention')),
    data_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, registration_event_id, operation),
    FOREIGN KEY (tenant_id, model_version_id) REFERENCES model_versions (tenant_id, id),
    FOREIGN KEY (tenant_id, registration_event_id) REFERENCES verification_outbox (tenant_id, id)
);

CREATE INDEX IF NOT EXISTS idx_capability_proofs_version
    ON capability_proofs (tenant_id, model_version_id, operation);

CREATE TABLE IF NOT EXISTS capability_probes_in_progress (
    tenant_id TEXT NOT NULL,
    registration_event_id TEXT NOT NULL,
    PRIMARY KEY (tenant_id, registration_event_id),
    FOREIGN KEY (tenant_id, registration_event_id) REFERENCES verification_outbox (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS verification_worker_receipts (
    tenant_id TEXT NOT NULL,
    id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, run_id) REFERENCES verification_runs (tenant_id, id)
);

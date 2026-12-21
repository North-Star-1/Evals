CREATE TABLE IF NOT EXISTS checkpoint_comparisons (
    tenant_id TEXT NOT NULL,
    id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'inconclusive', 'failed', 'interrupted')),
    submitted_at TEXT NOT NULL,
    attempt_id TEXT,
    lease_expires_at TEXT,
    request_json TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (project_id) REFERENCES projects (id)
);

CREATE INDEX IF NOT EXISTS idx_checkpoint_comparisons_queue
    ON checkpoint_comparisons (status, submitted_at, id);

CREATE INDEX IF NOT EXISTS idx_checkpoint_comparisons_expiry
    ON checkpoint_comparisons (status, lease_expires_at);

CREATE TABLE IF NOT EXISTS checkpoint_comparison_results (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, run_id, ordinal),
    FOREIGN KEY (tenant_id, run_id) REFERENCES checkpoint_comparisons (tenant_id, id)
);

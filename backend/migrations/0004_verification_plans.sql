CREATE TABLE IF NOT EXISTS verification_plans (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, run_id),
    FOREIGN KEY (tenant_id, run_id) REFERENCES verification_runs (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS verification_children (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('reference', 'reference_repeat', 'candidate')),
    group_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'rejected')),
    worker_receipt_id TEXT,
    data_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, run_id, role, group_id),
    UNIQUE (tenant_id, run_id, ordinal),
    FOREIGN KEY (tenant_id, run_id) REFERENCES verification_plans (tenant_id, run_id),
    FOREIGN KEY (tenant_id, worker_receipt_id) REFERENCES verification_worker_receipts (tenant_id, id)
);

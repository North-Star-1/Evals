CREATE TABLE IF NOT EXISTS verification_attempts (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('running', 'superseded', 'interrupted', 'cancelled', 'failed', 'succeeded')),
    mode TEXT NOT NULL CHECK (mode IN ('cells', 'opaque')),
    started_at TEXT NOT NULL,
    lease_expires_at TEXT NOT NULL,
    retry_at TEXT,
    finished_at TEXT,
    reason TEXT,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, run_id, ordinal),
    UNIQUE (tenant_id, run_id, id),
    FOREIGN KEY (tenant_id, run_id) REFERENCES verification_runs (tenant_id, id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_verification_attempt_owner
    ON verification_attempts (tenant_id, run_id) WHERE state='running';

CREATE INDEX IF NOT EXISTS idx_verification_attempt_expiry
    ON verification_attempts (state, lease_expires_at);

CREATE TABLE IF NOT EXISTS verification_cells (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    child_id TEXT NOT NULL,
    cell_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    accepted_at TEXT,
    forward_passes INTEGER,
    data_json TEXT,
    PRIMARY KEY (tenant_id, child_id, cell_id),
    FOREIGN KEY (tenant_id, child_id) REFERENCES verification_children (tenant_id, id),
    FOREIGN KEY (tenant_id, run_id, attempt_id) REFERENCES verification_attempts (tenant_id, run_id, id),
    CHECK ((accepted_at IS NULL AND forward_passes IS NULL AND data_json IS NULL) OR
           (accepted_at IS NOT NULL AND forward_passes IN (12, 20) AND data_json IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS idx_verification_cells_run
    ON verification_cells (tenant_id, run_id, child_id);

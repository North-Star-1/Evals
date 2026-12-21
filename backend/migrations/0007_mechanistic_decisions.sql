CREATE TABLE IF NOT EXISTS verification_decisions (
    tenant_id TEXT NOT NULL,
    id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    manifest_digest TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS verification_decisions_project
    ON verification_decisions (tenant_id, project_id, manifest_digest);
CREATE TABLE IF NOT EXISTS verification_decision_publications (
    tenant_id TEXT NOT NULL,
    decision_id TEXT NOT NULL,
    report_digest TEXT NOT NULL,
    published_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, decision_id),
    FOREIGN KEY (tenant_id, decision_id) REFERENCES verification_decisions (tenant_id, id)
);

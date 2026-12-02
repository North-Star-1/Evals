-- EVALS Initial PostgreSQL Schema (Part 1)
-- All core entities are tenant-scoped via tenant_id.
-- Monetary amounts use BIGINT minor units; digests use sha256:<64-hex> format.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Projects
CREATE TABLE IF NOT EXISTS projects (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    name VARCHAR(128) NOT NULL,
    owner_id UUID NOT NULL,
    adapter VARCHAR(64) NOT NULL,
    isolation_policy JSONB NOT NULL,
    credential_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
    fixture_versions JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_projects_tenant_name UNIQUE (tenant_id, name)
);
CREATE INDEX IF NOT EXISTS idx_projects_tenant_id ON projects (tenant_id);

-- 2. Candidate Manifests
CREATE TABLE IF NOT EXISTS candidate_manifests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    project_id UUID NOT NULL REFERENCES projects (id) ON DELETE RESTRICT,
    commit_sha VARCHAR(40) NOT NULL CHECK (commit_sha ~ '^[0-9a-f]{40}$'),
    image_digest VARCHAR(71) NOT NULL CHECK (image_digest ~ '^sha256:[0-9a-f]{64}$'),
    model_revision VARCHAR(128) NOT NULL,
    prompt_hash VARCHAR(71) NOT NULL CHECK (prompt_hash ~ '^sha256:[0-9a-f]{64}$'),
    tool_schema_digest VARCHAR(71) NOT NULL CHECK (tool_schema_digest ~ '^sha256:[0-9a-f]{64}$'),
    config_hash VARCHAR(71) NOT NULL CHECK (config_hash ~ '^sha256:[0-9a-f]{64}$'),
    dependency_hash VARCHAR(71) NOT NULL CHECK (dependency_hash ~ '^sha256:[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_candidate_manifests_tenant_project
    ON candidate_manifests (tenant_id, project_id);

-- 3. Findings (append-only revisions)
CREATE TABLE IF NOT EXISTS findings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    project_id UUID NOT NULL REFERENCES projects (id) ON DELETE RESTRICT,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    access_mode VARCHAR(16) NOT NULL CHECK (access_mode IN ('black_box', 'gray_box', 'white_box')),
    target_version VARCHAR(128) NOT NULL,
    hypothesis TEXT NOT NULL,
    severity VARCHAR(16) NOT NULL CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    evidence_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
    validation_status VARCHAR(32) NOT NULL CHECK (validation_status IN ('draft', 'validated', 'disproven', 'superseded')),
    reviewer_id UUID,
    scope VARCHAR(256) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_findings_tenant_id_rev UNIQUE (tenant_id, id, revision)
);
CREATE INDEX IF NOT EXISTS idx_findings_tenant_project ON findings (tenant_id, project_id);

-- 4. Risk Contracts (immutable once approved)
CREATE TABLE IF NOT EXISTS risk_contracts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    project_id UUID NOT NULL REFERENCES projects (id) ON DELETE RESTRICT,
    contract_slug VARCHAR(128) NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    status VARCHAR(16) NOT NULL CHECK (status IN ('draft', 'review', 'active', 'retired')),
    source_type VARCHAR(32) NOT NULL CHECK (source_type IN ('finding', 'incident', 'manual_policy')),
    finding_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
    incident_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
    fixture_ref VARCHAR(128) NOT NULL,
    fixture_digest VARCHAR(71) NOT NULL CHECK (fixture_digest ~ '^sha256:[0-9a-f]{64}$'),
    scenario VARCHAR(256) NOT NULL,
    fault_schedule JSONB NOT NULL DEFAULT '[]'::jsonb,
    invariants JSONB NOT NULL DEFAULT '[]'::jsonb,
    sampling JSONB NOT NULL,
    release_policy JSONB NOT NULL,
    approval JSONB,
    contract_digest VARCHAR(71) NOT NULL CHECK (contract_digest ~ '^sha256:[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_risk_contracts_tenant_slug_ver UNIQUE (tenant_id, contract_slug, version)
);
CREATE INDEX IF NOT EXISTS idx_risk_contracts_tenant_project ON risk_contracts (tenant_id, project_id);

-- 5. Campaigns
CREATE TABLE IF NOT EXISTS campaigns (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    project_id UUID NOT NULL REFERENCES projects (id) ON DELETE RESTRICT,
    candidate_manifest_id UUID NOT NULL REFERENCES candidate_manifests (id) ON DELETE RESTRICT,
    manifest_digest VARCHAR(71) NOT NULL CHECK (manifest_digest ~ '^sha256:[0-9a-f]{64}$'),
    contract_id UUID NOT NULL REFERENCES risk_contracts (id) ON DELETE RESTRICT,
    contract_digest VARCHAR(71) NOT NULL CHECK (contract_digest ~ '^sha256:[0-9a-f]{64}$'),
    baseline_manifest_id UUID REFERENCES candidate_manifests (id) ON DELETE RESTRICT,
    status VARCHAR(24) NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'cancelled', 'failed')),
    planned_trials INTEGER NOT NULL CHECK (planned_trials >= 1),
    completed_trials INTEGER NOT NULL DEFAULT 0 CHECK (completed_trials >= 0),
    invalid_trials INTEGER NOT NULL DEFAULT 0 CHECK (invalid_trials >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_campaigns_tenant_project ON campaigns (tenant_id, project_id);

-- 6. Trials
CREATE TABLE IF NOT EXISTS trials (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    campaign_id UUID NOT NULL REFERENCES campaigns (id) ON DELETE CASCADE,
    stratum VARCHAR(64) NOT NULL DEFAULT 'default',
    seed BIGINT NOT NULL,
    job_status VARCHAR(24) NOT NULL CHECK (job_status IN ('queued', 'leased', 'running', 'completed', 'lost', 'timed_out', 'cancelled')),
    fault_applied BOOLEAN NOT NULL DEFAULT FALSE,
    result VARCHAR(16) NOT NULL CHECK (result IN ('pass', 'fail', 'invalid', 'pending')),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_trials_tenant_campaign ON trials (tenant_id, campaign_id);

-- 7. Evidence
CREATE TABLE IF NOT EXISTS evidence (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    trial_id UUID NOT NULL REFERENCES trials (id) ON DELETE CASCADE,
    trace_ref TEXT NOT NULL,
    initial_state_hash VARCHAR(71) NOT NULL CHECK (initial_state_hash ~ '^sha256:[0-9a-f]{64}$'),
    final_state_hash VARCHAR(71) NOT NULL CHECK (final_state_hash ~ '^sha256:[0-9a-f]{64}$'),
    ledger_entries JSONB NOT NULL DEFAULT '[]'::jsonb,
    verification_passed BOOLEAN NOT NULL,
    artifact_digest VARCHAR(71) NOT NULL CHECK (artifact_digest ~ '^sha256:[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_evidence_tenant_trial ON evidence (tenant_id, trial_id);

-- 8. Release Decisions
CREATE TABLE IF NOT EXISTS release_decisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL,
    campaign_id UUID NOT NULL REFERENCES campaigns (id) ON DELETE RESTRICT,
    manifest_digest VARCHAR(71) NOT NULL CHECK (manifest_digest ~ '^sha256:[0-9a-f]{64}$'),
    policy_hash VARCHAR(71) NOT NULL CHECK (policy_hash ~ '^sha256:[0-9a-f]{64}$'),
    coverage JSONB NOT NULL,
    counts_and_bounds JSONB NOT NULL,
    status VARCHAR(24) NOT NULL CHECK (status IN ('PASS', 'BLOCK', 'INSUFFICIENT EVIDENCE')),
    reason TEXT NOT NULL,
    signer VARCHAR(128) NOT NULL,
    signature TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    exception_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_release_decisions_tenant_campaign
    ON release_decisions (tenant_id, campaign_id);

-- 9. Idempotency Keys (tenant-scoped mutation deduplication)
CREATE TABLE IF NOT EXISTS idempotency_keys (
    tenant_id UUID NOT NULL,
    idempotency_key VARCHAR(128) NOT NULL,
    request_hash VARCHAR(71) NOT NULL CHECK (request_hash ~ '^sha256:[0-9a-f]{64}$'),
    status_code INTEGER NOT NULL,
    response_body JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_idempotency_keys_created_at ON idempotency_keys (created_at);

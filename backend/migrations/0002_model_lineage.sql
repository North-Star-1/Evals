CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_scope ON projects (tenant_id, id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_model_versions_scope ON model_versions (tenant_id, project_id, id);

CREATE TABLE IF NOT EXISTS model_families (
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    PRIMARY KEY (tenant_id, project_id, id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES projects (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS version_edges (
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    child_id TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    parent_id TEXT NOT NULL CHECK (child_id <> parent_id),
    relationship TEXT NOT NULL CHECK (relationship IN ('derived_from', 'alias_of')),
    PRIMARY KEY (tenant_id, project_id, child_id, position),
    UNIQUE (tenant_id, project_id, child_id, parent_id),
    FOREIGN KEY (tenant_id, project_id, child_id) REFERENCES model_versions (tenant_id, project_id, id),
    FOREIGN KEY (tenant_id, project_id, parent_id) REFERENCES model_versions (tenant_id, project_id, id)
);

INSERT INTO model_families (tenant_id, project_id, id)
SELECT DISTINCT tenant_id, project_id, json_extract(data_json, '$.family_id')
FROM model_versions
WHERE json_extract(data_json, '$.family_id') IS NOT NULL
ON CONFLICT (tenant_id, project_id, id) DO NOTHING;

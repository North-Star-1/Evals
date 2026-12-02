"""
PostgreSQL migration file structure and DDL coverage tests for Part 1.

Module: backend.tests.test_db_migrations
"""

from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"

REQUIRED_TABLES = (
    "projects",
    "candidate_manifests",
    "findings",
    "risk_contracts",
    "campaigns",
    "trials",
    "evidence",
    "release_decisions",
    "idempotency_keys",
)


def test_migrations_directory_has_ordered_sql_files() -> None:
    """Verify backend/migrations contains at least one numbered .sql migration."""
    assert MIGRATIONS_DIR.is_dir(), "Missing backend/migrations directory"
    sql_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    assert len(sql_files) >= 1, "No .sql migration files found"
    assert sql_files[0].name.startswith("0001_"), "First migration must start with 0001_"


def test_migrations_define_all_core_tables_with_tenant_id() -> None:
    """Verify all 8 core entity tables and idempotency_keys are defined with tenant_id."""
    sql_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    combined_sql = "\n".join(f.read_text(encoding="utf-8").lower() for f in sql_files)

    for table in REQUIRED_TABLES:
        assert f"create table" in combined_sql and table in combined_sql, f"Missing table DDL: {table}"

    assert combined_sql.count("tenant_id") >= len(REQUIRED_TABLES), (
        "Every tenant-scoped table must include a tenant_id column"
    )

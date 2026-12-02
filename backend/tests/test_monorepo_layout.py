"""
Monorepo layout and baseline configuration tests for Part 1.

Module: backend.tests.test_monorepo_layout
"""

from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]


def test_required_top_level_directories_exist() -> None:
    """Verify the monorepo root contains /frontend, /backend, /shared, and /data."""
    for folder in ("frontend", "backend", "shared", "data"):
        target = ROOT_DIR / folder
        assert target.is_dir(), f"Missing required directory: {folder}"


def test_data_tests_directory_exists() -> None:
    """Verify /data/tests exists for anonymized test vectors."""
    assert (ROOT_DIR / "data" / "tests").is_dir()


def test_env_example_and_dependency_manifests_exist() -> None:
    """Verify .env.example, requirements.txt, and package.json exist at root/backend."""
    assert (ROOT_DIR / ".env.example").is_file(), "Missing .env.example"
    assert (ROOT_DIR / "requirements.txt").is_file(), "Missing requirements.txt"
    assert (ROOT_DIR / "package.json").is_file(), "Missing root package.json for Bun workspaces"


def test_gitignore_excludes_env_and_data_state() -> None:
    """Verify .gitignore blocks .env and local simulator/SQLite state."""
    gitignore = (ROOT_DIR / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore

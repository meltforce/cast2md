"""scripts/check_migrations.py: what it lets through and what it stops."""

import importlib.util
from pathlib import Path

import pytest

_path = Path(__file__).resolve().parent.parent / "scripts" / "check_migrations.py"
_spec = importlib.util.spec_from_file_location("check_migrations", _path)
check_migrations = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_migrations)

BASE = [{"version": 11, "sql": ["ALTER TABLE a ADD COLUMN b TEXT"]}]
SCHEMA = ["CREATE TABLE IF NOT EXISTS a (id SERIAL)"]


def check(*sql: str, version: int = 12, base=BASE, schema=SCHEMA) -> list[str]:
    return check_migrations.check(base, [*base, {"version": version, "sql": list(sql)}], schema)


@pytest.mark.parametrize(
    "sql",
    [
        "ALTER TABLE a ADD COLUMN IF NOT EXISTS c TEXT",
        "ALTER TABLE a ADD COLUMN c INTEGER NOT NULL DEFAULT 0",
        "CREATE TABLE IF NOT EXISTS t (id SERIAL PRIMARY KEY, name TEXT NOT NULL)",
        "UPDATE a SET b = 'x' -- no DROP here",
    ],
)
def test_additive_migration_passes(sql):
    assert check(sql) == []


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE a",
        "ALTER TABLE a DROP COLUMN b",
        "TRUNCATE a",
        "DELETE FROM a",
        "ALTER TABLE a RENAME COLUMN b TO c",
        "ALTER TABLE a ALTER COLUMN b SET NOT NULL",
        "ALTER TABLE a ALTER COLUMN b TYPE INTEGER",
        "ALTER TABLE a ADD COLUMN c TEXT NOT NULL",
    ],
)
def test_migration_the_previous_image_cannot_run_on_is_rejected(sql):
    assert check(sql)


def test_changed_and_removed_migrations_are_rejected():
    assert check_migrations.check(BASE, [{"version": 11, "sql": ["SELECT 1"]}], SCHEMA)
    assert check_migrations.check(BASE, [], SCHEMA)


def test_version_not_above_the_base_is_rejected():
    assert check("SELECT 1", version=10)


def test_schema_statement_that_fails_on_a_second_start_is_rejected():
    assert check("SELECT 1", schema=["CREATE TABLE a (id SERIAL)"])


def test_the_repository_passes():
    root = check_migrations.ROOT
    migrations = check_migrations.literal(
        (root / check_migrations.MIGRATIONS).read_text(), "MIGRATIONS"
    )
    schema = check_migrations.literal(
        (root / check_migrations.SCHEMA).read_text(), "SCHEMA_STATEMENTS"
    )
    assert check_migrations.check(migrations, migrations, schema) == []

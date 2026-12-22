"""What init_db makes of an empty and of an older database.

Each test has a schema of its own in the test database, with pgvector reachable
in `public`, so the tables of the other tests stay out of it.
"""

import os

import psycopg2
import pytest

from cast2md.db import connection
from cast2md.db.migrations import MIGRATIONS
from cast2md.db.schema import get_schema

NEWEST = MIGRATIONS[-1]["version"]


@pytest.fixture
def empty_db(db_conn, monkeypatch):
    """A connection to an empty schema, which init_db uses as well."""
    conn = psycopg2.connect(os.environ["DATABASE_URL"])
    cursor = conn.cursor()
    cursor.execute("DROP SCHEMA IF EXISTS init_test CASCADE")
    cursor.execute("CREATE SCHEMA init_test")
    cursor.execute("SET search_path TO init_test, public")
    conn.commit()

    monkeypatch.setattr(connection, "_get_pg_connection", lambda: conn)
    monkeypatch.setattr(connection, "_return_pg_connection", lambda conn: None)
    yield conn

    conn.rollback()
    cursor.execute("DROP SCHEMA init_test CASCADE")
    conn.commit()
    conn.close()


def query(conn, sql, *params):
    cursor = conn.cursor()
    cursor.execute(sql, params)
    return cursor.fetchall()


def objects(conn):
    return {
        row[0]
        for row in query(
            conn,
            """
            SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'init_test'
            """,
        )
    }


def versions(conn):
    return [row[0] for row in query(conn, "SELECT version FROM schema_version ORDER BY version")]


def test_the_first_start_reaches_the_newest_version(empty_db):
    connection.init_db()

    assert versions(empty_db) == [10, *(m["version"] for m in MIGRATIONS)]
    assert {
        "pod_runs",
        "pod_setup_states",
        "idx_job_queue_episode_type_active",
        "segment_embeddings",
    } <= objects(empty_db)


def test_a_second_start_changes_nothing(empty_db):
    connection.init_db()
    before = objects(empty_db), query(empty_db, "SELECT * FROM schema_version ORDER BY version")

    connection.init_db()

    after = objects(empty_db), query(empty_db, "SELECT * FROM schema_version ORDER BY version")
    assert after == before


def test_an_upgrade_leaves_one_active_job_of_each_kind(empty_db):
    """A database on version 17 may hold duplicates; 18 forbids them."""
    cursor = empty_db.cursor()
    for statement in get_schema():
        cursor.execute(statement)
    cursor.execute("INSERT INTO schema_version (version) VALUES (17)")
    cursor.execute(
        "INSERT INTO feed (id, url, title, created_at, updated_at) VALUES (1, 'u', 't', NOW(), NOW())"
    )
    cursor.execute(
        """
        INSERT INTO episode (id, feed_id, guid, title, audio_url, created_at, updated_at)
        VALUES (1, 1, 'g', 't', 'u', NOW(), NOW())
        """
    )
    for job_id, job_type, status in [
        (1, "transcribe", "queued"),
        (2, "transcribe", "running"),
        (3, "transcribe", "queued"),
        (4, "embed", "queued"),
        (5, "embed", "queued"),
        (6, "download", "completed"),
        (7, "download", "queued"),
    ]:
        cursor.execute(
            """
            INSERT INTO job_queue (id, episode_id, job_type, status, scheduled_at, created_at)
            VALUES (%s, 1, %s, %s, NOW(), NOW())
            """,
            (job_id, job_type, status),
        )
    empty_db.commit()

    connection.init_db()

    assert versions(empty_db)[-1] == NEWEST
    assert query(empty_db, "SELECT id, status FROM job_queue ORDER BY id") == [
        (1, "failed"),
        (2, "running"),
        (3, "failed"),
        (4, "queued"),
        (5, "failed"),
        (6, "completed"),
        (7, "queued"),
    ]


def test_a_table_that_cannot_be_created_ends_the_start(empty_db, monkeypatch):
    monkeypatch.setattr(
        "cast2md.db.schema.get_schema",
        lambda: ["CREATE TABLE IF NOT EXISTS broken (id NO_SUCH_TYPE)"],
    )
    with pytest.raises(psycopg2.Error):
        connection.init_db()


def test_without_pgvector_only_the_embeddings_are_missing(empty_db, monkeypatch):
    statements = [s.replace("vector(384)", "no_such_type") for s in get_schema()]
    monkeypatch.setattr("cast2md.db.schema.get_schema", lambda: statements)

    connection.init_db()

    assert versions(empty_db)[-1] == NEWEST
    assert "job_queue" in objects(empty_db)
    assert "segment_embeddings" not in objects(empty_db)

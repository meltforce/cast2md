"""Embedding jobs for transcripts without embeddings, queued after a start."""

import asyncio
import importlib
import threading

import pytest
from fastapi.testclient import TestClient

from cast2md.db.connection import get_db
from cast2md.db.models import EpisodeStatus, JobStatus, JobType
from cast2md.db.repository import JobRepository
from cast2md.search import embeddings

main = importlib.import_module("cast2md.main")


@pytest.fixture
def episodes(db_conn, episode_repo, sample_feed):
    """Seven episodes with a transcript, and one without. Returns the seven ids."""
    ids = []
    for n in range(8):
        episode = episode_repo.create(
            feed_id=sample_feed.id, guid=str(n), title=str(n), audio_url="https://example.com/a.mp3"
        )
        if n < 7:
            episode_repo.update_transcript_path(episode.id, f"/transcripts/{n}.md")
            ids.append(episode.id)
        episode_repo.update_status(episode.id, EpisodeStatus.COMPLETED)
    return ids


def embed_jobs(job_repo):
    jobs = job_repo.get_all_jobs(job_type=JobType.EMBED)
    return sorted((job.episode_id, job.status) for job in jobs)


@pytest.mark.parametrize("block_size", [1, 3, 7, 500])
def test_every_block_is_reached_and_a_repetition_adds_nothing(job_repo, episodes, block_size):
    assert job_repo.queue_missing_embeddings(block_size) == 7
    assert embed_jobs(job_repo) == [(i, JobStatus.QUEUED) for i in episodes]

    assert job_repo.queue_missing_embeddings(block_size) == 0
    assert len(embed_jobs(job_repo)) == 7


def test_embedded_and_already_queued_episodes_are_left_out(
    db_conn, job_repo, episodes, sample_feed
):
    db_conn.cursor().execute(
        """
        INSERT INTO segment_embeddings (episode_id, feed_id, segment_start, segment_end,
            text_hash, model_name)
        VALUES (%s, %s, 0, 1, 'h', 'm')
        """,
        (episodes[0], sample_feed.id),
    )
    db_conn.commit()
    job_repo.create(episodes[1], JobType.EMBED)
    job_repo.claim_next_job(JobType.EMBED)
    failed = job_repo.create(episodes[2], JobType.EMBED)
    job_repo.mark_failed(failed.id, "boom", retry=False)

    assert job_repo.queue_missing_embeddings(2) == 5
    queued = [i for i, status in embed_jobs(job_repo) if status == JobStatus.QUEUED]
    assert queued == episodes[2:]


def test_two_runs_at_once_queue_each_episode_once(job_repo, episodes):
    barrier = threading.Barrier(2)
    counts = []

    def run():
        with get_db() as conn:
            barrier.wait()
            counts.append(JobRepository(conn).queue_missing_embeddings(2))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(counts) == 7
    assert embed_jobs(job_repo) == [(i, JobStatus.QUEUED) for i in episodes]


def test_vectors_of_an_earlier_transcript_are_renewed_once(
    db_conn, job_repo, episodes, sample_feed
):
    """Left behind when a node transcribed the episode again, before migration 20."""
    cursor = db_conn.cursor()

    def embed(episode_id, start, created_at, text="new ü"):
        cursor.execute(
            """
            INSERT INTO segment_embeddings (episode_id, feed_id, segment_start, segment_end,
                text_hash, model_name, created_at)
            VALUES (%s, %s, %s, %s, %s, 'm', %s)
            """,
            (episode_id, sample_feed.id, start, start + 1, embeddings.text_hash(text), created_at),
        )

    outdated, matching, renewed, unindexed, reworded, *_ = episodes
    for episode_id in (outdated, matching, renewed, reworded):
        cursor.execute(
            """
            INSERT INTO transcript_segments (episode_id, segment_start, segment_end, text)
            VALUES (%s, 0.1, 1.1, 'new ü')
            """,
            (episode_id,),
        )
    embed(outdated, 100, "2026-01-01")
    embed(matching, 0.1, "2026-01-01")
    embed(renewed, 100, "2100-01-01")
    embed(unindexed, 100, "2026-01-01")
    embed(reworded, 0.1, "2026-01-01", "old")
    db_conn.commit()

    assert job_repo.queue_missing_embeddings(2) == 4
    assert [i for i, _ in embed_jobs(job_repo)] == [outdated, *episodes[4:]]


def test_the_endpoint_reports_queued_and_skipped(monkeypatch, job_repo, episodes):
    monkeypatch.setattr(embeddings, "is_embeddings_available", lambda: True)
    job_repo.create(episodes[0], JobType.EMBED)

    body = TestClient(main.app).post("/api/queue/batch/embeddings/backfill").json()

    assert (body["queued"], body["skipped"]) == (6, 1)


def test_the_server_answers_while_the_backfill_runs(db_conn, monkeypatch, tmp_path):
    """The start finishes although the backfill has not."""
    settings = main.get_settings()
    monkeypatch.setattr(settings, "storage_path", tmp_path)
    monkeypatch.setattr(settings, "temp_download_path", tmp_path)
    monkeypatch.setattr(settings, "seed_fixtures", False)
    release, started = threading.Event(), threading.Event()

    def backfill():
        started.set()
        release.wait(10)

    class Workers:
        def start(self): ...

        def stop(self): ...

    monkeypatch.setattr(main, "queue_missing_embeddings", backfill)
    monkeypatch.setattr(main, "setup_signal_handlers", lambda: None)
    monkeypatch.setattr(main, "get_worker_manager", Workers)
    monkeypatch.setattr(main, "start_scheduler", lambda **kwargs: None)
    monkeypatch.setattr(main, "stop_scheduler", lambda: None)
    monkeypatch.setattr(main, "close_pool", lambda: None)

    async def start():
        async with main.lifespan(main.app):
            return started.wait(5) and not release.is_set()

    try:
        assert asyncio.run(asyncio.wait_for(start(), 8))
    finally:
        release.set()


def test_a_failing_backfill_is_logged(monkeypatch, caplog):
    def fail():
        raise RuntimeError("no torch")

    monkeypatch.setattr(embeddings, "is_embeddings_available", fail)
    main.queue_missing_embeddings()
    assert "Embedding backfill failed" in caplog.text

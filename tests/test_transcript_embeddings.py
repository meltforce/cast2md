"""A new transcript replaces the embeddings of the previous one, whoever wrote it."""

import importlib
import struct

import pytest
from fastapi.testclient import TestClient

from cast2md.config.settings import get_settings
from cast2md.db.migrations import MIGRATIONS
from cast2md.db.models import EpisodeStatus, JobStatus, JobType
from cast2md.db.repository import FeedRepository, TranscriberNodeRepository
from cast2md.search import embeddings
from cast2md.search.embeddings import EMBEDDING_DIM
from cast2md.search.parser import parse_transcript_segments
from cast2md.storage.episode_files import store_transcript

OLD = "**[01:40]** An old sentence.\n"
NEW = "**[00:00]** A new sentence.\n"
VECTOR = [1.0] + [0.0] * (EMBEDDING_DIM - 1)


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "storage_path", tmp_path)
    monkeypatch.setattr("cast2md.storage.episode_files.is_embeddings_available", lambda: True)
    monkeypatch.setattr(embeddings, "is_embeddings_available", lambda: True)
    monkeypatch.setattr(
        embeddings, "generate_embedding", lambda text: struct.pack(f"{EMBEDDING_DIM}f", *VECTOR)
    )
    monkeypatch.setattr(
        embeddings,
        "generate_embeddings_batch",
        lambda texts, *args, **kwargs: [VECTOR] * len(texts),
    )


class Node:
    """What the worker of a node sends, without the worker."""

    def __init__(self, client):
        self.client = client

    def post(self, path, **body):
        return self.client.post(
            f"/api/nodes/{path}", headers={"X-Transcriber-Key": "key"}, json=body
        )

    def transcribe(self, job_repo, episode_id, text):
        job_repo.create(episode_id, JobType.TRANSCRIBE)
        job_id = self.post("node/claim").json()["job_id"]
        answer = self.post(f"jobs/{job_id}/complete", transcript_text=text, whisper_model="base")
        assert answer.status_code == 200, answer.text

    def start_embedding(self):
        """Claim a job and return (its id, the vectors of the transcript)."""
        job = self.post("node/claim-embed").json()
        content = self.client.get(
            job["transcript_url"], headers={"X-Transcriber-Key": "key"}
        ).json()["transcript_content"]
        vectors = [
            {"text": s.text, "start": s.start, "end": s.end, "embedding": VECTOR}
            for s in parse_transcript_segments(content)
        ]
        return job["job_id"], vectors

    def finish_embedding(self, job_id, vectors):
        return self.post(f"jobs/{job_id}/complete-embed", embeddings=vectors).status_code


@pytest.fixture
def node(db_conn):
    repo = TranscriberNodeRepository(db_conn)
    repo.delete("node")
    repo.create("node", "Test node", "http://localhost", "key")
    yield Node(TestClient(importlib.import_module("cast2md.main").app))
    repo.delete("node")


def semantic_hits(search_repo):
    results = search_repo.hybrid_search("sentence", mode="semantic").results
    return [(r.segment_start, r.text) for r in results]


def embed_jobs(job_repo):
    return [job.status for job in job_repo.get_all_jobs(job_type=JobType.EMBED)]


def test_a_second_transcript_from_a_node_replaces_the_vectors(
    node, job_repo, search_repo, sample_episode
):
    node.transcribe(job_repo, sample_episode.id, OLD)
    assert node.finish_embedding(*node.start_embedding()) == 200
    assert [start for start, _ in semantic_hits(search_repo)] == [100.0]

    node.transcribe(job_repo, sample_episode.id, NEW)
    assert semantic_hits(search_repo) == []
    assert sorted(embed_jobs(job_repo)) == [JobStatus.COMPLETED, JobStatus.QUEUED]

    assert node.finish_embedding(*node.start_embedding()) == 200
    ((start, text),) = semantic_hits(search_repo)
    assert start == 0.0
    assert "new" in text


def test_vectors_of_the_previous_transcript_that_arrive_late_are_rejected(
    node, job_repo, search_repo, sample_episode
):
    node.transcribe(job_repo, sample_episode.id, OLD)
    late = node.start_embedding()
    node.transcribe(job_repo, sample_episode.id, NEW)

    current = node.start_embedding()
    assert node.finish_embedding(*late) == 404
    assert embed_jobs(job_repo) == [JobStatus.RUNNING]

    assert node.finish_embedding(*current) == 200
    assert [start for start, _ in semantic_hits(search_repo)] == [0.0]


@pytest.mark.parametrize("claimed_meanwhile", [False, True])
def test_the_server_discards_vectors_of_a_transcript_replaced_meanwhile(
    db_conn, monkeypatch, job_repo, search_repo, sample_feed, sample_episode, claimed_meanwhile
):
    """The transcription thread embeds too, so the new job may be running already."""
    from cast2md.worker.manager import WorkerManager

    feed = FeedRepository(db_conn).get_by_id(sample_feed.id)
    worker = WorkerManager.__new__(WorkerManager)
    store_transcript(db_conn, feed, sample_episode, OLD, model="base")
    job = job_repo.claim_next_job(JobType.EMBED)

    def replace_transcript(texts, *args, **kwargs):
        store_transcript(db_conn, feed, sample_episode, NEW, model="base")
        if claimed_meanwhile:
            claimed.append(job_repo.claim_next_job(JobType.EMBED))
        return [VECTOR] * len(texts)

    claimed = []

    with monkeypatch.context() as patch:
        patch.setattr(embeddings, "generate_embeddings_batch", replace_transcript)
        worker._process_embed_job(job.id, sample_episode.id)

    assert search_repo.get_embedding_count() == 0
    expected = JobStatus.RUNNING if claimed_meanwhile else JobStatus.QUEUED
    assert embed_jobs(job_repo) == [expected]

    job = claimed[0] if claimed else job_repo.claim_next_job(JobType.EMBED)
    worker._process_embed_job(job.id, sample_episode.id, job.claimed_at)
    assert search_repo.get_embedding_count() == 1
    assert embed_jobs(job_repo) == [JobStatus.COMPLETED]


def test_the_server_discards_vectors_of_an_earlier_claim(
    db_conn, monkeypatch, job_repo, search_repo, sample_feed, sample_episode
):
    from cast2md.worker.manager import WorkerManager

    feed = FeedRepository(db_conn).get_by_id(sample_feed.id)
    store_transcript(db_conn, feed, sample_episode, NEW, model="base")
    first = job_repo.claim_next_job(JobType.EMBED)

    def reset_and_claim(texts, *args, **kwargs):
        assert job_repo.force_reset(first.id)
        assert job_repo.claim_next_job(JobType.EMBED).id == first.id
        return [VECTOR] * len(texts)

    monkeypatch.setattr(embeddings, "generate_embeddings_batch", reset_and_claim)
    WorkerManager.__new__(WorkerManager)._process_embed_job(
        first.id, sample_episode.id, first.claimed_at
    )

    assert embed_jobs(job_repo) == [JobStatus.RUNNING]
    assert search_repo.get_embedding_count() == 0


@pytest.mark.parametrize("retry", [True, False])
def test_a_failed_embedding_leaves_the_episode_completed(
    node, job_repo, episode_repo, sample_episode, retry
):
    node.transcribe(job_repo, sample_episode.id, NEW)
    job_id, _ = node.start_embedding()

    answer = node.post(f"jobs/{job_id}/fail", error_message="model error", retry=retry)

    assert answer.status_code == 200
    assert embed_jobs(job_repo) == [JobStatus.QUEUED if retry else JobStatus.FAILED]
    episode = episode_repo.get_by_id(sample_episode.id)
    assert episode.status == EpisodeStatus.COMPLETED
    assert episode.error_message is None
    assert not episode.permanent_failure


def test_the_migration_restores_only_episodes_whose_embedding_failed(
    db_conn, episode_repo, sample_episode
):
    (repair,) = next(m for m in MIGRATIONS if m["version"] == 21)["sql"]

    def status_after(error, transcript_path):
        cursor = db_conn.cursor()
        cursor.execute(
            "UPDATE episode SET status = 'failed', error_message = %s, transcript_path = %s"
            " WHERE id = %s",
            (error, transcript_path, sample_episode.id),
        )
        cursor.execute(repair)
        db_conn.commit()
        return episode_repo.get_by_id(sample_episode.id).status

    assert status_after("Failed to generate embeddings", "/t.md") == EpisodeStatus.COMPLETED
    assert status_after("Failed to download transcript", "/t.md") == EpisodeStatus.COMPLETED
    assert status_after("Failed to generate embeddings", None) == EpisodeStatus.FAILED
    assert status_after("Transcription failed: out of memory", "/t.md") == EpisodeStatus.FAILED


@pytest.mark.parametrize("origin", [{"model": "base"}, {"source": "podcast2.0:vtt"}])
def test_every_new_transcript_gets_one_job(db_conn, job_repo, sample_feed, sample_episode, origin):
    feed = FeedRepository(db_conn).get_by_id(sample_feed.id)
    job_repo.create(sample_episode.id, JobType.EMBED)  # by the backfill

    for text in (OLD, NEW):
        store_transcript(db_conn, feed, sample_episode, text, **origin)

    assert embed_jobs(job_repo) == [JobStatus.QUEUED]


def test_a_transcript_is_stored_without_pgvector(db_conn, job_repo, sample_feed, sample_episode):
    feed = FeedRepository(db_conn).get_by_id(sample_feed.id)
    cursor = db_conn.cursor()
    cursor.execute("ALTER TABLE segment_embeddings RENAME TO no_embeddings")
    db_conn.commit()
    try:
        path = store_transcript(db_conn, feed, sample_episode, NEW, model="base")
    finally:
        db_conn.rollback()
        cursor.execute("ALTER TABLE no_embeddings RENAME TO segment_embeddings")
        db_conn.commit()

    assert path.read_text() == NEW
    assert embed_jobs(job_repo) == []

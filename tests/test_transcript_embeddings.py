"""A new transcript replaces the embeddings of the previous one, whoever wrote it."""

import importlib
import struct

import pytest
from fastapi.testclient import TestClient

from cast2md.config.settings import get_settings
from cast2md.db.models import JobStatus, JobType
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

    assert node.finish_embedding(*late) == 403
    assert embed_jobs(job_repo) == [JobStatus.QUEUED]

    assert node.finish_embedding(*node.start_embedding()) == 200
    assert [start for start, _ in semantic_hits(search_repo)] == [0.0]


def test_the_server_discards_vectors_of_a_transcript_replaced_meanwhile(
    db_conn, monkeypatch, job_repo, search_repo, sample_feed, sample_episode
):
    from cast2md.worker.manager import WorkerManager

    feed = FeedRepository(db_conn).get_by_id(sample_feed.id)
    worker = WorkerManager.__new__(WorkerManager)
    store_transcript(db_conn, feed, sample_episode, OLD, model="base")
    job = job_repo.claim_next_job(JobType.EMBED)

    def replace_transcript(texts, *args, **kwargs):
        store_transcript(db_conn, feed, sample_episode, NEW, model="base")
        return [VECTOR] * len(texts)

    with monkeypatch.context() as patch:
        patch.setattr(embeddings, "generate_embeddings_batch", replace_transcript)
        worker._process_embed_job(job.id, sample_episode.id)

    assert search_repo.get_embedding_count() == 0
    assert embed_jobs(job_repo) == [JobStatus.QUEUED]

    job = job_repo.claim_next_job(JobType.EMBED)
    worker._process_embed_job(job.id, sample_episode.id)
    assert search_repo.get_embedding_count() == 1
    assert embed_jobs(job_repo) == [JobStatus.COMPLETED]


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

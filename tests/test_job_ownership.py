"""Who may work on a job, from the claim to the next attempt.

A queued job has no owner. With distributed transcription on, both the server
and the nodes select only jobs without one, so a job that is queued with an
owner is never worked on again.
"""

import importlib
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from cast2md.config.settings import get_settings
from cast2md.db.connection import get_db
from cast2md.db.models import EpisodeStatus, JobStatus, JobType
from cast2md.db.repository import JobRepository, TranscriberNodeRepository
from cast2md.node.config import NodeConfig
from cast2md.node.worker import PrefetchedJob, TranscriberNodeWorker, _claim_header


@pytest.fixture
def client(db_conn):
    return TestClient(importlib.import_module("cast2md.main").app)


@pytest.fixture
def nodes(db_conn, monkeypatch):
    """Two registered nodes; returns their ids. The API key is `key-<id>`."""
    monkeypatch.setattr("cast2md.api.nodes._unnamed_claims", {})
    repo = TranscriberNodeRepository(db_conn)
    ids = ["node-a", "node-b"]
    for node_id in ids:
        repo.delete(node_id)
        repo.create(node_id, f"Test {node_id}", "http://localhost", f"key-{node_id}")
    yield ids
    for node_id in ids:
        repo.delete(node_id)


def claim(client, node_id, endpoint="claim"):
    response = client.post(
        f"/api/nodes/{node_id}/{endpoint}", headers={"X-Transcriber-Key": f"key-{node_id}"}
    )
    assert response.status_code == 200, response.text
    return response.json()


def backdate(db_conn, job_id, column):
    """Move a timestamp of the job three hours into the past."""
    past = (datetime.now() - timedelta(hours=3)).isoformat()
    db_conn.cursor().execute(f"UPDATE job_queue SET {column} = %s WHERE id = %s", (past, job_id))
    db_conn.commit()


def assert_free(job):
    assert job.status == JobStatus.QUEUED
    assert job.assigned_node_id is None
    assert job.claimed_at is None
    assert job.started_at is None


@pytest.mark.parametrize(
    ("endpoint", "job_type"), [("claim", JobType.TRANSCRIBE), ("claim-embed", JobType.EMBED)]
)
def test_one_job_goes_to_one_of_two_nodes(
    client, nodes, job_repo, sample_episode, endpoint, job_type
):
    for _ in range(10):
        job = job_repo.create(sample_episode.id, job_type)
        barrier = threading.Barrier(len(nodes))
        answers = {}

        def poll(node_id, barrier=barrier, answers=answers):
            barrier.wait()
            answers[node_id] = claim(client, node_id, endpoint)["has_job"]

        threads = [threading.Thread(target=poll, args=(node_id,)) for node_id in nodes]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        winners = [node_id for node_id, has_job in answers.items() if has_job]
        claimed = job_repo.get_by_id(job.id)
        assert len(winners) == 1
        assert claimed.assigned_node_id == winners[0]
        assert claimed.attempts == 1
        job_repo.delete(job.id)


def test_a_job_the_server_is_claiming_is_not_given_to_a_node(
    client, nodes, db_conn, job_repo, sample_episode
):
    """Deterministic form of the race: the server holds the row, uncommitted."""
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    answers = []
    poll = threading.Thread(target=lambda: answers.append(claim(client, "node-a")["has_job"]))
    with get_db() as server:
        server.cursor().execute("SELECT id FROM job_queue WHERE id = %s FOR UPDATE", (job.id,))
        poll.start()
        poll.join(timeout=5)  # a claim that waits for the lock is a failure, not a hang
        answered_meanwhile = list(answers)
    poll.join()
    assert answered_meanwhile == [False]
    assert claim(client, "node-a")["job_id"] == job.id


@pytest.mark.parametrize("job_type", list(JobType))
def test_a_restart_requeues_a_job_of_the_server(job_repo, sample_episode, job_type):
    job = job_repo.create(sample_episode.id, job_type)
    job_repo.claim_next_job(job_type)

    assert job_repo.reset_running_jobs() == (1, 0)
    assert_free(job_repo.get_by_id(job.id))


def test_a_restart_leaves_the_job_of_a_node_alone(job_repo, sample_episode):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    job_repo.claim_next_job(JobType.TRANSCRIBE, node_id="node-a", local_only=True)

    assert job_repo.reset_running_jobs() == (0, 0)
    job = job_repo.get_by_id(job.id)
    assert (job.status, job.assigned_node_id) == (JobStatus.RUNNING, "node-a")


def test_a_restart_frees_queued_jobs_that_kept_an_owner(db_conn, job_repo, sample_episode):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    db_conn.cursor().execute(
        "UPDATE job_queue SET assigned_node_id = 'local', claimed_at = NOW() WHERE id = %s",
        (job.id,),
    )
    db_conn.commit()

    job_repo.reset_running_jobs()

    with get_db() as conn:  # committed, not only visible on this connection
        assert_free(JobRepository(conn).get_by_id(job.id))


def test_a_restart_does_not_fail_the_episode_of_an_embedding(
    job_repo, episode_repo, sample_episode
):
    episode_repo.update_status(sample_episode.id, EpisodeStatus.COMPLETED)
    job_repo.create(sample_episode.id, JobType.EMBED, max_attempts=1)
    job_repo.claim_next_job(JobType.EMBED)

    assert job_repo.reset_running_jobs() == (0, 1)
    assert episode_repo.get_by_id(sample_episode.id).status == EpisodeStatus.COMPLETED


def test_a_failed_attempt_waits_and_is_then_open_to_a_node(
    client, nodes, db_conn, job_repo, sample_episode
):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    job_repo.claim_next_job(JobType.TRANSCRIBE)
    job_repo.mark_failed(job.id, "boom")

    assert_free(job_repo.get_by_id(job.id))
    assert claim(client, "node-a")["has_job"] is False  # still backing off

    backdate(db_conn, job.id, "next_retry_at")
    assert claim(client, "node-a")["job_id"] == job.id


def test_the_last_attempt_is_not_repeated(db_conn, job_repo, sample_episode):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE, max_attempts=1)
    job_repo.claim_next_job(JobType.TRANSCRIBE)
    job_repo.mark_failed(job.id, "boom")

    assert job_repo.get_by_id(job.id).status == JobStatus.FAILED
    assert job_repo.claim_next_job(JobType.TRANSCRIBE, local_only=True) is None


def test_retry_opens_the_job_to_every_worker(client, job_repo, sample_episode):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    job_repo.claim_next_job(JobType.TRANSCRIBE)
    job_repo.mark_failed(job.id, "boom", retry=False)

    assert client.post(f"/api/queue/{job.id}/retry").status_code == 200
    assert_free(job_repo.get_by_id(job.id))


def test_reset_stuck_opens_the_job_to_every_worker(client, db_conn, job_repo, sample_episode):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    job_repo.claim_next_job(JobType.TRANSCRIBE)
    backdate(db_conn, job.id, "started_at")

    response = client.post("/api/queue/batch/reset-stuck?threshold_minutes=60")
    assert response.json()["queued"] == 1
    assert_free(job_repo.get_by_id(job.id))


def test_a_terminated_pod_returns_its_jobs(nodes, job_repo, sample_episode):
    from cast2md.services.runpod_service import RunPodService

    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    job_repo.claim_next_job(JobType.TRANSCRIBE, node_id="node-a", local_only=True)

    # The method uses the database only; __init__ would read the pod settings.
    service = RunPodService.__new__(RunPodService)
    assert service._release_node_jobs("Test node-a") == 1
    assert_free(job_repo.get_by_id(job.id))


@pytest.fixture
def conflicting_failures(job_repo, episode_repo, sample_feed, sample_episode):
    """A failure next to an active job, two failures of one episode, and an
    unrelated one. Returns (blocked, repeated, unrelated) job ids."""

    def failure(episode_id):
        job = job_repo.create(episode_id, JobType.TRANSCRIBE)
        job_repo.mark_failed(job.id, "boom", retry=False)
        return job.id

    def episode(name):
        return episode_repo.create(
            feed_id=sample_feed.id, guid=name, title=name, audio_url="https://example.com/a.mp3"
        ).id

    blocked = [failure(sample_episode.id)]
    job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    twice = episode("twice")
    repeated = [failure(twice), failure(twice)]
    return blocked, repeated, [failure(episode("unrelated"))]


def test_retry_failed_skips_conflicts_and_retries_the_rest(client, job_repo, conflicting_failures):
    blocked, repeated, unrelated = conflicting_failures

    response = client.post("/api/queue/batch/retry-failed")

    assert response.status_code == 200, response.text
    assert (response.json()["queued"], response.json()["skipped"]) == (2, 2)
    assert "2 skipped" in response.json()["message"]
    status = {i: job_repo.get_by_id(i).status for i in blocked + repeated + unrelated}
    assert status[blocked[0]] == JobStatus.FAILED
    assert [status[i] for i in repeated] == [JobStatus.FAILED, JobStatus.QUEUED]
    assert_free(job_repo.get_by_id(unrelated[0]))


def test_retry_of_a_job_with_an_active_successor_is_a_conflict(client, conflicting_failures):
    response = client.post(f"/api/queue/{conflicting_failures[0][0]}/retry")
    assert response.status_code == 409
    assert "active job" in response.json()["detail"]


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "storage_path", tmp_path)


def post(client, node_id, path, **body):
    return client.post(
        f"/api/nodes/{path}", headers={"X-Transcriber-Key": f"key-{node_id}"}, json=body
    )


def complete(client, node_id, job_id, text, model="base"):
    return post(
        client,
        node_id,
        f"jobs/{job_id}/complete",
        transcript_text=f"**[00:00]** {text}\n",
        whisper_model=model,
    )


def heartbeat(client, node_id, *job_ids, current=None):
    body = {"current_job_id": current, "claimed_job_ids": list(job_ids)}
    assert post(client, node_id, f"{node_id}/heartbeat", **body).status_code == 200


def test_a_repeated_result_does_not_replace_a_newer_transcript(
    client, nodes, storage, job_repo, episode_repo, search_repo, sample_episode
):
    jobs = []
    for text in ("older", "newer"):
        jobs.append(job_repo.create(sample_episode.id, JobType.TRANSCRIBE).id)
        claim(client, "node-b")
        assert complete(client, "node-b", jobs[-1], text, model=text).status_code == 200

    assert complete(client, "node-b", jobs[0], "older", model="older").status_code == 409

    episode = episode_repo.get_by_id(sample_episode.id)
    assert "newer" in Path(episode.transcript_path).read_text()
    assert episode.transcript_model == "newer"
    assert [s.text for s in search_repo.get_segments(episode.id)] == ["newer"]


def test_a_finished_job_takes_no_further_reports(
    client, nodes, storage, job_repo, episode_repo, sample_episode
):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    claim(client, "node-a")
    complete(client, "node-a", job.id, "text")
    before = job_repo.get_by_id(job.id)

    path = f"jobs/{job.id}"
    assert post(client, "node-a", f"{path}/fail", error_message="late").status_code == 409
    assert post(client, "node-a", f"{path}/progress", progress_percent=5).status_code == 409
    assert post(client, "node-a", f"{path}/release").status_code == 409

    assert job_repo.get_by_id(job.id) == before
    assert episode_repo.get_by_id(sample_episode.id).status == EpisodeStatus.COMPLETED


def test_a_result_that_cannot_be_stored_leaves_the_job_running(
    client, nodes, monkeypatch, job_repo, sample_episode
):
    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("cast2md.storage.episode_files.store_transcript", fail)
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    claim(client, "node-a")

    with pytest.raises(OSError):
        complete(client, "node-a", job.id, "text")

    assert job_repo.get_by_id(job.id).status == JobStatus.RUNNING


def test_a_repeated_embedding_result_is_rejected(
    client, nodes, db_conn, job_repo, search_repo, sample_episode
):
    def embeddings(start):
        return [{"text": "t", "start": start, "end": start + 1, "embedding": [1.0] * 384}]

    job = job_repo.create(sample_episode.id, JobType.EMBED)
    claim(client, "node-a", "claim-embed")
    path = f"jobs/{job.id}/complete-embed"

    assert post(client, "node-a", path, embeddings=embeddings(1)).status_code == 200
    assert post(client, "node-a", path, embeddings=embeddings(2)).status_code == 409

    cursor = db_conn.cursor()
    cursor.execute("SELECT segment_start FROM segment_embeddings")
    assert cursor.fetchall() == [(1.0,)]


@pytest.mark.parametrize("job_type", list(JobType))
def test_the_timeout_of_the_nodes_leaves_local_jobs_alone(
    db_conn, job_repo, sample_episode, job_type
):
    for attempts in (0, 10):
        job = job_repo.create(sample_episode.id, job_type)
        job_repo.claim_next_job(job_type)
        db_conn.cursor().execute("UPDATE job_queue SET attempts = %s", (attempts,))
        backdate(db_conn, job.id, "started_at")

        assert job_repo.reclaim_stale_jobs(timeout_minutes=30) == (0, 0)
        assert job_repo.get_by_id(job.id).assigned_node_id == "local"
        job_repo.delete(job.id)


def test_a_late_local_result_does_not_touch_the_job_of_a_node(
    client, nodes, storage, tmp_path, monkeypatch, job_repo, episode_repo, sample_episode
):
    """Somebody resets the job in the queue page while the server works on it."""
    from cast2md.transcription import service
    from cast2md.worker.manager import WorkerManager

    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x")
    episode_repo.update_audio_path(sample_episode.id, str(audio))
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    job_repo.claim_next_job(JobType.TRANSCRIBE)

    class Service:
        def transcribe(self, path, progress_callback=None):
            job_repo.force_reset(job.id)
            assert claim(client, "node-a")["job_id"] == job.id
            return service.TranscriptResult([service.TranscriptSegment(0, 1, "late")], "en", 1.0)

    monkeypatch.setattr(service, "get_transcription_service", Service)
    WorkerManager.__new__(WorkerManager)._process_transcribe_job(job.id, sample_episode.id)

    current = job_repo.get_by_id(job.id)
    assert (current.status, current.assigned_node_id) == (JobStatus.RUNNING, "node-a")
    assert episode_repo.get_by_id(sample_episode.id).transcript_path is None
    assert complete(client, "node-a", job.id, "text").status_code == 200


def test_a_node_job_without_progress_is_reclaimed_and_its_result_rejected(
    client, nodes, storage, db_conn, job_repo, episode_repo, sample_episode
):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    claim(client, "node-a")
    backdate(db_conn, job.id, "started_at")
    heartbeat(client, "node-a", job.id, current=job.id)

    assert job_repo.reclaim_stale_jobs(timeout_minutes=30) == (1, 0)
    assert complete(client, "node-a", job.id, "late").status_code == 403
    assert claim(client, "node-b")["job_id"] == job.id
    assert complete(client, "node-a", job.id, "late").status_code == 403
    assert episode_repo.get_by_id(sample_episode.id).transcript_path is None


@pytest.mark.parametrize("sign", ["progress", "waiting"])
def test_a_node_job_with_a_sign_of_life_is_kept(
    client, nodes, db_conn, job_repo, sample_episode, sign
):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    claim(client, "node-a")
    backdate(db_conn, job.id, "started_at")
    if sign == "progress":
        post(client, "node-a", f"jobs/{job.id}/progress", progress_percent=50)
    else:
        heartbeat(client, "node-a", job.id, 999, current=999)

    assert job_repo.reclaim_stale_jobs(timeout_minutes=30) == (0, 0)

    backdate(db_conn, job.id, "last_seen_at")
    assert job_repo.reclaim_stale_jobs(timeout_minutes=30) == (1, 0)


def test_a_node_has_at_least_the_length_of_the_episode(
    client, nodes, db_conn, job_repo, sample_episode
):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    claim(client, "node-a")
    backdate(db_conn, job.id, "started_at")  # three hours ago

    for hours, expected in ((4, (0, 0)), (2, (1, 0))):
        db_conn.cursor().execute("UPDATE episode SET duration_seconds = %s", (hours * 3600,))
        db_conn.commit()
        assert job_repo.reclaim_stale_jobs(timeout_minutes=30) == expected


def test_a_heartbeat_from_before_the_claim_does_not_release_the_job(
    client, nodes, job_repo, sample_episode
):
    heartbeat(client, "node-a")
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    claim(client, "node-a")
    heartbeat(client, "node-a")  # composed before the claim, processed after it

    assert not claim(client, "node-b")["has_job"]

    heartbeat(client, "node-a", job.id, current=job.id)
    heartbeat(client, "node-a")
    assert job_repo.get_by_id(job.id).assigned_node_id == "node-a"


def test_a_restarted_node_loses_its_jobs_with_the_second_heartbeat(
    client, nodes, job_repo, sample_episode
):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    claim(client, "node-a")

    heartbeat(client, "node-a")
    heartbeat(client, "node-a")

    assert_free(job_repo.get_by_id(job.id))
    # The same node claims it again: what was missing was the earlier claim
    claim(client, "node-a")
    heartbeat(client, "node-a")
    assert job_repo.get_by_id(job.id).assigned_node_id == "node-a"


def test_heartbeats_leave_embedding_jobs_alone(client, nodes, job_repo, sample_episode):
    job = job_repo.create(sample_episode.id, JobType.EMBED)
    claim(client, "node-a", "claim-embed")

    for _ in range(3):
        heartbeat(client, "node-a")

    assert job_repo.get_by_id(job.id).assigned_node_id == "node-a"


@pytest.mark.parametrize(
    "path, body",
    [
        ("complete", {"transcript_text": "**[00:00]** Late.\n"}),
        ("progress", {"progress_percent": 50}),
        ("fail", {"error_message": "boom"}),
        ("release", None),
    ],
)
def test_a_request_from_an_earlier_claim_of_the_same_node_is_rejected(
    client, nodes, job_repo, sample_episode, path, body
):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    first = claim(client, "node-a")
    assert job_repo.force_reset(job.id)
    second = claim(client, "node-a")
    assert first["job_id"] == second["job_id"]

    def send(claimed):
        headers = {"X-Transcriber-Key": "key-node-a", **_claim_header(claimed)}
        return client.post(f"/api/nodes/jobs/{job.id}/{path}", headers=headers, json=body)

    before = job_repo.get_by_id(job.id)
    assert send(first).status_code == 409
    assert job_repo.get_by_id(job.id) == before
    assert send(second).status_code == 200


def test_the_node_names_the_claim_in_every_request_about_a_job(tmp_path):
    """The worker of a node, with its HTTP client replaced by a recorder."""
    worker = TranscriberNodeWorker(NodeConfig("http://server", "node-a", "key-node-a", "Node"))
    job = {"job_id": 7, "claim": "2026-12-23T10:00:00.123456"}
    sent = []

    def post(url, **kwargs):
        sent.append((url.rsplit("/", 1)[1], kwargs.get("headers")))
        return httpx.Response(200)

    worker._client.close()
    worker._client = SimpleNamespace(post=post)
    worker._report_progress(job, 10)
    worker._complete_job(job, "text")
    worker._fail_job(job, "boom")
    worker._complete_embed_job(job, [])
    worker._current_job_id, worker._current_job = 7, job
    worker._release_current_job()
    worker._prefetch_queue.append(
        PrefetchedJob(job=job, audio_path=tmp_path, temp_dir=tempfile.TemporaryDirectory())
    )
    worker._release_all_prefetched_jobs()

    header = {"X-Job-Claim": job["claim"]}
    paths = ["progress", "complete", "fail", "complete-embed", "release", "release"]
    assert sent == [(path, header) for path in paths]

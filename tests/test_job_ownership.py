"""Who may work on a job, from the claim to the next attempt.

A queued job has no owner. With distributed transcription on, both the server
and the nodes select only jobs without one, so a job that is queued with an
owner is never worked on again.
"""

import importlib
import threading
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cast2md.db.connection import get_db
from cast2md.db.models import EpisodeStatus, JobStatus, JobType
from cast2md.db.repository import JobRepository, TranscriberNodeRepository


@pytest.fixture
def client(db_conn):
    return TestClient(importlib.import_module("cast2md.main").app)


@pytest.fixture
def nodes(db_conn):
    """Two registered nodes; returns their ids. The API key is `key-<id>`."""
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

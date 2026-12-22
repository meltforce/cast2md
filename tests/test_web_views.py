"""What the pages derive from the data: labels, transcripts, search hits, workers."""

import importlib
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from cast2md.db.models import (
    EpisodeStatus,
    Job,
    JobStatus,
    JobType,
    NodeStatus,
    TranscriberNode,
)
from cast2md.web import views
from cast2md.web.status_view import RunningJob, WorkerData, build_workers, build_working_now

NOW = datetime(2026, 12, 22, 12, 0)

TRANSCRIPT = """# A Title

*Language: en (100.0% confidence)*

**[00:00]** **Mara:** Welcome back.

**[00:41]** **Mara:** Still <me>.

**[61:12]** **Jonas:** An hour in.
"""


@pytest.fixture
def client(db_conn):
    return TestClient(importlib.import_module("cast2md.main").app)


# ── Text ──


def test_transcript_names_the_speaker_only_where_it_changes():
    html = views.render_transcript_html(TRANSCRIPT)
    assert html.count("Mara") == 1
    assert html.count("Jonas") == 1
    assert "A Title" not in html
    assert "Still &lt;me&gt;." in html
    assert ">1:01:12</a>" in html


def test_transcript_without_timestamps_is_paragraphs():
    content = "# A Title\n\n*Language: en*\n\nFirst & last.\n\nSecond."
    html = views.render_transcript_html(content)
    assert html == '<p class="cue-text">First &amp; last.</p>\n<p class="cue-text">Second.</p>'
    assert views.count_transcript_words(content) == 4


def test_word_count_leaves_out_header_timestamps_and_speakers():
    assert views.count_transcript_words(TRANSCRIPT) == 7


def test_strip_html_separates_blocks_and_decodes_entities():
    assert views.strip_html("<p>One.</p><p>Q&amp;A <b>two</b>, three</p>") == "One. Q&A two, three"


def test_highlight_marks_whole_words_and_escapes_the_rest():
    assert views.highlight_query("Restored, not unrestored", "restore") == (
        "<mark>Restored</mark>, not unrestored"
    )
    assert views.highlight_query("Q&A <i>", "amp") == "Q&amp;A"


def test_day_label_names_the_year_only_if_it_is_another_one():
    this_year = datetime.now().replace(month=3, day=5)
    assert views.format_day(this_year) == f"{this_year.strftime('%A')} · March 5"
    assert views.format_day(datetime(2019, 3, 5)) == "Tuesday · March 5, 2019"
    assert views.format_day(None) == "Undated"


@pytest.mark.parametrize(
    ("seconds", "expected"), [(41, "0:41"), (3599, "59:59"), (3672, "1:01:12"), (None, "")]
)
def test_clock(seconds, expected):
    assert views.format_clock(seconds) == expected


# ── Workers ──


def make_job(node_id, episode, progress=40, minutes=5):
    job = Job.__new__(Job)
    job.__dict__.update(
        id=1,
        assigned_node_id=node_id,
        progress_percent=progress,
        started_at=NOW - timedelta(minutes=minutes),
    )
    return RunningJob(job=job, episode=episode)


def make_node(node_id, name, status=NodeStatus.BUSY, backend="faster-whisper"):
    return TranscriberNode(
        id=node_id,
        name=name,
        url="",
        api_key="",
        whisper_model="large-v3-turbo",
        whisper_backend=backend,
        status=status,
        last_heartbeat=NOW,
        current_job_id=None,
        priority=10,
        created_at=NOW,
        updated_at=NOW,
    )


QUEUE_STATUS = {"running": True, "distributed_enabled": True, "transcribe_workers_standby": True}


def test_working_now_lists_one_job_per_worker():
    """The second job of a node is one it has prefetched."""
    data = WorkerData(
        running_transcriptions=[
            make_job("n1", "first"),
            make_job("n1", "prefetched"),
            make_job("local", "on the server", progress=5),
        ],
        nodes=[make_node("n1", "mac")],
    )
    entries = [(e["worker"], e["episode"], e["progress"]) for e in build_working_now(data)]
    assert entries == [("mac", "first", 40), ("server", "on the server", 5)]


def test_mlx_progress_is_not_shown():
    """MLX reports none, and 0 % would mislead."""
    data = WorkerData(
        running_transcriptions=[make_job("n1", "x", progress=0)],
        nodes=[make_node("n1", "mac", backend="mlx")],
    )
    assert build_working_now(data)[0]["progress"] is None


def test_workers_states():
    data = WorkerData(
        running_transcriptions=[make_job("n1", "x")],
        running_downloads=[make_job("local", "y")],
        nodes=[make_node("n1", "server"), make_node("n2", "mac", NodeStatus.OFFLINE)],
    )
    workers = [(w["name"], w["state"], w["online"]) for w in build_workers(data, QUEUE_STATUS)]
    # A node may have the name of the server without taking over its state.
    assert workers == [
        ("server", "standby", True),
        ("server", "busy", True),
        ("mac", "offline", False),
        ("downloads", "1 running", True),
    ]


def test_nodes_are_left_out_while_distributed_transcription_is_off():
    data = WorkerData(nodes=[make_node("n1", "mac")])
    workers = build_workers(data, {**QUEUE_STATUS, "running": False, "distributed_enabled": False})
    assert [(w["name"], w["state"]) for w in workers] == [
        ("server", "stopped"),
        ("downloads", "stopped"),
    ]


# ── Pages ──


def test_queue_lists_the_job_and_the_badge_counts_it(client, sample_job):
    html = client.get("/admin/queue").text
    assert "Test Episode 1" in html
    assert f"DELETE /api/queue/{sample_job.id}" in html
    assert 'aria-label="1 open jobs"' in html


def test_queue_shows_the_error_of_a_failed_job(client, job_repo, sample_job):
    job_repo.mark_failed(sample_job.id, "HTTP 404 <gone>", retry=False)
    assert job_repo.get_by_id(sample_job.id).status == JobStatus.FAILED
    html = client.get("/admin/queue").text
    assert "HTTP 404 &lt;gone&gt;" in html
    assert f"POST /api/queue/{sample_job.id}/retry" in html
    assert "open jobs" not in html


def test_transcript_sources_are_counted_for_completed_episodes(
    db_conn, episode_repo, sample_feed, tmp_path
):
    sources = ["podcast2.0:vtt", "podcast2.0:srt", "pocketcasts", None]
    for number, source in enumerate(sources):
        episode = episode_repo.create(
            feed_id=sample_feed.id, guid=f"g{number}", title="t", audio_url="https://x.invalid/a"
        )
        db_conn.cursor().execute(
            "UPDATE episode SET status = 'completed', transcript_source = %s, "
            "transcript_model = %s WHERE id = %s",
            (source, None if source else "base", episode.id),
        )
    episode_repo.create(
        feed_id=sample_feed.id, guid="new", title="t", audio_url="https://x.invalid/a"
    )
    expected = {"publisher": 2, "pocketcasts": 1, "whisper": 1}
    assert episode_repo.count_by_transcript_source() == expected
    assert episode_repo.count_by_transcript_source(sample_feed.id) == expected
    assert episode_repo.count_by_transcript_source(sample_feed.id + 1) == {}


def test_a_failed_episode_shows_its_message(client, episode_repo, sample_episode):
    episode_repo.update_status(sample_episode.id, EpisodeStatus.FAILED, "HTTP 404 for the audio")
    for path in ("/episodes?status=failed", f"/episodes/{sample_episode.id}"):
        assert "HTTP 404 for the audio" in client.get(path).text


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://x.invalid/", "//x.invalid/"])
def test_the_back_link_stays_in_the_app(client, sample_episode, url):
    response = client.get(
        f"/episodes/{sample_episode.id}", params={"back": "episodes", "back_url": url}
    )
    assert f'href="{url}"' not in response.text


def test_reset_takes_effect_without_a_restart(client):
    before = client.get("/api/settings").json()["settings"]["stuck_threshold_minutes"]["value"]
    client.put("/api/settings", json={"settings": {"stuck_threshold_minutes": str(before + 7)}})
    client.delete("/api/settings/stuck_threshold_minutes")
    after = client.get("/api/settings").json()["settings"]["stuck_threshold_minutes"]
    assert (after["value"], after["db_value"]) == (before, None)


def test_runpod_page_lists_the_pods(client, monkeypatch):
    from cast2md.services import runpod_service as module

    service = module.get_runpod_service()
    states = [
        module.PodSetupState("i1", "p1", "pod-one", phase=module.PodSetupPhase.READY),
        module.PodSetupState("i2", None, "pod-two", phase=module.PodSetupPhase.FAILED, error="no"),
    ]
    pods = [
        module.PodInfo("p1", "pod-one", "RUNNING", "A40", None),
        module.PodInfo("p3", "pod-three", "RUNNING", "A40", None),
    ]
    for name, value in {
        "is_available": True,
        "is_enabled": True,
        "can_create_pod": (True, ""),
        "list_pods": pods,
        "get_setup_states": states,
        "get_available_gpus": [],
    }.items():
        monkeypatch.setattr(service, name, lambda value=value: value)
    html = client.get("/admin/runpod").text
    assert html.count("DELETE /api/runpod/pods/p1") == 1
    assert "DELETE /api/runpod/pods/p3" in html
    assert "DELETE /api/runpod/setup-states/i2" in html


@pytest.mark.parametrize("state", [EpisodeStatus.NEW, EpisodeStatus.AUDIO_READY])
def test_an_episode_with_an_open_job_offers_no_second_one(
    client, episode_repo, job_repo, sample_episode, state
):
    episode_repo.update_status(sample_episode.id, state)
    page = f"/feeds/{sample_episode.feed_id}"
    assert "data-episode-action=" in client.get(page).text.split("<template")[0]

    job_repo.create(episode_id=sample_episode.id, job_type=JobType.TRANSCRIBE)
    rows = client.get(page).text.split("<template")[0]
    assert f'data-status="queued" data-queued-from="{state.value}"' in rows
    assert "data-episode-action=" not in rows

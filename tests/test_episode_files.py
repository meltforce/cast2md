"""Files of one feed or episode never touch those of another."""

import importlib
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from cast2md.config.settings import get_settings
from cast2md.download import downloader
from cast2md.storage.episode_files import store_transcript
from cast2md.storage.filesystem import get_audio_path, get_temp_download_path, get_transcript_path

DAY = datetime(2026, 1, 1)
AUDIO = b"ID3" + bytes(64)


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "storage_path", tmp_path / "podcasts")
    monkeypatch.setattr(get_settings(), "temp_download_path", tmp_path / "temp")
    return tmp_path / "podcasts"


@pytest.fixture
def client(db_conn, storage):
    return TestClient(importlib.import_module("cast2md.main").app)


@pytest.fixture
def make_feed(feed_repo):
    def make(title, custom_title=None):
        feed = feed_repo.create(url=f"https://example.com/{title}/{custom_title}", title=title)
        return feed_repo.update(feed.id, custom_title) if custom_title else feed

    return make


@pytest.fixture
def make_episode(episode_repo):
    """An episode with an audio file and a transcript, written the current way."""
    count = 0

    def make(feed, title="One", conn=episode_repo.conn):
        nonlocal count
        count += 1
        episode = episode_repo.create(
            feed_id=feed.id,
            guid=f"guid-{count}",
            title=title,
            audio_url="https://example.com/a.mp3",
            published_at=DAY,
        )
        audio = get_audio_path(feed, episode, episode.audio_url)
        audio.write_bytes(f"audio {episode.id}".encode())
        episode_repo.update_audio_path(episode.id, str(audio))
        store_transcript(conn, feed, episode, f"text {episode.id}", model="base")
        return episode_repo.get_by_id(episode.id)

    return make


@pytest.fixture
def give_old_paths(storage, episode_repo):
    """Put the files of an episode where cast2md stored them before the ids."""

    def move(episode, directory, name="2026-01-01_One"):
        for kind, extension in (("audio", "mp3"), ("transcripts", "md")):
            path = storage / kind / directory / f"{name}.{extension}"
            path.parent.mkdir(parents=True, exist_ok=True)
            if kind == "audio":
                Path(episode.audio_path).rename(path)
                episode_repo.update_audio_path(episode.id, str(path))
            else:
                Path(episode.transcript_path).rename(path)
                episode_repo.update_transcript_path(episode.id, str(path))
        return episode_repo.get_by_id(episode.id)

    return move


def assert_files_intact(episode):
    assert Path(episode.audio_path).read_bytes() == f"audio {episode.id}".encode()
    assert Path(episode.transcript_path).read_text() == f"text {episode.id}"


def trashed(storage):
    return sorted(path.name for path in (storage / "trash").rglob("*") if path.is_file())


@pytest.mark.parametrize(
    ("first", "second"), [("Café", "Cafe"), ("Подкаст", "ポッドキャスト"), ("Same", "Same ")]
)
def test_feeds_whose_titles_sanitise_alike_do_not_share_files(
    client, make_feed, make_episode, episode_repo, first, second
):
    deleted, kept = make_feed(first), make_feed(second)
    make_episode(deleted)
    twins = [make_episode(kept), make_episode(kept)]  # same title, same day

    assert client.patch(f"/api/feeds/{deleted.id}", json={"custom_title": "New"}).is_success
    for episode in twins:
        assert_files_intact(episode_repo.get_by_id(episode.id))

    assert client.delete(f"/api/feeds/{deleted.id}").is_success
    for episode in twins:
        assert_files_intact(episode_repo.get_by_id(episode.id))


def test_deleting_a_feed_leaves_old_files_of_a_feed_in_the_same_directory(
    client, storage, make_feed, make_episode, give_old_paths, episode_repo
):
    deleted, kept = make_feed("Café"), make_feed("Cafe")
    give_old_paths(make_episode(deleted), "Cafe", "2026-01-01_Mine")
    neighbour = give_old_paths(make_episode(kept), "Cafe")

    assert client.delete(f"/api/feeds/{deleted.id}").is_success

    assert_files_intact(neighbour)
    assert trashed(storage) == ["2026-01-01_Mine.md", "2026-01-01_Mine.mp3"]


def test_a_file_two_feeds_share_survives_renaming_and_deleting_one(
    client, storage, make_feed, make_episode, episode_repo
):
    deleted, kept = make_feed("Café"), make_feed("Cafe")
    owner = make_episode(kept)
    sharer = make_episode(deleted)
    episode_repo.update_audio_path(sharer.id, owner.audio_path)
    episode_repo.update_transcript_path(sharer.id, owner.transcript_path)

    assert client.patch(f"/api/feeds/{deleted.id}", json={"custom_title": "New"}).is_success
    assert_files_intact(owner)
    assert Path(episode_repo.get_by_id(sharer.id).transcript_path).read_text() == f"text {owner.id}"

    episode_repo.update_audio_path(sharer.id, owner.audio_path)
    assert client.delete(f"/api/feeds/{deleted.id}").is_success
    assert_files_intact(owner)


def test_deleting_a_feed_with_a_custom_title_takes_the_files_of_both_titles(
    client, storage, make_feed, make_episode, give_old_paths
):
    feed = make_feed("Original", "Custom")
    give_old_paths(make_episode(feed), "Original")
    give_old_paths(make_episode(feed), "Custom")
    make_episode(feed)

    response = client.delete(f"/api/feeds/{feed.id}")

    assert "moved to trash" in response.json()["message"]
    assert len(trashed(storage)) == 6
    left = [path for kind in ("audio", "transcripts") for path in (storage / kind).rglob("*")]
    assert left == []


def test_deleting_a_feed_keeps_the_directory_of_a_title_that_ends_in_its_id(
    client, storage, make_feed, make_episode, give_old_paths
):
    feed = make_feed("Show")
    other = make_feed(f"Show {feed.id}")
    neighbour = give_old_paths(make_episode(other), f"Show_{feed.id}")
    make_episode(feed)

    assert client.delete(f"/api/feeds/{feed.id}").is_success
    assert_files_intact(neighbour)


def test_renaming_a_feed_moves_old_and_new_files(
    client, storage, make_feed, make_episode, give_old_paths, episode_repo
):
    feed = make_feed("Original")
    episodes = [give_old_paths(make_episode(feed), "Original"), make_episode(feed)]

    response = client.patch(f"/api/feeds/{feed.id}", json={"custom_title": "Custom"})

    assert response.json()["display_title"] == "Custom"
    for episode in episodes:
        moved = episode_repo.get_by_id(episode.id)
        assert_files_intact(moved)
        assert Path(moved.audio_path).parent == storage / "audio" / f"Custom__{feed.id}"
    assert [p.name for p in (storage / "audio").iterdir()] == [f"Custom__{feed.id}"]


def test_a_new_transcript_replaces_the_file_at_the_old_path(
    storage, db_conn, make_feed, make_episode, give_old_paths, episode_repo
):
    feed = make_feed("Show")
    episode = give_old_paths(make_episode(feed), "Show")

    path = store_transcript(db_conn, feed, episode, "better", model="large")

    assert not Path(episode.transcript_path).exists()
    assert path == get_transcript_path(feed, episode)
    assert path.read_text() == "better"
    assert episode_repo.get_by_id(episode.id).transcript_path == str(path)


def test_two_downloads_of_the_same_name_use_different_temporary_files(storage):
    assert get_temp_download_path("a.mp3") != get_temp_download_path("a.mp3")


def test_a_download_is_stored_and_recorded(
    db_conn, storage, make_feed, make_episode, episode_repo, monkeypatch
):
    feed = make_feed("Show", "Custom")
    episode = make_episode(feed)
    client_class = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=AUDIO))
    monkeypatch.setattr(
        downloader.httpx, "Client", lambda **kwargs: client_class(transport=transport)
    )
    monkeypatch.setattr(downloader, "refresh_audio_url_from_feed", lambda feed, guid: None)

    path = downloader.download_episode(episode, feed)

    assert path == get_audio_path(feed, episode, episode.audio_url)
    assert path.read_bytes() == AUDIO
    assert episode_repo.get_by_id(episode.id).audio_path == str(path)
    assert list(get_settings().temp_download_path.iterdir()) == []


def test_audio_with_a_readable_transcript_is_deleted(client, make_feed, make_episode, episode_repo):
    episode = make_episode(make_feed("Show"))

    assert client.delete(f"/api/episodes/{episode.id}/audio").status_code == 200
    assert not Path(episode.audio_path).exists()
    assert episode_repo.get_by_id(episode.id).audio_path is None


@pytest.mark.parametrize("damage", ["missing", "empty", "directory", "binary"])
def test_audio_stays_when_the_transcript_cannot_be_read(
    client, make_feed, make_episode, episode_repo, damage
):
    episode = make_episode(make_feed("Show"))
    transcript = Path(episode.transcript_path)
    transcript.unlink()
    if damage == "empty":
        transcript.write_text("\n")
    elif damage == "directory":
        transcript.mkdir()
    elif damage == "binary":
        transcript.write_bytes(b"\xff\xfe\x00")

    assert client.delete(f"/api/episodes/{episode.id}/audio").status_code == 409
    assert Path(episode.audio_path).exists()
    assert episode_repo.get_by_id(episode.id).audio_path == episode.audio_path


def test_deleting_shared_audio_only_clears_the_path(client, make_feed, make_episode, episode_repo):
    feed = make_feed("Show")
    owner, sharer = make_episode(feed), make_episode(feed)
    episode_repo.update_audio_path(sharer.id, owner.audio_path)

    assert client.delete(f"/api/episodes/{sharer.id}/audio").status_code == 200
    assert_files_intact(owner)

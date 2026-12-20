"""The preview fixtures, as the preview instance and scripts/e2e see them."""

import pytest

from cast2md.config.settings import get_settings
from cast2md.fixtures import FIXTURES, seed_fixtures


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "storage_path", tmp_path)
    return tmp_path


def test_seed_writes_episodes_transcripts_and_the_search_index(db_conn, storage, search_repo):
    expected = [episode for *_, episodes in FIXTURES for episode in episodes]

    assert seed_fixtures(db_conn) == len(expected)

    transcribed = [episode for episode in expected if episode.transcript]
    assert len(list(storage.rglob("*.md"))) == len(transcribed)
    assert len(search_repo.get_indexed_episodes()) == len(transcribed)
    assert search_repo.hybrid_search("consensus", mode="keyword").total >= 1


def test_seed_leaves_a_database_with_a_feed_alone(db_conn, storage, sample_feed, feed_repo):
    assert seed_fixtures(db_conn) == 0
    assert [feed.id for feed in feed_repo.get_all()] == [sample_feed.id]

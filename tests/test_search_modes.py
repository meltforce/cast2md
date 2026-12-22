"""Paging of the combined search, and what each mode does with and without vectors."""

import importlib
import struct

import pytest
from fastapi.testclient import TestClient

from cast2md.search import embeddings
from cast2md.search import repository as search_module
from cast2md.search.embeddings import EMBEDDING_DIM

SEMANTIC = "/api/search/semantic"


@pytest.fixture
def client(db_conn):
    return TestClient(importlib.import_module("cast2md.main").app)


@pytest.fixture
def make_episode(db_conn, episode_repo, sample_feed):
    """An episode with segments [(start, text, embedding or None)]."""

    def make(title, segments=()):
        episode = episode_repo.create(
            feed_id=sample_feed.id, guid=title, title=title, audio_url="https://example.com/a.mp3"
        )
        cursor = db_conn.cursor()
        for start, text, embedding in segments:
            cursor.execute(
                """
                INSERT INTO transcript_segments (episode_id, segment_start, segment_end, text)
                VALUES (%s, %s, %s, %s)
                """,
                (episode.id, start, start + 1, text),
            )
            if embedding:
                cursor.execute(
                    """
                    INSERT INTO segment_embeddings (episode_id, feed_id, segment_start,
                        segment_end, text_hash, model_name, embedding)
                    VALUES (%s, %s, %s, %s, 'h', 'm', %s::vector)
                    """,
                    (episode.id, sample_feed.id, start, start + 1, str(embedding)),
                )
        db_conn.commit()
        return episode.id

    return make


def vector(x, y):
    return [float(x), float(y)] + [0.0] * (EMBEDDING_DIM - 2)


@pytest.fixture
def model(monkeypatch):
    """An embedding model that maps every query to vector(1, 0)."""
    packed = struct.pack(f"{EMBEDDING_DIM}f", *vector(1, 0))
    monkeypatch.setattr(embeddings, "is_embeddings_available", lambda: True)
    monkeypatch.setattr(embeddings, "generate_embedding", lambda text: packed)


@pytest.fixture(params=["not installed", "model fails", "query fails"])
def broken_vectors(request, model, monkeypatch):
    def fail(*args):
        raise OSError("no such model")

    if request.param == "not installed":
        monkeypatch.setattr(embeddings, "is_embeddings_available", lambda: False)
    elif request.param == "model fails":
        monkeypatch.setattr(embeddings, "generate_embedding", fail)
    else:  # wrong dimension: PostgreSQL rejects the comparison
        monkeypatch.setattr(embeddings, "generate_embedding", lambda text: struct.pack("2f", 1, 0))


def pages(search_repo, query, limit, count, **kwargs):
    """The keys of the results on each of the first `count` pages, and the totals."""
    responses = [
        search_repo.hybrid_search(query, limit=limit, offset=page * limit, **kwargs)
        for page in range(count)
    ]
    keys = [[(r.result_type, r.episode_id, r.segment_start) for r in p.results] for p in responses]
    return keys, {response.total for response in responses}


def test_every_title_match_is_on_one_of_three_pages(search_repo, make_episode):
    expected = {make_episode(f"The piano, part {n}") for n in range(5)}

    keys, totals = pages(search_repo, "piano", 2, 4, mode="keyword")

    assert [len(page) for page in keys] == [2, 2, 1, 0]
    assert {episode_id for page in keys for _, episode_id, _ in page} == expected
    assert totals == {5}


def test_paging_reaches_every_title_and_passage_once(search_repo, make_episode):
    for n in range(4):
        make_episode(f"Piano {n}", [(i, "the piano again", None) for i in range(6)])
    make_episode("Violin", [(0, "no match here", None)])

    keys, totals = pages(search_repo, "piano", 5, 6, mode="keyword")

    seen = [key for page in keys for key in page]
    assert len(seen) == len(set(seen)) == 28  # 4 titles, 24 passages
    assert totals == {28}


def test_hybrid_pages_do_not_repeat_or_lose_a_result(search_repo, make_episode, model, monkeypatch):
    monkeypatch.setattr(search_module, "CANDIDATES", 10)
    make_episode("Piano", [(i, "the piano", vector(1, i)) for i in range(30)])

    keys, totals = pages(search_repo, "piano", 4, 8, mode="hybrid")

    seen = [key for page in keys for key in page]
    assert len(seen) == len(set(seen))
    assert totals == {len(seen)}
    assert 10 < len(seen) <= 21  # one title and at most ten of each source


def test_the_web_page_offers_every_page(client, make_episode):
    for n in range(5):
        make_episode(f"The piano, part {n}")
    url = "/search?q=piano&mode=keyword&per_page=2"

    titles = [client.get(f"{url}&page={page}").text.count("<h3><a") for page in (1, 2, 3)]

    assert titles == [2, 2, 1]
    assert "5 matches" in client.get(url).text


def test_semantic_search_ranks_by_distance(client, make_episode, model):
    episode = make_episode(
        "Fitness",
        [
            (0, "sleep", vector(0, 1)),
            (10, "strength", vector(1, 0)),
            (20, "protein", vector(1, 1)),
        ],
    )

    body = client.get(f"{SEMANTIC}?q=muscle&mode=semantic").json()

    assert body["mode"] == "semantic"
    assert [r["text"] for r in body["results"]] == ["strength", "protein", "sleep"]
    assert {(r["episode_id"], r["match_type"]) for r in body["results"]} == {(episode, "semantic")}


def test_a_passage_found_by_words_and_meaning_comes_first(search_repo, make_episode, model):
    make_episode(
        "Fitness",
        [
            (0, "muscle", vector(0, 1)),
            (10, "strength", vector(1, 0)),
            (20, "muscle gain", vector(1, 0.1)),
        ],
    )

    response = search_repo.hybrid_search("muscle", mode="hybrid")

    assert response.mode == "hybrid"
    found = {r.segment_start: r.match_type for r in response.results}
    assert found == {0: "both", 10: "semantic", 20: "both"}
    assert response.results[-1].segment_start == 10


def test_more_than_40_neighbours_are_ranked(search_repo, make_episode, model, db_conn):
    """The HNSW index stops at hnsw.ef_search rows, 40 by default."""
    make_episode("Long", [(i, "text", vector(1, i / 100)) for i in range(120)])
    db_conn.cursor().execute("SET LOCAL enable_seqscan = off")

    assert search_repo.hybrid_search("muscle", mode="semantic").total == 120


def test_semantic_search_without_vectors_is_an_error(client, make_episode, broken_vectors):
    make_episode("Muscle", [(0, "muscle", vector(1, 0))])

    response = client.get(f"{SEMANTIC}?q=muscle&mode=semantic")

    assert response.status_code == 503
    assert "Semantic search is unavailable" in response.json()["detail"]


def test_hybrid_search_without_vectors_names_the_mode_it_used(client, make_episode, broken_vectors):
    make_episode("Muscle", [(0, "muscle", vector(1, 0))])

    body = client.get(f"{SEMANTIC}?q=muscle&mode=hybrid").json()

    assert body["mode"] == "keyword"
    assert {r["result_type"] for r in body["results"]} == {"episode", "transcript"}


def test_the_page_tells_a_failure_from_no_match(client, make_episode, broken_vectors):
    make_episode("Muscle", [(0, "muscle", vector(1, 0))])

    semantic = client.get("/search?q=muscle&mode=semantic").text
    hybrid = client.get("/search?q=muscle&mode=hybrid").text

    assert "Semantic search does not work at the moment" in semantic
    assert "Nothing found" not in semantic
    assert "these are keyword results" in hybrid


def test_the_mcp_tool_reports_the_failure(make_episode, broken_vectors):
    from cast2md.mcp import tools

    # Without a row a sequential scan never compares the vectors, and does not fail
    make_episode("Muscle", [(0, "muscle", vector(1, 0))])

    answer = tools.semantic_search("muscle", mode="semantic")

    assert "unavailable" in answer["error"]
    assert "results" not in answer

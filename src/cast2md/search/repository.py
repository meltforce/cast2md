"""Repository for transcript full-text search operations."""

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import psycopg2

from cast2md.db.sql import execute
from cast2md.db.tsquery import build_flexible_tsquery
from cast2md.search.parser import (
    TranscriptSegment,
    merge_word_level_segments,
    parse_transcript_file,
)

logger = logging.getLogger(__name__)

# Type alias for database connection
Connection = Any


@dataclass
class SearchResult:
    """A search result with episode info and matching segment."""

    episode_id: int
    episode_title: str
    feed_id: int
    feed_title: str
    # The raw timestamp column, as psycopg2 returns it. Callers that cross a
    # serialisation boundary format it there; see api/search.py.
    published_at: datetime | None
    segment_start: float
    segment_end: float
    snippet: str
    rank: float
    speaker: str | None = None  # Speaker of the matching segment, when known


@dataclass
class SearchResponse:
    """Response from a transcript search query."""

    query: str
    total: int
    results: list[SearchResult]


@dataclass
class HybridSearchResult:
    """A result from hybrid (keyword + semantic) search."""

    episode_id: int
    episode_title: str
    feed_id: int
    feed_title: str
    # Same as SearchResult: the raw column, formatted at the boundary.
    published_at: datetime | None
    segment_start: float
    segment_end: float
    text: str
    score: float  # Combined RRF score (higher is better)
    match_type: str  # "keyword", "semantic", or "both"
    result_type: str = "transcript"  # "episode" (title match) or "transcript" (segment match)
    speaker: str | None = None  # Speaker of the matching segment, when known


@dataclass
class HybridSearchResponse:
    """Response from hybrid search.

    `total` is the number of results that paging can reach: every match in
    keyword mode, otherwise the merged candidates (see CANDIDATES).
    """

    query: str
    total: int
    # The search that was done: "keyword" for a hybrid search without vectors
    mode: str
    results: list[HybridSearchResult]


class SemanticSearchUnavailableError(Exception):
    """The query could not be compared with the embeddings."""


# How many matches of each source a hybrid or semantic search ranks. The number
# is the same for every page: a source contributes by rank, so a window that
# grew with the page would move results between pages.
CANDIDATES = 200

# Constant of Reciprocal Rank Fusion, the standard value from literature
RRF_K = 60


class TranscriptSearchRepository:
    """Repository for transcript full-text search operations."""

    def __init__(self, conn: Connection):
        self.conn = conn

    def index_episode(self, episode_id: int, transcript_path: str) -> int:
        """Index a transcript into full-text search.

        Args:
            episode_id: Episode ID to index.
            transcript_path: Path to transcript markdown file.

        Returns:
            Number of segments indexed.
        """
        path = Path(transcript_path)
        if not path.exists():
            return 0

        # Remove existing segments for this episode
        execute(self.conn, "DELETE FROM transcript_segments WHERE episode_id = %s", (episode_id,))

        # Parse transcript and merge word-level segments into phrases
        segments = parse_transcript_file(path)
        segments = merge_word_level_segments(segments)

        # Insert segments
        for segment in segments:
            execute(
                self.conn,
                """
                INSERT INTO transcript_segments
                    (episode_id, segment_start, segment_end, text, speaker)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (episode_id, segment.start, segment.end, segment.text, segment.speaker),
            )

        self.conn.commit()
        return len(segments)

    def get_segments(
        self,
        episode_id: int,
        start: float | None = None,
        end: float | None = None,
    ) -> list[TranscriptSegment]:
        """Read the indexed segments of one episode, ordered by start time.

        Both bounds filter on segment_start, so a segment that begins before
        `end` is included even when it runs past it.

        Args:
            episode_id: Episode ID to read segments for.
            start: Optional lower bound on segment_start, in seconds.
            end: Optional upper bound on segment_start, in seconds.

        Returns:
            List of segments, empty when the episode is not indexed.
        """
        sql = """
            SELECT segment_start, segment_end, text, speaker
            FROM transcript_segments
            WHERE episode_id = %s
        """
        params: list[Any] = [episode_id]

        if start is not None:
            sql += " AND segment_start >= %s"
            params.append(start)
        if end is not None:
            sql += " AND segment_start <= %s"
            params.append(end)

        sql += " ORDER BY segment_start"

        cursor = execute(self.conn, sql, tuple(params))
        return [
            TranscriptSegment(text=text, start=seg_start, end=seg_end, speaker=speaker)
            for seg_start, seg_end, text, speaker in cursor.fetchall()
        ]

    def remove_episode(self, episode_id: int) -> int:
        """Remove all indexed segments for an episode.

        Args:
            episode_id: Episode ID to remove.

        Returns:
            Number of segments removed.
        """
        cursor = execute(
            self.conn, "DELETE FROM transcript_segments WHERE episode_id = %s", (episode_id,)
        )
        self.conn.commit()
        return cursor.rowcount

    def search(
        self,
        query: str,
        feed_id: int | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> SearchResponse:
        """Search transcripts using full-text search with flexible OR matching.

        Args:
            query: Search query. Supports quoted phrases for exact matching.
            feed_id: Optional feed ID to filter results.
            limit: Maximum results to return.
            offset: Offset for pagination.

        Returns:
            SearchResponse with results and total count.
        """
        safe_query = query.strip()
        if not safe_query:
            return SearchResponse(query=query, total=0, results=[])

        # Build flexible OR query (quoted phrases stay as AND)
        tsquery_str = build_flexible_tsquery(safe_query)
        if not tsquery_str:
            return SearchResponse(query=query, total=0, results=[])

        try:
            # Build the query using to_tsquery with our flexible query string
            if feed_id is not None:
                count_sql = """
                    SELECT COUNT(DISTINCT t.episode_id)
                    FROM transcript_segments t
                    JOIN episode e ON t.episode_id = e.id
                    WHERE t.text_search @@ to_tsquery('english', %s)
                      AND e.feed_id = %s
                """
                count_params = (tsquery_str, feed_id)

                results_sql = """
                    SELECT
                        t.episode_id,
                        e.title as episode_title,
                        e.feed_id,
                        COALESCE(f.custom_title, f.title) as feed_title,
                        e.published_at,
                        t.segment_start,
                        t.segment_end,
                        ts_headline('english', t.text, to_tsquery('english', %s),
                                   'StartSel=<mark>, StopSel=</mark>, MaxFragments=1, MaxWords=32') as snippet,
                        ts_rank(t.text_search, to_tsquery('english', %s)) as rank,
                        t.speaker
                    FROM transcript_segments t
                    JOIN episode e ON t.episode_id = e.id
                    JOIN feed f ON e.feed_id = f.id
                    WHERE t.text_search @@ to_tsquery('english', %s)
                      AND e.feed_id = %s
                    ORDER BY rank DESC
                    LIMIT %s OFFSET %s
                """
                results_params = (tsquery_str, tsquery_str, tsquery_str, feed_id, limit, offset)
            else:
                count_sql = """
                    SELECT COUNT(DISTINCT t.episode_id)
                    FROM transcript_segments t
                    WHERE t.text_search @@ to_tsquery('english', %s)
                """
                count_params = (tsquery_str,)

                results_sql = """
                    SELECT
                        t.episode_id,
                        e.title as episode_title,
                        e.feed_id,
                        COALESCE(f.custom_title, f.title) as feed_title,
                        e.published_at,
                        t.segment_start,
                        t.segment_end,
                        ts_headline('english', t.text, to_tsquery('english', %s),
                                   'StartSel=<mark>, StopSel=</mark>, MaxFragments=1, MaxWords=32') as snippet,
                        ts_rank(t.text_search, to_tsquery('english', %s)) as rank,
                        t.speaker
                    FROM transcript_segments t
                    JOIN episode e ON t.episode_id = e.id
                    JOIN feed f ON e.feed_id = f.id
                    WHERE t.text_search @@ to_tsquery('english', %s)
                    ORDER BY rank DESC
                    LIMIT %s OFFSET %s
                """
                results_params = (tsquery_str, tsquery_str, tsquery_str, limit, offset)

            cursor = self.conn.cursor()
            cursor.execute(count_sql, count_params)
            total = cursor.fetchone()[0]

            cursor.execute(results_sql, results_params)
            results = [
                SearchResult(
                    episode_id=row[0],
                    episode_title=row[1],
                    feed_id=row[2],
                    feed_title=row[3],
                    published_at=row[4],
                    segment_start=row[5],
                    segment_end=row[6],
                    snippet=row[7],
                    rank=row[8],
                    speaker=row[9],
                )
                for row in cursor.fetchall()
            ]

            return SearchResponse(query=query, total=total, results=results)
        except Exception as e:
            logger.warning(f"Search failed: {e}")
            return SearchResponse(query=query, total=0, results=[])

    def search_episode(
        self,
        episode_id: int,
        query: str,
        limit: int = 50,
    ) -> list[SearchResult]:
        """Search within a specific episode's transcript.

        Args:
            episode_id: Episode ID to search within.
            query: Search query.
            limit: Maximum results.

        Returns:
            List of matching segments.
        """
        sql = """
            SELECT
                t.episode_id,
                e.title as episode_title,
                e.feed_id,
                COALESCE(f.custom_title, f.title) as feed_title,
                e.published_at,
                t.segment_start,
                t.segment_end,
                ts_headline('english', t.text, plainto_tsquery('english', %s),
                           'StartSel=<mark>, StopSel=</mark>, MaxFragments=1, MaxWords=32') as snippet,
                ts_rank(t.text_search, plainto_tsquery('english', %s)) as rank,
                t.speaker
            FROM transcript_segments t
            JOIN episode e ON t.episode_id = e.id
            JOIN feed f ON e.feed_id = f.id
            WHERE t.text_search @@ plainto_tsquery('english', %s) AND t.episode_id = %s
            ORDER BY t.segment_start
            LIMIT %s
        """

        try:
            cursor = self.conn.cursor()
            cursor.execute(sql, (query, query, query, episode_id, limit))
            return [
                SearchResult(
                    episode_id=row[0],
                    episode_title=row[1],
                    feed_id=row[2],
                    feed_title=row[3],
                    published_at=row[4],
                    segment_start=row[5],
                    segment_end=row[6],
                    snippet=row[7],
                    rank=row[8],
                    speaker=row[9],
                )
                for row in cursor.fetchall()
            ]
        except Exception:
            return []

    def get_indexed_count(self) -> int:
        """Get the total number of indexed segments."""
        try:
            cursor = execute(self.conn, "SELECT COUNT(*) FROM transcript_segments", ())
            return cursor.fetchone()[0]
        except Exception:
            return 0

    def get_indexed_episodes(self) -> set[int]:
        """Get set of episode IDs that have been indexed."""
        try:
            cursor = execute(self.conn, "SELECT DISTINCT episode_id FROM transcript_segments", ())
            return {row[0] for row in cursor.fetchall()}
        except Exception:
            return set()

    def reindex_all(self, episode_transcripts: dict[int, str]) -> tuple[int, int]:
        """Reindex all transcripts.

        Args:
            episode_transcripts: Dict mapping episode_id to transcript_path.

        Returns:
            Tuple of (episodes_indexed, segments_indexed).
        """
        # Clear existing index
        execute(self.conn, "DELETE FROM transcript_segments", ())
        self.conn.commit()

        episodes_indexed = 0
        segments_indexed = 0

        for episode_id, transcript_path in episode_transcripts.items():
            count = self.index_episode(episode_id, transcript_path)
            if count > 0:
                episodes_indexed += 1
                segments_indexed += count

        return episodes_indexed, segments_indexed

    def index_episode_embeddings(
        self,
        episode_id: int,
        transcript_path: str,
        model_name: str | None = None,
        before_store: Callable[[Connection], None] | None = None,
    ) -> int:
        """Generate and store embeddings for a transcript's segments.

        Args:
            episode_id: Episode ID to index.
            transcript_path: Path to transcript markdown file.
            model_name: Embedding model name (defaults to configured model).
            before_store: Called in the transaction that stores the embeddings;
                an exception discards them.

        Returns:
            Number of segments embedded.
        """
        from cast2md.db.repository import EpisodeRepository
        from cast2md.search.embeddings import (
            DEFAULT_MODEL_NAME,
            generate_embeddings_batch,
            text_hash,
        )

        if model_name is None:
            model_name = DEFAULT_MODEL_NAME

        path = Path(transcript_path)
        if not path.exists():
            return 0

        # Parse transcript and merge word-level segments into phrases
        segments = parse_transcript_file(path)
        segments = merge_word_level_segments(segments)
        if not segments:
            return 0

        # Get feed_id for the episode
        episode_repo = EpisodeRepository(self.conn)
        episode = episode_repo.get_by_id(episode_id)
        if not episode:
            return 0
        feed_id = episode.feed_id

        # Generate embeddings in batch (numpy arrays for PostgreSQL)
        texts = [seg.text for seg in segments]
        embeddings = generate_embeddings_batch(texts, model_name, as_numpy=True)

        rows = [
            (float(segment.start), float(segment.end), text_hash(segment.text), embedding)
            for segment, embedding in zip(segments, embeddings)
        ]
        self._replace_embeddings(episode_id, feed_id, model_name, rows, before_store)
        return len(rows)

    def _replace_embeddings(
        self,
        episode_id: int,
        feed_id: int,
        model_name: str,
        rows: list[tuple],
        before_store: Callable[[Connection], None] | None,
    ) -> None:
        """Store [(start, end, text hash, embedding)] in place of the present ones."""
        # The inserts lock the episode anyway. A new transcript locks it before
        # the embedding job, so the order has to be the same here.
        execute(self.conn, "SELECT 1 FROM episode WHERE id = %s FOR KEY SHARE", (episode_id,))
        if before_store:
            before_store(self.conn)
        cursor = self.conn.cursor()
        cursor.execute("DELETE FROM segment_embeddings WHERE episode_id = %s", (episode_id,))
        for start, end, segment_hash, embedding in rows:
            cursor.execute(
                """
                INSERT INTO segment_embeddings
                (episode_id, feed_id, segment_start, segment_end, text_hash, model_name, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (episode_id, segment_start, segment_end)
                DO UPDATE SET embedding = EXCLUDED.embedding, text_hash = EXCLUDED.text_hash
                """,
                (episode_id, feed_id, start, end, segment_hash, model_name, embedding),
            )
        self.conn.commit()

    def remove_episode_embeddings(self, episode_id: int) -> int:
        """Remove all embeddings for an episode.

        Args:
            episode_id: Episode ID to remove.

        Returns:
            Number of embeddings removed.
        """
        cursor = execute(
            self.conn,
            "DELETE FROM segment_embeddings WHERE episode_id = %s",
            (episode_id,),
        )
        self.conn.commit()
        return cursor.rowcount

    def get_embedded_episodes(self) -> set[int]:
        """Get set of episode IDs that have embeddings."""
        try:
            cursor = execute(self.conn, "SELECT DISTINCT episode_id FROM segment_embeddings", ())
            return {row[0] for row in cursor.fetchall()}
        except Exception:
            # Table doesn't exist (embeddings not available)
            return set()

    def get_embedding_count(self) -> int:
        """Get total number of segment embeddings."""
        try:
            cursor = execute(self.conn, "SELECT COUNT(*) FROM segment_embeddings", ())
            return cursor.fetchone()[0]
        except Exception:
            # Table doesn't exist (embeddings not available)
            return 0

    def store_embeddings_from_node(
        self,
        episode_id: int,
        embeddings: list[dict],
        before_store: Callable[[Connection], None] | None = None,
    ) -> int:
        """Store embeddings received from a remote node.

        Args:
            episode_id: Episode ID the embeddings belong to.
            embeddings: List of dicts with keys:
                - segment_index: Index in the segment list
                - text: Segment text
                - start: Segment start time
                - end: Segment end time
                - embedding: List of floats (the embedding vector)
            before_store: As in index_episode_embeddings.

        Returns:
            Number of embeddings stored.
        """
        import numpy as np

        from cast2md.db.repository import EpisodeRepository
        from cast2md.search.embeddings import DEFAULT_MODEL_NAME, text_hash

        if not embeddings:
            return 0

        # Get feed_id for the episode
        episode_repo = EpisodeRepository(self.conn)
        episode = episode_repo.get_by_id(episode_id)
        if not episode:
            raise ValueError(f"Episode {episode_id} not found")
        feed_id = episode.feed_id

        rows = [
            (
                float(emb["start"]),
                float(emb["end"]),
                text_hash(emb["text"]),
                np.array(emb["embedding"], dtype=np.float32),
            )
            for emb in embeddings
        ]
        self._replace_embeddings(episode_id, feed_id, DEFAULT_MODEL_NAME, rows, before_store)
        return len(rows)

    def _vector_search(
        self,
        query_embedding,
        feed_id: int | None = None,
        limit: int = 50,
    ) -> list[tuple]:
        """Perform vector similarity search using pgvector.

        Args:
            query_embedding: Query embedding (numpy array or list).
            feed_id: Optional feed ID to filter results.
            limit: Maximum results to return.

        Returns:
            List of tuples with segment info and distance.
        """
        import struct

        import numpy as np

        # Convert bytes to list if needed
        if isinstance(query_embedding, bytes):
            count = len(query_embedding) // 4
            query_embedding = list(struct.unpack(f"{count}f", query_embedding))

        # Convert to numpy array for pgvector compatibility
        query_embedding = np.array(query_embedding, dtype=np.float32)

        cursor = self.conn.cursor()
        # The HNSW index returns at most ef_search rows, 40 by default
        cursor.execute("SELECT set_config('hnsw.ef_search', %s, true)", (str(limit),))

        if feed_id is not None:
            cursor.execute(
                """
                SELECT
                    se.episode_id,
                    e.title as episode_title,
                    se.feed_id,
                    COALESCE(f.custom_title, f.title) as feed_title,
                    e.published_at,
                    se.segment_start,
                    se.segment_end,
                    ts.text,
                    se.embedding <=> %s as distance,
                    ts.speaker
                FROM segment_embeddings se
                JOIN episode e ON se.episode_id = e.id
                JOIN feed f ON se.feed_id = f.id
                LEFT JOIN transcript_segments ts ON
                    ts.episode_id = se.episode_id AND
                    ts.segment_start = se.segment_start AND
                    ts.segment_end = se.segment_end
                WHERE se.feed_id = %s
                ORDER BY se.embedding <=> %s
                LIMIT %s
                """,
                (query_embedding, feed_id, query_embedding, limit),
            )
        else:
            cursor.execute(
                """
                SELECT
                    se.episode_id,
                    e.title as episode_title,
                    se.feed_id,
                    COALESCE(f.custom_title, f.title) as feed_title,
                    e.published_at,
                    se.segment_start,
                    se.segment_end,
                    ts.text,
                    se.embedding <=> %s as distance,
                    ts.speaker
                FROM segment_embeddings se
                JOIN episode e ON se.episode_id = e.id
                JOIN feed f ON se.feed_id = f.id
                LEFT JOIN transcript_segments ts ON
                    ts.episode_id = se.episode_id AND
                    ts.segment_start = se.segment_start AND
                    ts.segment_end = se.segment_end
                ORDER BY se.embedding <=> %s
                LIMIT %s
                """,
                (query_embedding, query_embedding, limit),
            )

        return cursor.fetchall()

    def hybrid_search(
        self,
        query: str,
        feed_id: int | None = None,
        limit: int = 20,
        offset: int = 0,
        mode: Literal["hybrid", "semantic", "keyword"] = "hybrid",
        include_episodes: bool = True,
    ) -> HybridSearchResponse:
        """Perform hybrid search combining keyword and semantic search.

        Uses Reciprocal Rank Fusion (RRF) to combine episode titles and notes,
        keyword matches in transcripts and vector similarity.

        Args:
            query: Search query.
            feed_id: Optional feed ID to filter results.
            limit: Maximum results to return.
            offset: Offset for pagination.
            mode: Search mode - "hybrid", "semantic", or "keyword".
            include_episodes: Include episode title/description matches.

        Returns:
            HybridSearchResponse with combined results. Without vectors a
            hybrid search returns the keyword matches and says so in `mode`.

        Raises:
            SemanticSearchUnavailableError: In semantic mode, if the model or
                pgvector is missing or fails.
        """
        safe_query = query.strip()
        if not safe_query:
            return HybridSearchResponse(query=query, total=0, mode=mode, results=[])

        started = time.perf_counter()

        vector_rows = []
        if mode != "keyword":
            try:
                vector_rows = self._semantic_candidates(safe_query, feed_id)
            except SemanticSearchUnavailableError as e:
                if mode == "semantic":
                    raise
                logger.warning(f"Hybrid search without vectors: {e}")
                mode = "keyword"

        # key -> score; a key is ("episode", id) or ("transcript", id, start, end)
        scores: dict[tuple, float] = {}
        segment_ids: dict[tuple, int] = {}
        total = 0

        if mode != "semantic":
            if include_episodes:
                episode_scores, matches = self._episode_scores(
                    safe_query, feed_id, None if mode == "keyword" else CANDIDATES
                )
                scores |= episode_scores
                total += matches

            # Nothing raises the score of a segment in keyword mode, so the
            # first offset + limit are enough for the page.
            segments, matches = self._segment_candidates(
                safe_query, feed_id, offset + limit if mode == "keyword" else CANDIDATES
            )
            total += matches
            for rank, (segment_id, *position) in enumerate(segments):
                key = ("transcript", *position)
                scores[key] = 1.0 / (RRF_K + rank + 1)
                segment_ids[key] = segment_id

        vector_matches = {}
        for rank, row in enumerate(vector_rows):
            key = ("transcript", row[0], row[5], row[6])
            if key not in vector_matches:
                vector_matches[key] = row
                scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)

        if mode != "keyword":
            total = len(scores)

        # Equal scores are common; the key makes the order the same on every page
        ordered = sorted(scores, key=lambda key: (-scores[key], key))
        page = ordered[offset : offset + limit]

        episodes = self._episode_results([key[1] for key in page if key[0] == "episode"], scores)
        segments = self._segment_results(
            safe_query, {segment_ids[key]: key for key in page if key in segment_ids}, scores
        )
        results = []
        for key in page:
            if key[0] == "episode":
                result = episodes.get(key[1])
            elif key in segments:
                result = segments[key]
                if key in vector_matches:
                    result.match_type = "both"
            else:
                result = self._vector_result(vector_matches[key], scores[key])
            if result:
                results.append(result)

        logger.info(f"[TIMING] Total hybrid_search: {time.perf_counter() - started:.3f}s")
        return HybridSearchResponse(query=query, total=total, mode=mode, results=results)

    def _semantic_candidates(self, query: str, feed_id: int | None) -> list[tuple]:
        """The segments closest to the query, as rows of _vector_search."""
        from cast2md.db.connection import is_pgvector_available
        from cast2md.search.embeddings import generate_embedding, is_embeddings_available

        if not is_embeddings_available():
            raise SemanticSearchUnavailableError("sentence-transformers is not installed")
        if not is_pgvector_available():
            raise SemanticSearchUnavailableError("pgvector is not installed")
        try:
            embedding = generate_embedding(query)
        except Exception as e:
            raise SemanticSearchUnavailableError(f"the model failed: {e}") from e
        try:
            return self._vector_search(embedding, feed_id=feed_id, limit=CANDIDATES)
        except psycopg2.Error as e:
            # The failed statement blocks the transaction for the keyword search
            self.conn.rollback()
            raise SemanticSearchUnavailableError(f"the vector search failed: {e}") from e

    def _episode_scores(
        self, query: str, feed_id: int | None, limit: int | None
    ) -> tuple[dict[tuple, float], int]:
        """Scores of the episodes that match in title or notes, and their number."""
        from cast2md.db.repository import EpisodeRepository

        episode_ids, total = EpisodeRepository(self.conn).search_episodes_fts(
            query=query, feed_id=feed_id, limit=limit
        )
        cursor = execute(
            self.conn, "SELECT id, title FROM episode WHERE id = ANY(%s)", (episode_ids,)
        )
        titles = dict(cursor.fetchall())

        query_lower = query.lower()
        scores = {}
        for rank, episode_id in enumerate(episode_ids):
            title = titles[episode_id].lower()
            boost = 5.0 if title == query_lower else 3.0 if query_lower in title else 1.0
            scores[("episode", episode_id)] = boost / (RRF_K + rank + 1)
        return scores, total

    def _segment_candidates(
        self, query: str, feed_id: int | None, limit: int
    ) -> tuple[list[tuple], int]:
        """The best keyword matches in transcripts, and the number of all.

        Returns:
            ([(segment id, episode id, start, end)], total)
        """
        tsquery = build_flexible_tsquery(query)
        if not tsquery:
            return [], 0
        cursor = execute(
            self.conn,
            """
            SELECT MIN(t.id), t.episode_id, t.segment_start, t.segment_end, COUNT(*) OVER ()
            FROM transcript_segments t
            JOIN episode e ON e.id = t.episode_id
            WHERE t.text_search @@ to_tsquery('english', %s)
              AND (%s::int IS NULL OR e.feed_id = %s)
            GROUP BY t.episode_id, t.segment_start, t.segment_end
            ORDER BY MAX(ts_rank(t.text_search, to_tsquery('english', %s))) DESC,
                     t.episode_id, t.segment_start, t.segment_end
            LIMIT %s
            """,
            (tsquery, feed_id, feed_id, tsquery, limit),
        )
        rows = cursor.fetchall()
        return [row[:4] for row in rows], rows[0][4] if rows else 0

    def _episode_results(
        self, episode_ids: list[int], scores: dict[tuple, float]
    ) -> dict[int, HybridSearchResult]:
        """Title matches of one page, by episode id."""
        cursor = execute(
            self.conn,
            """
            SELECT e.id, e.title, e.feed_id, COALESCE(f.custom_title, f.title),
                   e.published_at, e.description
            FROM episode e JOIN feed f ON f.id = e.feed_id
            WHERE e.id = ANY(%s)
            """,
            (episode_ids,),
        )
        results = {}
        for episode_id, title, feed_id, feed_title, published_at, description in cursor.fetchall():
            notes = re.sub(r"<[^>]+>", "", description or "")
            results[episode_id] = HybridSearchResult(
                episode_id=episode_id,
                episode_title=title,
                feed_id=feed_id,
                feed_title=feed_title,
                published_at=published_at,
                # A negative position marks a match outside the transcript
                segment_start=-1,
                segment_end=-1,
                text=notes[:200] + "..." if len(notes) > 200 else notes,
                score=scores[("episode", episode_id)],
                match_type="keyword",
                result_type="episode",
            )
        return results

    def _segment_results(
        self, query: str, keys: dict[int, tuple], scores: dict[tuple, float]
    ) -> dict[tuple, HybridSearchResult]:
        """Keyword matches of one page, by key; `keys` maps segment ids to keys."""
        if not keys:
            return {}
        cursor = execute(
            self.conn,
            """
            SELECT t.id, t.episode_id, e.title, e.feed_id, COALESCE(f.custom_title, f.title),
                   e.published_at, t.segment_start, t.segment_end,
                   ts_headline('english', t.text, to_tsquery('english', %s),
                               'StartSel=<mark>, StopSel=</mark>, MaxFragments=1, MaxWords=32'),
                   t.speaker
            FROM transcript_segments t
            JOIN episode e ON e.id = t.episode_id
            JOIN feed f ON f.id = e.feed_id
            WHERE t.id = ANY(%s)
            """,
            (build_flexible_tsquery(query), list(keys)),
        )
        return {
            keys[row[0]]: HybridSearchResult(
                episode_id=row[1],
                episode_title=row[2],
                feed_id=row[3],
                feed_title=row[4],
                published_at=row[5],
                segment_start=row[6],
                segment_end=row[7],
                text=row[8],
                score=scores[keys[row[0]]],
                match_type="keyword",
                speaker=row[9],
            )
            for row in cursor.fetchall()
        }

    @staticmethod
    def _vector_result(row: tuple, score: float) -> HybridSearchResult:
        return HybridSearchResult(
            episode_id=row[0],
            episode_title=row[1],
            feed_id=row[2],
            feed_title=row[3],
            published_at=row[4],
            segment_start=row[5],
            segment_end=row[6],
            text=row[7] or "",
            score=score,
            match_type="semantic",
            speaker=row[9],
        )

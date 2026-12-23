"""Moves and deletes the files of episodes, together with the paths in the database.

Files from before the ids in the file names can belong to several episodes or
feeds at once: two shows with the same title shared a directory. The database
says who uses a file, the directory does not, so everything here goes by the
recorded paths and leaves a file alone that somebody else still uses.

An episode's row is locked while its files change, so that a rename, a deletion
and a finished job do not work on the same path.
"""

import logging
import shutil
from pathlib import Path

from cast2md.config.settings import get_settings
from cast2md.db.models import Episode, Feed
from cast2md.db.repositories.episode import EpisodeRepository
from cast2md.db.repositories.job import JobRepository
from cast2md.db.sql import Connection, execute
from cast2md.search.embeddings import is_embeddings_available
from cast2md.storage.filesystem import (
    ID_SEPARATOR,
    get_audio_path,
    get_transcript_path,
    new_trash_directory,
)

logger = logging.getLogger(__name__)

# Column of the episode table -> directory below the storage path
FILE_COLUMNS = {"audio_path": "audio", "transcript_path": "transcripts"}


class TranscriptMissingError(Exception):
    """The recorded transcript is not a readable file with content."""


def _lock_path(conn: Connection, episode_id: int, column: str) -> str | None:
    """Lock the episode until the next commit and return its current path."""
    cursor = execute(conn, f"SELECT {column} FROM episode WHERE id = %s FOR UPDATE", (episode_id,))
    row = cursor.fetchone()
    return row[0] if row else None


def _used_by_another_episode(conn: Connection, episode_id: int, column: str, path: str) -> bool:
    cursor = execute(
        conn,
        f"SELECT 1 FROM episode WHERE {column} = %s AND id <> %s LIMIT 1",
        (path, episode_id),
    )
    return cursor.fetchone() is not None


def _delete_file(conn: Connection, episode_id: int, column: str, path: str) -> None:
    if not _used_by_another_episode(conn, episode_id, column, path):
        Path(path).unlink(missing_ok=True)


def record_audio(conn: Connection, episode: Episode, path: Path) -> None:
    """Record a downloaded audio file and delete the one it replaces."""
    replaced = _lock_path(conn, episode.id, "audio_path")
    EpisodeRepository(conn).update_audio_path(episode.id, str(path))
    if replaced and replaced != str(path):
        _delete_file(conn, episode.id, "audio_path", replaced)


def store_transcript(
    conn: Connection,
    feed: Feed,
    episode: Episode,
    text: str,
    *,
    source: str | None = None,
    model: str | None = None,
    embed: bool = True,
) -> Path:
    """Write the transcript of an episode, record it and delete the one it replaces.

    The embeddings of the previous transcript are dropped in the same
    transaction, and a job for the new ones is queued.

    Args:
        source: Where a downloaded transcript came from.
        model: The model that transcribed it; give one of the two.
        embed: Queue the embedding job.
    """
    path = get_transcript_path(feed, episode)
    replaced = _lock_path(conn, episode.id, "transcript_path")
    path.write_text(text, encoding="utf-8")
    # The table is missing where the database has no pgvector
    if execute(conn, "SELECT to_regclass('segment_embeddings')").fetchone()[0]:
        execute(conn, "DELETE FROM segment_embeddings WHERE episode_id = %s", (episode.id,))
        if embed and is_embeddings_available():
            JobRepository(conn).renew_embedding(episode.id)
    repo = EpisodeRepository(conn)
    if source is not None:
        repo.update_transcript_from_download(episode.id, str(path), source)
    else:
        repo.update_transcript_path_and_model(episode.id, str(path), model or "unknown")
    if replaced and replaced != str(path):
        _delete_file(conn, episode.id, "transcript_path", replaced)
    return path


def delete_audio(conn: Connection, episode_id: int) -> bool:
    """Delete the audio of an episode whose transcript can be read.

    Returns:
        False if the episode has no audio.

    Raises:
        TranscriptMissingError: The audio is the only copy; nothing changes.
    """
    transcript = _lock_path(conn, episode_id, "transcript_path")
    audio = _lock_path(conn, episode_id, "audio_path")
    if not audio:
        return False
    try:
        if not transcript or not Path(transcript).read_text(encoding="utf-8").strip():
            raise TranscriptMissingError(f"Transcript of episode {episode_id} is empty")
    except (OSError, UnicodeDecodeError) as e:
        raise TranscriptMissingError(f"Transcript of episode {episode_id} is unreadable") from e

    _delete_file(conn, episode_id, "audio_path", audio)
    EpisodeRepository(conn).update_audio_path(episode_id, None)
    return True


def _feed_episode_ids(conn: Connection, feed_id: int) -> list[int]:
    cursor = execute(conn, "SELECT id FROM episode WHERE feed_id = %s ORDER BY id", (feed_id,))
    return [row[0] for row in cursor.fetchall()]


def _shared_paths(conn: Connection, column: str) -> set[str]:
    """Paths that more than one episode names. One query, where asking for
    every file of a large feed would scan the table each time."""
    cursor = execute(
        conn,
        f"""
        SELECT {column} FROM episode WHERE {column} IS NOT NULL
        GROUP BY {column} HAVING COUNT(*) > 1
        """,
    )
    return {row[0] for row in cursor.fetchall()}


def _remove_if_empty(directories: set[Path]) -> None:
    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            pass  # still in use, or already gone


def move_to_current_title(conn: Connection, feed: Feed) -> None:
    """Move the files of a feed to the paths that follow from its title.

    A file that cannot be moved keeps its path, on disk and in the database.
    """
    episodes = EpisodeRepository(conn)
    shared = {column: _shared_paths(conn, column) for column in FILE_COLUMNS}
    left = set()
    for episode_id, episode in episodes.get_by_ids(_feed_episode_ids(conn, feed.id)).items():
        for column in FILE_COLUMNS:
            recorded = _lock_path(conn, episode_id, column)
            if not recorded or not Path(recorded).is_file():
                continue
            old = Path(recorded)
            if column == "audio_path":
                new = get_audio_path(feed, episode, episode.audio_url).with_suffix(old.suffix)
            else:
                new = get_transcript_path(feed, episode)
            if new == old:
                continue
            try:
                if recorded in shared[column] and _used_by_another_episode(
                    conn, episode_id, column, recorded
                ):
                    shutil.copy2(old, new)
                else:
                    shutil.move(old, new)
            except OSError as e:
                logger.warning(f"Could not move {old} to {new}: {e}")
                continue
            if column == "audio_path":
                episodes.update_audio_path(episode_id, str(new))
            else:
                episodes.update_transcript_path(episode_id, str(new))
            left.add(old.parent)
        conn.commit()  # releases the lock of an episode without a change
    _remove_if_empty(left)


def files_of_feed(conn: Connection, feed_id: int) -> dict[str, list[Path]]:
    """The files that only this feed uses, by directory below the storage path."""
    files = {}
    for column, kind in FILE_COLUMNS.items():
        cursor = execute(
            conn,
            f"""
            SELECT DISTINCT own.{column} FROM episode own
            WHERE own.feed_id = %s AND own.{column} IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM episode other
                  WHERE other.{column} = own.{column} AND other.feed_id <> own.feed_id
              )
            """,
            (feed_id,),
        )
        recorded = {Path(row[0]) for row in cursor.fetchall()}
        # The directories with the feed's id hold nothing of anybody else, so
        # a file in there that no episode names any more goes along.
        own = (get_settings().storage_path / kind).glob(f"*{ID_SEPARATOR}{feed_id}/*")
        files[kind] = sorted(path for path in recorded | set(own) if path.is_file())
    return files


def move_to_trash(feed: Feed, files: dict[str, list[Path]]) -> Path | None:
    """Move the files of a deleted feed to a trash entry.

    Returns:
        The trash entry, or None if there was nothing to move.
    """
    trash = new_trash_directory(feed)
    left = set()
    for kind, paths in files.items():
        for path in paths:
            target = trash / kind / path.name
            if target.exists():  # the same name in an old and a new directory
                target = trash / kind / path.parent.name / path.name
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(path, target)
            except OSError as e:
                logger.warning(f"Could not move {path} to the trash: {e}")
                continue
            left.add(path.parent)
    _remove_if_empty(left)
    if not left:
        return None
    logger.info(f"Moved the files of feed {feed.id} to {trash}")
    return trash

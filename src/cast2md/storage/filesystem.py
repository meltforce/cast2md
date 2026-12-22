"""Filesystem utilities for managing podcast storage."""

import logging
import re
import shutil
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from cast2md.config.settings import get_settings
from cast2md.db.models import Episode, Feed

logger = logging.getLogger(__name__)


def sanitize_filename(name: str, max_length: int = 100) -> str:
    """Sanitize a string for use as a filename.

    Args:
        name: The string to sanitize.
        max_length: Maximum length of the result.

    Returns:
        A safe filename string.
    """
    # Normalize unicode characters
    name = unicodedata.normalize("NFKD", name)
    name = name.encode("ascii", "ignore").decode("ascii")

    # Replace problematic characters with underscores
    name = re.sub(r'[<>:"/\\|?*]', "_", name)

    # Replace multiple spaces/underscores with single underscore
    name = re.sub(r"[\s_]+", "_", name)

    # Remove leading/trailing underscores and dots
    name = name.strip("_.")

    # Truncate if too long
    if len(name) > max_length:
        name = name[:max_length].rstrip("_.")

    return name or "unnamed"


def sanitize_podcast_name(name: str) -> str:
    """Sanitize a podcast name for use as a directory name.

    Args:
        name: The podcast title.

    Returns:
        A safe directory name.
    """
    return sanitize_filename(name, max_length=80)


# Sanitising loses information: "Café" and "Cafe" become the same name, and a
# title without a Latin letter becomes "unnamed". The id behind the separator
# keeps the paths apart. A sanitised name never contains two underscores in a
# row, so "Show__12" can only be feed 12, never a feed titled "Show 12".
ID_SEPARATOR = "__"


def feed_directory_name(feed: Feed) -> str:
    """Name of the directory for the files of a feed: {display_title}__{feed_id}."""
    return f"{sanitize_podcast_name(feed.display_title)}{ID_SEPARATOR}{feed.id}"


def _episode_basename(episode: Episode) -> str:
    """{YYYY-MM-DD}_{title}__{episode_id}, without an extension."""
    date = episode.published_at or datetime.now()
    title = sanitize_filename(episode.title, max_length=80)
    return f"{date:%Y-%m-%d}_{title}{ID_SEPARATOR}{episode.id}"


def _audio_extension(audio_url: str) -> str:
    path = urlparse(audio_url).path.lower()
    for extension in ("mp3", "m4a", "wav", "ogg", "opus"):
        if f".{extension}" in path:
            return extension
    return "mp3"


def get_audio_path(feed: Feed, episode: Episode, audio_url: str) -> Path:
    """Path for the audio file of an episode; the directory is created.

    Files from before the ids keep their old path, so code that needs an
    existing file reads `episode.audio_path`.
    """
    directory = get_settings().storage_path / "audio" / feed_directory_name(feed)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{_episode_basename(episode)}.{_audio_extension(audio_url)}"


def get_transcript_path(feed: Feed, episode: Episode) -> Path:
    """Path for the transcript of an episode; the directory is created.

    As with audio, an existing file is found through `episode.transcript_path`.
    """
    directory = get_settings().storage_path / "transcripts" / feed_directory_name(feed)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{_episode_basename(episode)}.md"


def get_temp_download_path(filename: str) -> Path:
    """Get a temporary path for downloading, a new one for every attempt.

    Args:
        filename: The target filename.

    Returns:
        Path in the temp directory.
    """
    settings = get_settings()
    settings.temp_download_path.mkdir(parents=True, exist_ok=True)
    return settings.temp_download_path / f".downloading_{uuid.uuid4().hex[:8]}_{filename}"


def get_trash_path() -> Path:
    """Get the trash directory path."""
    settings = get_settings()
    return settings.storage_path / "trash"


def new_trash_directory(feed: Feed) -> Path:
    """Path of the trash entry for a feed that is being deleted; not created.

    Structure: {storage_path}/trash/{feed_slug}_{feed_id}_{timestamp}/
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return get_trash_path() / f"{sanitize_podcast_name(feed.display_title)}_{feed.id}_{timestamp}"


def cleanup_old_trash(days: int = 30) -> int:
    """Delete trash entries older than specified days.

    Args:
        days: Delete trash folders older than this many days.

    Returns:
        Number of trash entries deleted.
    """
    trash_path = get_trash_path()
    if not trash_path.exists():
        return 0

    cutoff = datetime.now().timestamp() - (days * 24 * 60 * 60)
    deleted = 0

    for entry in trash_path.iterdir():
        if entry.is_dir() and entry.stat().st_mtime < cutoff:
            shutil.rmtree(entry)
            logger.info(f"Deleted old trash: {entry.name}")
            deleted += 1

    return deleted


def cleanup_orphaned_temp_files(hours: int = 24) -> int:
    """Delete orphaned temporary files older than specified hours.

    Cleans up:
    - preprocess_*.wav - Preprocessing temp files
    - .downloading_* - Incomplete downloads
    - chunk_*.wav - Transcription chunk files

    These files can be orphaned if the server crashes or workers are interrupted.

    Args:
        hours: Delete temp files older than this many hours.

    Returns:
        Number of files deleted.
    """
    settings = get_settings()
    temp_dir = settings.temp_download_path

    if not temp_dir.exists():
        return 0

    cutoff = datetime.now().timestamp() - (hours * 60 * 60)
    deleted = 0

    # Patterns for orphaned temp files
    patterns = ["preprocess_*.wav", ".downloading_*", "chunk_*.wav"]

    for pattern in patterns:
        for file_path in temp_dir.glob(pattern):
            if file_path.is_file():
                try:
                    if file_path.stat().st_mtime < cutoff:
                        file_path.unlink()
                        logger.info(f"Deleted orphaned temp file: {file_path.name}")
                        deleted += 1
                except Exception as e:
                    logger.warning(f"Failed to delete temp file {file_path}: {e}")

    return deleted

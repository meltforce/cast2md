"""Fixture data for the preview instance and scripts/e2e (SEED_FIXTURES=true).

Invented content only. Feed and audio URLs end in example.invalid, so nothing
here can be polled or downloaded.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from cast2md.db.models import EpisodeStatus
from cast2md.db.repository import EpisodeRepository, FeedRepository
from cast2md.search.repository import TranscriptSearchRepository
from cast2md.storage.filesystem import ensure_podcast_directories, get_transcript_path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FixtureEpisode:
    guid: str
    title: str
    description: str
    published_at: datetime
    duration_seconds: int
    status: EpisodeStatus
    transcript: str | None = None
    error: str | None = None


_CONSENSUS = """# Consensus Without Tears

*Language: en (100.0% confidence)*

**[00:00]** Welcome to Fixture Engineering, the show made of test data.

**[00:30]** Today we talk about consensus algorithms and why Postgres does not need one.

**[01:15]** A replicated log is only useful when every replica agrees on its order.

**[02:40]** Postgres streams its write-ahead log, which is a different promise.
"""

_BACKUPS = """# Backups You Have Restored

*Language: en (100.0% confidence)*

**[00:00]** A backup that was never restored is a hope, not a backup.

**[00:45]** We restore a Postgres dump into an empty database and count the rows.
"""

_BREAD = """# Brot und Zeit

*Language: de (100.0% confidence)*

**[00:00]** Willkommen bei Testküche, heute geht es um Sauerteig.

**[00:40]** Der Teig braucht Zeit, Wärme und etwas Geduld.
"""

FIXTURES: list[tuple[str, str, str, list[FixtureEpisode]]] = [
    (
        "https://example.invalid/engineering.xml",
        "Fixture Engineering",
        "Conversations about software that does not exist.",
        [
            FixtureEpisode(
                guid="fixture-consensus",
                title="Consensus Without Tears",
                description="Replicated logs, quorums and the promises a database makes.",
                published_at=datetime(2026, 11, 3, 6, 0),
                duration_seconds=1980,
                status=EpisodeStatus.COMPLETED,
                transcript=_CONSENSUS,
            ),
            FixtureEpisode(
                guid="fixture-backups",
                title="Backups You Have Restored",
                description="Why the restore is the test.",
                published_at=datetime(2026, 10, 20, 6, 0),
                duration_seconds=1500,
                status=EpisodeStatus.COMPLETED,
                transcript=_BACKUPS,
            ),
            FixtureEpisode(
                guid="fixture-new",
                title="An Episode Nobody Queued",
                description="Still waiting for its first job.",
                published_at=datetime(2026, 11, 10, 6, 0),
                duration_seconds=2400,
                status=EpisodeStatus.NEW,
            ),
            FixtureEpisode(
                guid="fixture-failed",
                title="The Download That Failed",
                description="Its audio file is gone.",
                published_at=datetime(2026, 10, 6, 6, 0),
                duration_seconds=2100,
                status=EpisodeStatus.FAILED,
                error="HTTP 404 for the audio file",
            ),
        ],
    ),
    (
        "https://example.invalid/kueche.xml",
        "Testküche",
        "Ein erfundener Podcast über das Backen.",
        [
            FixtureEpisode(
                guid="fixture-brot",
                title="Brot und Zeit",
                description="Sauerteig, Geduld und ein heißer Ofen.",
                published_at=datetime(2026, 11, 1, 8, 0),
                duration_seconds=1260,
                status=EpisodeStatus.COMPLETED,
                transcript=_BREAD,
            ),
        ],
    ),
]


def seed_fixtures(conn: Any) -> int:
    """Write the fixtures into a database that holds no feed.

    Returns the number of episodes written, 0 when any feed exists.
    """
    feeds = FeedRepository(conn)
    if feeds.get_all():
        return 0

    episodes = EpisodeRepository(conn)
    search = TranscriptSearchRepository(conn)
    written = 0
    for url, feed_title, feed_description, fixture_episodes in FIXTURES:
        feed = feeds.create(url=url, title=feed_title, description=feed_description)
        ensure_podcast_directories(feed_title)
        for item in fixture_episodes:
            episode = episodes.create(
                feed_id=feed.id,
                guid=item.guid,
                title=item.title,
                audio_url=f"https://example.invalid/{item.guid}.mp3",
                description=item.description,
                duration_seconds=item.duration_seconds,
                published_at=item.published_at,
            )
            if item.transcript:
                path = get_transcript_path(feed_title, item.title, item.published_at)
                path.write_text(item.transcript, encoding="utf-8")
                episodes.update_transcript_from_download(episode.id, str(path), "podcast2.0:vtt")
                search.index_episode(episode.id, str(path))
            episodes.update_status(episode.id, item.status, item.error)
            written += 1

    logger.info(f"Seeded {written} fixture episodes")
    return written

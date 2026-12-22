"""Web UI views."""

import logging
import re
from datetime import datetime, timedelta
from html import escape, unescape
from itertools import groupby
from pathlib import Path

import bleach
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from cast2md.db.connection import get_db
from cast2md.db.models import EpisodeStatus, JobType
from cast2md.db.repository import (
    EpisodeRepository,
    FeedRepository,
    JobRepository,
)
from cast2md.web.assets import asset_version
from cast2md.web.status_view import (
    build_status_context,
    build_workers,
    build_working_now,
    collect_status_data,
    collect_worker_data,
    worker_names,
)
from cast2md.worker import get_worker_manager

logger = logging.getLogger(__name__)

router = APIRouter(tags=["web"])

# Templates will be configured in main.py
templates: Jinja2Templates = None


def _get_raw_version() -> str:
    """Get version string preserving the original format (e.g., '2026.01').

    Python's importlib.metadata normalizes '2026.01' to '2026.1' per PEP 440,
    but git tags use the zero-padded format. Re-pad the month component.
    """
    import cast2md

    version = cast2md.__version__
    # Re-pad: "2026.1" -> "2026.01", "2026.12" stays "2026.12"
    parts = version.split(".")
    if len(parts) >= 2 and len(parts[1]) == 1:
        parts[1] = parts[1].zfill(2)
    return ".".join(parts)


# How many passages the search page lists under one episode.
MAX_MATCHES_PER_EPISODE = 3

# Allowed HTML tags for shownotes
ALLOWED_TAGS = ["a", "p", "br", "strong", "b", "em", "i", "ul", "ol", "li", "h1", "h2", "h3", "h4"]
ALLOWED_ATTRIBUTES = {"a": ["href", "title", "target"]}


def strip_html(text: str | None) -> str:
    """Reduce HTML to its text."""
    if not text:
        return ""
    # A block ends a word; an inline tag does not.
    clean = re.sub(r"</?(?:p|br|div|li|ul|ol|h[1-6])\b[^>]*>", " ", text, flags=re.I)
    clean = unescape(re.sub(r"<[^>]+>", "", clean))
    return re.sub(r"\s+", " ", clean).strip()


def sanitize_html(text: str | None) -> str:
    """Sanitize HTML to allow only safe tags.

    Allows: a, p, br, strong, b, em, i, ul, ol, li, h1-h4
    """
    if not text:
        return ""
    return bleach.clean(
        text,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        strip=True,
    )


def format_clock(seconds: float | None) -> str:
    """Format a position or length as m:ss, or h:mm:ss from one hour on."""
    if seconds is None:
        return ""
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _transcript_body(content: str) -> str:
    """The transcript without its title and language lines."""
    lines = content.split("\n")
    for index, line in enumerate(lines):
        is_header = line.startswith("#") or (line.startswith("*") and line.endswith("*"))
        if line.strip() and not is_header:
            return "\n".join(lines[index:])
    return ""


def count_transcript_words(content: str) -> int:
    """Count the spoken words, without header, timestamps and speaker names."""
    from cast2md.search.parser import parse_transcript_segments

    segments = parse_transcript_segments(content)
    if segments:
        return sum(len(segment.text.split()) for segment in segments)
    return len(_transcript_body(content).split())


def render_transcript_html(content: str) -> str:
    """Convert transcript markdown to HTML, one `.cue` per segment.

    The speaker stands on its own line where it changes. A transcript without
    timestamps becomes plain paragraphs. The title and the language line are
    left out, because the page shows both itself.

    Args:
        content: Raw transcript markdown content.

    Returns:
        HTML string.
    """
    from cast2md.search.parser import merge_word_level_segments, parse_transcript_segments

    segments = merge_word_level_segments(parse_transcript_segments(content))
    if not segments:
        paragraphs = (para.strip() for para in _transcript_body(content).split("\n\n"))
        return "\n".join(f'<p class="cue-text">{escape(para)}</p>' for para in paragraphs if para)

    html_parts = []
    previous_speaker = None
    for segment in segments:
        start = int(segment.start)
        speaker_html = ""
        if segment.speaker and segment.speaker != previous_speaker:
            speaker_html = f'<b class="who">{escape(segment.speaker)}</b>'
        previous_speaker = segment.speaker
        html_parts.append(
            f'<div class="cue" id="ts-{start}" data-start="{segment.start}">'
            f'<a href="#ts-{start}" class="ts" aria-label="Link to {format_clock(start)}">'
            f"{format_clock(start)}</a>"
            f"<p>{speaker_html}{escape(segment.text)}</p></div>"
        )
    return "\n".join(html_parts)


def timeago(dt) -> str:
    """Convert datetime to human-readable relative time.

    Args:
        dt: datetime object or ISO string.

    Returns:
        Relative time string like "2 h ago", "3 d ago", "Jan 15".
    """
    if dt is None:
        return ""

    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return dt[:10] if len(dt) >= 10 else dt

    now = datetime.now()
    if dt.tzinfo:
        # Make now timezone-aware if dt is
        now = datetime.now(dt.tzinfo)

    diff = now - dt
    seconds = diff.total_seconds()

    if seconds < 60:
        return "just now"
    elif seconds < 3600:
        minutes = int(seconds / 60)
        return f"{minutes} min ago"
    elif seconds < 86400:
        hours = int(seconds / 3600)
        return f"{hours} h ago"
    elif seconds < 604800:  # 7 days
        days = int(seconds / 86400)
        return "yesterday" if days == 1 else f"{days} d ago"
    else:
        # Show date for older items
        return dt.strftime("%b %d")


def format_duration(seconds: int | None) -> str:
    """Format an episode duration compactly for media rows."""
    if not seconds:
        return ""
    hours, remainder = divmod(int(seconds), 3600)
    minutes = remainder // 60
    if hours:
        return f"{hours} h {minutes:02d} min"
    return f"{minutes} min"


def episode_excerpt(text: str | None, length: int = 240) -> str:
    """Create a clean, compact description excerpt for episode lists."""
    plain = strip_html(text)
    boilerplate = r"^(show notes|episode notes|in this episode|on this episode)\s*[:—-]\s*"
    plain = re.sub(boilerplate, "", plain, flags=re.IGNORECASE)
    if len(plain) <= length:
        return plain
    shortened = plain[:length].rsplit(" ", 1)[0]
    return f"{shortened}…"


def format_day(dt) -> str:
    """Return the label of a day: "Monday · December 21", with the year if it is another one."""
    if not dt:
        return "Undated"
    label = f"{dt.strftime('%A · %B')} {dt.day}"
    return label if dt.year == datetime.now(dt.tzinfo).year else f"{label}, {dt.year}"


def group_by_day(items: list[dict]) -> list[tuple[str, list[dict]]]:
    """Split a sorted list of episode items into (day label, items) pairs."""
    grouped = groupby(items, key=lambda item: format_day(item["episode"].published_at))
    return [(day, list(group)) for day, group in grouped]


def group_by_month(items: list[dict]) -> list[tuple[str, list[dict]]]:
    """Split a sorted list of episode items into (month label, items) pairs."""

    def month(item: dict) -> str:
        published_at = item["episode"].published_at
        return published_at.strftime("%B %Y") if published_at else "Undated"

    return [(label, list(group)) for label, group in groupby(items, key=month)]


def format_when(dt) -> str:
    """Return "Tuesday, 07:28" within the last six days, else the date."""
    if not dt:
        return "Undated"
    age = datetime.now(dt.tzinfo) - dt
    if timedelta(0) <= age < timedelta(days=6):
        return dt.strftime("%A, %H:%M")
    return format_date(dt)


def format_date(dt) -> str:
    """Return "Dec 22, 2026"."""
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}" if dt else "Undated"


def source_label(source: str | None) -> str:
    """Name where a transcript came from: `transcript_source` or a key of the source counts."""
    if source and source.startswith(("podcast2.0", "publisher")):
        return "Publisher"
    return {"pocketcasts": "Pocket Casts", "whisper": "Whisper"}.get(source or "", "Unknown")


def highlight_query(text: str | None, query: str) -> str:
    """Escape a search excerpt and mark the words that start with a query term."""
    clean = strip_html(text)
    terms = sorted(set(re.findall(r"[\w'-]+", query)), key=len, reverse=True)
    if not terms:
        return escape(clean)
    pattern = re.compile(r"\b((?:" + "|".join(re.escape(term) for term in terms) + r")\w*)", re.I)
    # Every odd part is a match. Escaping comes after the split, or the query
    # "amp" would mark the inside of an entity.
    return "".join(
        f"<mark>{escape(part)}</mark>" if index % 2 else escape(part)
        for index, part in enumerate(pattern.split(clean))
    )


def _open_jobs() -> int:
    """The number on the Queue tab."""
    with get_db() as conn:
        return JobRepository(conn).count_open()


def _read_transcript(path: str | None) -> str | None:
    """Read a transcript file; None when there is none or it is unreadable."""
    if not path:
        return None
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        logger.warning("Transcript file is unreadable: %s", path)
        return None


def configure_templates(t: Jinja2Templates):
    """Configure templates instance."""
    global templates
    templates = t
    # Add custom filters
    templates.env.filters["strip_html"] = strip_html
    templates.env.filters["sanitize_html"] = sanitize_html
    templates.env.filters["render_transcript"] = render_transcript_html
    templates.env.filters["timeago"] = timeago
    templates.env.filters["duration"] = format_duration
    templates.env.filters["episode_excerpt"] = episode_excerpt
    templates.env.filters["clock"] = format_clock
    templates.env.filters["day"] = format_day
    templates.env.filters["groupby_day"] = group_by_day
    templates.env.filters["groupby_month"] = group_by_month
    templates.env.filters["when"] = format_when
    templates.env.filters["date"] = format_date
    templates.env.filters["source_label"] = source_label
    # Add global template variables - read version from pyproject.toml
    # to preserve the original format (e.g., "2026.01" not Python-normalized "2026.1")
    templates.env.globals["app_version"] = _get_raw_version()
    templates.env.globals["asset_version"] = asset_version()
    templates.env.globals["open_jobs"] = _open_jobs


@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    """Home page - redirect to the episode library."""
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/episodes", status_code=302)


@router.get("/episodes", response_class=HTMLResponse)
def episodes_index(
    request: Request,
    q: str | None = None,
    status: str | None = None,
    page: int = 1,
    per_page: int = 20,
):
    """Cross-feed episode library, newest first."""
    valid_statuses = {"completed", "queued", "failed"}
    status_group = status if status in valid_statuses else None
    page = max(1, page)
    per_page = per_page if per_page in (20, 40, 80) else 20

    with get_db() as conn:
        feed_repo = FeedRepository(conn)
        episode_repo = EpisodeRepository(conn)
        job_repo = JobRepository(conn)
        feeds = feed_repo.get_all()
        status_counts = episode_repo.count_by_status()
        per_feed_counts = episode_repo.count_by_status_per_feed()
        worker_data = collect_worker_data(conn)
        working_now = build_working_now(worker_data)
        raw_items, total = episode_repo.get_library_page(
            query=q,
            status_group=status_group,
            limit=per_page,
            offset=(page - 1) * per_page,
        )
        total_pages = max(1, (total + per_page - 1) // per_page)
        if page > total_pages:
            page = total_pages
            raw_items, total = episode_repo.get_library_page(
                query=q,
                status_group=status_group,
                limit=per_page,
                offset=(page - 1) * per_page,
            )

        queued_count = job_repo.count_by_status().get("queued", 0)

    working_by_episode = {entry["episode"].id: entry for entry in working_now}
    items = [
        {
            "episode": episode,
            "feed_title": feed_title,
            "feed_image_url": feed_image_url,
            "summary": episode_excerpt(episode.description),
            "working": working_by_episode.get(episode.id),
        }
        for episode, feed_title, feed_image_url in raw_items
    ]

    lead = None
    if items and page == 1 and not q and not status_group:
        lead = items.pop(0)
        transcript = _read_transcript(lead["episode"].transcript_path)
        lead["word_count"] = count_transcript_words(transcript) if transcript else 0

    top_feeds = sorted(
        (
            {"feed": feed, "episode_count": sum(per_feed_counts.get(feed.id, {}).values())}
            for feed in feeds
        ),
        key=lambda item: (-item["episode_count"], item["feed"].display_title.casefold()),
    )[:5]
    return templates.TemplateResponse(
        request,
        "episodes.html",
        {
            "request": request,
            "items": items,
            "query": q or "",
            "status_filter": status_group or "all",
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": total_pages,
            "lead": lead,
            "today": datetime.now(),
            "top_feeds": top_feeds,
            "working_now": working_now,
            "queued_count": queued_count,
            "failed_count": status_counts.get(EpisodeStatus.FAILED.value, 0),
            "episode_count": sum(status_counts.values()),
            "transcribed_count": status_counts.get(EpisodeStatus.COMPLETED.value, 0),
            "transcribing_count": status_counts.get(EpisodeStatus.TRANSCRIBING.value, 0),
        },
    )


@router.get("/feeds", response_class=HTMLResponse)
def feeds_index(request: Request, sort: str = "recent"):
    """Feeds page - list all feeds."""
    with get_db() as conn:
        feed_repo = FeedRepository(conn)
        episode_repo = EpisodeRepository(conn)

        feeds = feed_repo.get_all()
        status_counts = episode_repo.count_by_status()
        per_feed_counts = episode_repo.count_by_status_per_feed()
        latest_published = episode_repo.get_latest_published_at_per_feed()
        source_counts = episode_repo.count_by_transcript_source()

        # Add episode counts to feeds
        feeds_with_counts = []
        for feed in feeds:
            feeds_with_counts.append(
                {
                    "feed": feed,
                    "episode_count": sum(per_feed_counts.get(feed.id, {}).values()),
                    "status_counts": per_feed_counts.get(feed.id, {}),
                    "latest_published": latest_published.get(feed.id),
                }
            )

        if sort == "name":
            feeds_with_counts.sort(key=lambda item: item["feed"].display_title.casefold())
        elif sort == "episodes":
            feeds_with_counts.sort(
                key=lambda item: (item["episode_count"], item["feed"].display_title.casefold()),
                reverse=True,
            )
        else:
            sort = "recent"
            feeds_with_counts.sort(
                key=lambda item: item["latest_published"] or item["feed"].created_at,
                reverse=True,
            )

    total_episodes = sum(status_counts.values())
    last_polled = max((feed.last_polled for feed in feeds if feed.last_polled), default=None)

    return templates.TemplateResponse(
        request,
        "feeds.html",
        {
            "request": request,
            "feeds": feeds_with_counts,
            "status_counts": status_counts,
            "total_episodes": total_episodes,
            "source_counts": source_counts,
            "last_polled": last_polled,
            "sort": sort,
        },
    )


@router.get("/feeds/{feed_id}", response_class=HTMLResponse)
def feed_detail(
    request: Request,
    feed_id: int,
    page: int = 1,
    per_page: int = 25,
    q: str | None = None,
    status: str | None = None,
):
    """Feed detail page - show episodes with search and filtering."""
    # Validate per_page
    valid_per_page = [10, 25, 50, 100]
    if per_page not in valid_per_page:
        per_page = 25

    # Validate page
    if page < 1:
        page = 1

    # Parse status filter
    episode_status = None
    if status:
        try:
            episode_status = EpisodeStatus(status)
        except ValueError:
            pass  # Invalid status, ignore

    with get_db() as conn:
        feed_repo = FeedRepository(conn)
        episode_repo = EpisodeRepository(conn)
        job_repo = JobRepository(conn)

        feed = feed_repo.get_by_id(feed_id)
        if not feed:
            return templates.TemplateResponse(
                request,
                "error.html",
                {"request": request, "message": "Feed not found"},
                status_code=404,
            )

        # Count permanent failures
        permanent_failure_count = episode_repo.count_permanent_failures(feed_id)

        # Exclude permanent failures from default view (no status filter active)
        exclude_pf = not q and not episode_status
        total_all = episode_repo.count_by_feed(feed_id, exclude_permanent_failures=exclude_pf)

        offset = (page - 1) * per_page

        # Use search_by_feed if there's a query or status filter
        if q or episode_status:
            episodes, total = episode_repo.search_by_feed(
                feed_id,
                query=q,
                status=episode_status,
                limit=per_page,
                offset=offset,
            )
        else:
            episodes = episode_repo.get_by_feed_paginated(
                feed_id,
                limit=per_page,
                offset=offset,
                exclude_permanent_failures=True,
            )
            total = total_all

        total_pages = max(1, (total + per_page - 1) // per_page)

        # Clamp page to valid range
        if page > total_pages:
            page = total_pages

        # Get transcript source stats for this feed
        source_counts = episode_repo.count_by_transcript_source(feed_id)
        feed_status_counts = episode_repo.get_status_counts_for_feed(feed_id)

        # Count episodes needing transcription (new or needs_audio)
        pending_count = episode_repo.count_by_feed_and_status(feed_id, EpisodeStatus.NEW)
        unavailable_count = episode_repo.count_by_feed_and_status(
            feed_id, EpisodeStatus.NEEDS_AUDIO
        )
        needs_transcription_count = pending_count + unavailable_count

        # Count audio_ready episodes (downloaded but not yet transcribed)
        audio_ready_count = episode_repo.count_by_feed_and_status(
            feed_id, EpisodeStatus.AUDIO_READY
        )

        # Episodes with an open job keep their own state until a worker starts it.
        queued_episode_ids = {
            episode.id
            for episode in episodes
            if any(
                job_repo.has_pending_job(episode.id, job_type)
                for job_type in (JobType.TRANSCRIPT_DOWNLOAD, JobType.DOWNLOAD, JobType.TRANSCRIBE)
            )
        }

        working_by_episode = {
            entry["episode"].id: entry for entry in build_working_now(collect_worker_data(conn))
        }

        feed_items = []
        action_map = {
            EpisodeStatus.NEW: ("download", "Download audio"),
            EpisodeStatus.AWAITING_TRANSCRIPT: ("download", "Download audio"),
            EpisodeStatus.NEEDS_AUDIO: ("download", "Download audio"),
            EpisodeStatus.AUDIO_READY: ("transcribe", "Transcribe"),
            EpisodeStatus.FAILED: ("retry", "Retry"),
        }
        for episode in episodes:
            display_status = (
                "queued"
                if episode.id in queued_episode_ids and episode.status in action_map
                else episode.status.value
            )
            action, action_label = action_map.get(episode.status, (None, None))
            if episode.id in queued_episode_ids or episode.permanent_failure:
                action, action_label = None, None
            feed_items.append(
                {
                    "episode": episode,
                    "summary": episode_excerpt(episode.description),
                    "display_status": display_status,
                    "working": working_by_episode.get(episode.id),
                    "is_queued": episode.id in queued_episode_ids,
                    "has_external_transcript": bool(
                        episode.transcript_url or episode.pocketcasts_transcript_url
                    ),
                    "checkbox_disabled": (
                        episode.status != EpisodeStatus.NEW or episode.id in queued_episode_ids
                    ),
                    "action": action,
                    "action_label": action_label,
                }
            )

    return templates.TemplateResponse(
        request,
        "feed_detail.html",
        {
            "request": request,
            "feed": feed,
            "episodes": episodes,
            "feed_items": feed_items,
            "page": page,
            "per_page": per_page,
            "valid_per_page": valid_per_page,
            "total": total,
            "total_all": total_all,
            "total_pages": total_pages,
            "query": q or "",
            "status_filter": status or "",
            "statuses": [s.value for s in EpisodeStatus],
            "source_counts": source_counts,
            "feed_status_counts": feed_status_counts,
            "queued_episode_ids": queued_episode_ids,
            "needs_transcription_count": needs_transcription_count,
            "audio_ready_count": audio_ready_count,
            "permanent_failure_count": permanent_failure_count,
        },
    )


@router.get("/episodes/{episode_id}", response_class=HTMLResponse)
def episode_detail(
    request: Request,
    episode_id: int,
    # Back navigation params
    back: str | None = None,  # "episodes", "search", "feed", or None
    back_url: str | None = None,  # Path to return to (for search with query)
    # Legacy feed back params (for backwards compatibility)
    q: str | None = None,
    status: str | None = None,
    per_page: int = 25,
    page: int = 1,
):
    """Episode detail page."""
    from cast2md.config.settings import get_settings

    with get_db() as conn:
        episode_repo = EpisodeRepository(conn)
        feed_repo = FeedRepository(conn)

        episode = episode_repo.get_by_id(episode_id)
        if not episode:
            return templates.TemplateResponse(
                request,
                "error.html",
                {"request": request, "message": "Episode not found"},
                status_code=404,
            )

        feed = feed_repo.get_by_id(episode.feed_id)
        working = next(
            (
                entry
                for entry in build_working_now(collect_worker_data(conn))
                if entry["episode"].id == episode.id
            ),
            None,
        )

    transcript_content = _read_transcript(episode.transcript_path)
    settings = get_settings()

    # Build back link info
    back_label = feed.display_title
    back_href = f"/feeds/{feed.id}"

    # The value ends up in an href, so nothing but a path of this app is taken.
    if back_url and (not back_url.startswith("/") or back_url.startswith("//")):
        back_url = None

    if back == "episodes":
        back_label = "Episodes"
        back_href = back_url if back_url else "/episodes"
    elif back == "search":
        back_label = "Search"
        back_href = back_url if back_url else "/search"
    elif back == "feed" or q or status or page != 1:
        # Build feed URL with params
        back_params = []
        if q:
            back_params.append(f"q={q}")
        if status:
            back_params.append(f"status={status}")
        if per_page != 25:
            back_params.append(f"per_page={per_page}")
        if page != 1:
            back_params.append(f"page={page}")
        if back_params:
            back_href = f"/feeds/{feed.id}?{'&'.join(back_params)}"

    return templates.TemplateResponse(
        request,
        "episode_detail.html",
        {
            "request": request,
            "episode": episode,
            "feed": feed,
            "transcript_content": transcript_content,
            "word_count": count_transcript_words(transcript_content) if transcript_content else 0,
            "working": working,
            "back_label": back_label,
            "back_href": back_href,
            # Empty unless the operator configured vimmary; the template hides
            # the button in that case.
            "vimmary_url": settings.vimmary_url.rstrip("/"),
        },
    )


@router.get("/status", response_class=HTMLResponse)
def status_page_redirect(request: Request):
    """Redirect old status URL to admin."""
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/admin", status_code=302)


@router.get("/admin", response_class=HTMLResponse)
def admin_status_page(request: Request):
    """Admin status page - high-level dashboard with worker cards."""
    with get_db() as conn:
        data = collect_status_data(conn)

    context = build_status_context(data, get_worker_manager().get_status())
    return templates.TemplateResponse(request, "status.html", {"request": request, **context})


@router.get("/settings", response_class=HTMLResponse)
def settings_page_redirect(request: Request):
    """Redirect old settings URL to admin."""
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/admin/settings", status_code=302)


@router.get("/admin/settings", response_class=HTMLResponse)
def admin_settings_page(request: Request, tab: str = "general"):
    """Admin settings page."""
    valid_tabs = {"general", "transcription", "models", "nodes", "feeds", "storage"}
    if tab not in valid_tabs:
        tab = "general"
    return templates.TemplateResponse(
        request,
        "settings.html",
        {"request": request, "settings_tab": tab},
    )


@router.get("/queue", response_class=HTMLResponse)
def queue_page_redirect(request: Request, status: str | None = None):
    """Redirect old queue URL to admin."""
    from fastapi.responses import RedirectResponse

    url = "/admin/queue"
    if status:
        url += f"?status={status}"
    return RedirectResponse(url=url, status_code=302)


@router.get("/admin/queue", response_class=HTMLResponse)
def admin_queue_page(request: Request, status: str | None = None):
    """Admin queue management page for viewing and managing all jobs."""
    from cast2md.config.settings import get_settings
    from cast2md.db.models import JobStatus

    stuck_threshold_minutes = get_settings().stuck_threshold_minutes

    with get_db() as conn:
        job_repo = JobRepository(conn)
        episode_repo = EpisodeRepository(conn)
        feed_repo = FeedRepository(conn)

        worker_data = collect_worker_data(conn)

        # Get job counts
        job_counts = job_repo.count_by_status()
        stuck_count = job_repo.count_stuck_jobs(stuck_threshold_minutes)

        # Get jobs based on filter
        if status == "stuck":
            jobs = job_repo.get_stuck_jobs(stuck_threshold_minutes)
        elif status:
            try:
                job_status = JobStatus(status)
                jobs = job_repo.get_all_jobs(status=job_status, limit=100)
            except ValueError:
                jobs = job_repo.get_all_jobs(limit=100)
        else:
            jobs = job_repo.get_all_jobs(limit=100)

        # Build job info with episode and feed details
        job_list = []
        for job in jobs:
            episode = episode_repo.get_by_id(job.episode_id)
            if not episode:
                continue
            feed = feed_repo.get_by_id(episode.feed_id)

            # Calculate runtime
            runtime_seconds = None
            if job.status == JobStatus.RUNNING and job.started_at:
                runtime_seconds = int((datetime.now() - job.started_at).total_seconds())
            is_stuck = job.is_stuck(stuck_threshold_minutes)

            job_list.append(
                {
                    "job": job,
                    "episode": episode,
                    "feed": feed,
                    "is_stuck": is_stuck,
                    "runtime_seconds": runtime_seconds,
                }
            )

    names = worker_names(worker_data.nodes)
    for item in job_list:
        node_id = item["job"].assigned_node_id
        started = item["job"].started_at is not None
        item["worker"] = names.get(node_id, node_id) if node_id or started else None

    return templates.TemplateResponse(
        request,
        "queue.html",
        {
            "request": request,
            "workers": build_workers(worker_data, get_worker_manager().get_status()),
            "jobs": job_list,
            "job_counts": job_counts,
            "stuck_count": stuck_count,
            "current_filter": status or "all",
            "stuck_threshold_minutes": stuck_threshold_minutes,
        },
    )


@router.get("/admin/runpod", response_class=HTMLResponse)
def admin_runpod_page(request: Request):
    """Admin RunPod management page."""
    from cast2md.config.settings import get_settings, reload_settings
    from cast2md.db.repository import RunPodModelRepository
    from cast2md.services.runpod_service import get_runpod_service

    # Reload settings to pick up any runtime changes
    reload_settings()
    settings = get_settings()
    service = get_runpod_service()

    # Get effective server URL/IP (auto-derived from Tailscale if not configured)
    effective_server_url = service.get_effective_server_url()
    effective_server_ip = service.get_effective_server_ip()

    # Get RunPod status
    runpod_status = {
        "available": service.is_available(),
        "enabled": service.is_enabled(),
        "can_create": False,
        "can_create_reason": "",
        "max_pods": settings.runpod_max_pods,
        "active_pods": [],
        "setup_states": [],
        "server_url": effective_server_url,
        "server_ip": effective_server_ip,
    }

    if service.is_available():
        can_create, reason = service.can_create_pod()
        runpod_status["can_create"] = can_create
        runpod_status["can_create_reason"] = reason
        active_pods = service.list_pods()
        runpod_status["active_pods"] = [
            {
                "id": p.id,
                "name": p.name,
                "status": p.status,
                "gpu_type": p.gpu_type,
                "created_at": p.created_at,
            }
            for p in active_pods
        ]
        # Include all setup_states - template will filter out duplicates from active_pods
        runpod_status["setup_states"] = [
            {
                "instance_id": s.instance_id,
                "pod_id": s.pod_id,
                "pod_name": s.pod_name,
                "ts_hostname": s.ts_hostname,
                "node_name": s.node_name,
                "gpu_type": s.gpu_type,
                "phase": s.phase.value,
                "message": s.message,
                "error": s.error,
                "host_ip": s.host_ip,
            }
            for s in service.get_setup_states()
        ]

    # Get transcribe queue count (only transcription jobs - what GPU workers handle)
    with get_db() as conn:
        job_repo = JobRepository(conn)
        transcribe_queued = job_repo.count_by_status(JobType.TRANSCRIBE).get("queued", 0)

    # Get GPU types for settings dropdown (with pricing)
    gpu_types = []
    if service.is_available():
        raw_gpus = service.get_available_gpus()
        if raw_gpus:
            gpu_types = [
                {
                    "id": g["id"],
                    "display_name": g["display_name"],
                    "memory_gb": g.get("memory_gb"),
                    "price_hr": g.get("price_hr"),
                }
                for g in raw_gpus
            ]

    # Fallback GPU types if API unavailable (no pricing)
    if not gpu_types:
        gpu_types = [
            {
                "id": "NVIDIA GeForce RTX 4090",
                "display_name": "RTX 4090",
                "memory_gb": 24,
                "price_hr": None,
            },
            {
                "id": "NVIDIA GeForce RTX 3090",
                "display_name": "RTX 3090",
                "memory_gb": 24,
                "price_hr": None,
            },
            {
                "id": "NVIDIA RTX A4000",
                "display_name": "RTX A4000",
                "memory_gb": 16,
                "price_hr": None,
            },
            {
                "id": "NVIDIA GeForce RTX 4080",
                "display_name": "RTX 4080",
                "memory_gb": 16,
                "price_hr": None,
            },
            {"id": "NVIDIA L4", "display_name": "L4", "memory_gb": 24, "price_hr": None},
        ]

    # Get pod run history and stats
    pod_runs = service.get_pod_runs(limit=10) if service.is_available() else []
    pod_run_stats = service.get_pod_run_stats(days=30) if service.is_available() else {}

    # Get transcription models from database
    model_repo = RunPodModelRepository(conn)
    model_repo.seed_defaults()
    transcription_models = [
        {"id": m.id, "display_name": m.display_name, "backend": m.backend}
        for m in model_repo.get_all(enabled_only=True)
    ]

    return templates.TemplateResponse(
        request,
        "runpod.html",
        {
            "request": request,
            "runpod_status": runpod_status,
            "settings": settings,
            "transcribe_queued": transcribe_queued,
            "gpu_types": gpu_types,
            "transcription_models": transcription_models,
            "pod_runs": pod_runs,
            "pod_run_stats": pod_run_stats,
        },
    )


@router.get("/search", response_class=HTMLResponse)
def transcript_search_page(
    request: Request,
    q: str | None = None,
    feed_id: str | None = None,
    mode: str = "hybrid",
    page: int = 1,
    per_page: int = 20,
):
    """Unified search page for episodes and transcripts.

    Supports three search modes:
    - hybrid: Combines keyword and semantic search using RRF
    - keyword: Traditional FTS5 full-text search
    - semantic: Vector similarity search for conceptual matching
    """
    from cast2md.search.repository import (
        HybridSearchResponse,
        SemanticSearchUnavailableError,
        TranscriptSearchRepository,
    )

    # Validate mode
    valid_modes = ("hybrid", "keyword", "semantic")
    if mode not in valid_modes:
        mode = "hybrid"

    # Convert feed_id to int or None (handles empty string from form)
    feed_id_int: int | None = None
    if feed_id and feed_id.strip():
        try:
            feed_id_int = int(feed_id)
        except ValueError:
            pass

    results = []
    total = 0
    total_pages = 1
    index_stats = {
        "total_segments": 0,
        "indexed_episodes": 0,
        "embedded_episodes": 0,
    }
    feeds = []
    actual_mode = mode
    recent_transcripts = []
    search_items = []

    with get_db() as conn:
        feed_repo = FeedRepository(conn)
        episode_repo = EpisodeRepository(conn)
        search_repo = TranscriptSearchRepository(conn)

        # Get all feeds for dropdown
        feeds = feed_repo.get_all()

        # Get index stats including semantic search stats
        index_stats = {
            "total_segments": search_repo.get_indexed_count(),
            "indexed_episodes": len(search_repo.get_indexed_episodes()),
            "embedded_episodes": len(search_repo.get_embedded_episodes()),
        }

        # Perform hybrid search if query provided
        if q:
            offset = (page - 1) * per_page
            try:
                response = search_repo.hybrid_search(
                    query=q,
                    feed_id=feed_id_int,
                    limit=per_page,
                    offset=offset,
                    mode=mode,  # type: ignore[arg-type]
                )
            except SemanticSearchUnavailableError as e:
                logger.warning(f"Semantic search is unavailable: {e}")
                response = HybridSearchResponse(query=q, total=0, mode="none", results=[])
            results = response.results
            total = response.total
            actual_mode = response.mode
            total_pages = max(1, (total + per_page - 1) // per_page)

            episodes_by_id = episode_repo.get_by_ids([result.episode_id for result in results])
            feed_images = {feed.id: feed.image_url for feed in feeds}
            grouped: dict[int, dict] = {}
            for result in results:
                episode = episodes_by_id.get(result.episode_id)
                if not episode:
                    continue
                item = grouped.setdefault(
                    result.episode_id,
                    {
                        "episode": episode,
                        "feed_title": result.feed_title,
                        "feed_image_url": feed_images.get(result.feed_id),
                        "matches": [],
                    },
                )
                if len(item["matches"]) < MAX_MATCHES_PER_EPISODE:
                    # A negative start is a match in the title or the show notes.
                    in_transcript = result.segment_start >= 0
                    excerpt = result.text if in_transcript else episode.description
                    item["matches"].append(
                        {
                            "seconds": int(result.segment_start) if in_transcript else None,
                            "speaker": result.speaker,
                            "html": highlight_query(episode_excerpt(excerpt, 320), q),
                        }
                    )
            search_items = list(grouped.values())
        else:
            # No query - show recent transcripts for empty state
            recent_transcripts = episode_repo.get_recent_transcribed_episodes(limit=10)

    return templates.TemplateResponse(
        request,
        "search.html",
        {
            "request": request,
            "query": q or "",
            "feed_id": feed_id_int,
            "feeds": feeds,
            "results": results,
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": total_pages,
            "index_stats": index_stats,
            "mode": mode,
            "actual_mode": actual_mode,
            "recent_transcripts": recent_transcripts,
            "search_items": search_items,
        },
    )

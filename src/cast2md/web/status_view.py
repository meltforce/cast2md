"""View model for the status page and the worker figures on other pages.

Split into two halves on purpose. The `collect_*` functions perform the
repository reads and touch nothing else; the `build_*` functions derive the
template context from that data plus the worker manager's status and touch no
database. The second half is therefore testable without one, which the route it
came from was not.
"""

from dataclasses import dataclass, field
from typing import Any

from cast2md.db.models import Episode, Job, JobType, TranscriberNode
from cast2md.db.repository import (
    EpisodeRepository,
    FeedRepository,
    JobRepository,
    TranscriberNodeRepository,
)
from cast2md.db.sql import Connection
from cast2md.search.repository import TranscriptSearchRepository


@dataclass
class RunningJob:
    """A running job together with the episode it belongs to."""

    job: Job
    episode: Episode


@dataclass
class WorkerData:
    """The running jobs and the nodes they may run on."""

    running_downloads: list[RunningJob] = field(default_factory=list)
    running_transcriptions: list[RunningJob] = field(default_factory=list)
    running_transcript_downloads: list[RunningJob] = field(default_factory=list)
    nodes: list[TranscriberNode] = field(default_factory=list)


@dataclass
class StatusData:
    """Everything the status page reads from the database."""

    status_counts: dict[str, int]
    search_stats: dict[str, int]
    feed_count: int
    performance_stats: dict[str, Any]
    workers: WorkerData = field(default_factory=WorkerData)


def _calc_throughput(audio_minutes: int, processing_seconds: int) -> float:
    """Audio minutes produced per wall-clock minute of processing."""
    if processing_seconds <= 0:
        return 0.0
    wall_clock_minutes = processing_seconds / 60
    return round(audio_minutes / wall_clock_minutes, 1) if wall_clock_minutes > 0 else 0.0


def _pair_with_episodes(jobs: list[Job], episodes: dict[int, Episode]) -> list[RunningJob]:
    """Pair each job with its episode, dropping jobs whose episode is gone."""
    return [
        RunningJob(job=job, episode=episodes[job.episode_id])
        for job in jobs
        if job.episode_id in episodes
    ]


def collect_worker_data(conn: Connection) -> WorkerData:
    """Read the running jobs, their episodes and the registered nodes."""
    job_repo = JobRepository(conn)
    downloads = job_repo.get_running_jobs(JobType.DOWNLOAD)
    transcriptions = job_repo.get_running_jobs(JobType.TRANSCRIBE)
    transcript_downloads = job_repo.get_running_jobs(JobType.TRANSCRIPT_DOWNLOAD)

    # One query for all three lists, rather than a get_by_id per job.
    all_jobs = downloads + transcriptions + transcript_downloads
    episodes = EpisodeRepository(conn).get_by_ids([job.episode_id for job in all_jobs])

    return WorkerData(
        running_downloads=_pair_with_episodes(downloads, episodes),
        running_transcriptions=_pair_with_episodes(transcriptions, episodes),
        running_transcript_downloads=_pair_with_episodes(transcript_downloads, episodes),
        nodes=TranscriberNodeRepository(conn).get_all(),
    )


def collect_status_data(conn: Connection) -> StatusData:
    """Read everything the status page needs from one connection.

    Args:
        conn: Open database connection; the caller owns the block.

    Returns:
        The raw figures, with no derivation applied.
    """
    job_repo = JobRepository(conn)
    search_repo = TranscriptSearchRepository(conn)

    hour_stats = job_repo.get_completed_jobs_stats(hours=1, job_type=JobType.TRANSCRIBE)
    hour_audio = job_repo.get_audio_minutes_processed(hours=1)
    day_stats = job_repo.get_completed_jobs_stats(hours=24, job_type=JobType.TRANSCRIBE)
    day_audio = job_repo.get_audio_minutes_processed(hours=24)

    return StatusData(
        status_counts=EpisodeRepository(conn).count_by_status(),
        search_stats={
            "indexed_episodes": len(search_repo.get_indexed_episodes()),
            "embedded_episodes": len(search_repo.get_embedded_episodes()),
        },
        feed_count=len(FeedRepository(conn).get_all()),
        performance_stats={
            "hour_throughput": _calc_throughput(hour_audio, hour_stats["total_duration_seconds"]),
            "hour_episodes": hour_stats["count"],
            "day_throughput": _calc_throughput(day_audio, day_stats["total_duration_seconds"]),
            "day_episodes": day_stats["count"],
        },
        workers=collect_worker_data(conn),
    )


def _is_local(node_id: str | None) -> bool:
    return not node_id or node_id == "local"


def worker_names(nodes: list[TranscriberNode]) -> dict[str | None, str]:
    """Map a job's assigned_node_id to the name the pages show."""
    return {None: "server", "": "server", "local": "server"} | {n.id: n.name for n in nodes}


def build_working_now(data: WorkerData) -> list[dict]:
    """The transcriptions in progress, one entry per worker.

    A node also holds the jobs it has prefetched, and they count as running;
    the oldest one is the job it works on.
    """
    names = worker_names(data.nodes)
    # MLX reports no intermediate progress, so showing 0 would mislead.
    without_progress = {n.id for n in data.nodes if n.whisper_backend in ("mlx", "auto")}
    seen = set()
    entries = []
    for item in data.running_transcriptions:
        node_id = None if _is_local(item.job.assigned_node_id) else item.job.assigned_node_id
        if node_id in seen:
            continue
        seen.add(node_id)
        entries.append(
            {
                "episode": item.episode,
                "node_id": node_id,
                "worker": names.get(node_id, node_id),
                "progress": None if node_id in without_progress else item.job.progress_percent,
            }
        )
    return entries


def build_workers(data: WorkerData, queue_status: dict) -> list[dict]:
    """Every worker with its state: the server's transcriber, the nodes, the downloads.

    Args:
        data: Running jobs and nodes read by collect_worker_data.
        queue_status: The worker manager's live status dict.

    Returns:
        One dict per worker with name, model, state, online, progress,
        last_heartbeat (nodes only) and is_node.
    """
    busy = {entry["node_id"]: entry for entry in build_working_now(data)}

    def entry(
        name: str, model: str, idle_state: str, online: bool, job: dict | None = None, **extra: Any
    ) -> dict:
        return {
            "name": name,
            "model": model,
            "state": "busy" if job else idle_state,
            "online": online or job is not None,
            "progress": job["progress"] if job else None,
            "last_heartbeat": None,
            "is_node": False,
            **extra,
        }

    running = queue_status["running"]
    if not running:
        server_state = "stopped"
    elif queue_status.get("transcribe_workers_standby", False):
        server_state = "standby"
    else:
        server_state = "idle"
    workers = [entry("server", "transcription", server_state, running, busy.get(None))]

    if queue_status.get("distributed_enabled"):
        workers += [
            entry(
                node.name,
                node.whisper_model or "default model",
                node.status.value,
                node.status.value != "offline",
                busy.get(node.id),
                last_heartbeat=node.last_heartbeat,
                is_node=True,
            )
            for node in data.nodes
        ]

    downloads = len(data.running_downloads) + len(data.running_transcript_downloads)
    workers.append(
        entry(
            "downloads",
            "audio and transcripts",
            f"{downloads} running" if downloads else ("idle" if running else "stopped"),
            running,
        )
    )
    return workers


def build_status_context(data: StatusData, queue_status: dict) -> dict:
    """Derive the status.html template context. Touches no database.

    Args:
        data: Figures read by collect_status_data.
        queue_status: The worker manager's live status dict.

    Returns:
        Template context, without the request key the route adds.
    """
    return {
        "status_counts": data.status_counts,
        "feed_count": data.feed_count,
        "queue_status": queue_status,
        "working_now": build_working_now(data.workers),
        "workers": build_workers(data.workers, queue_status),
        "search_stats": data.search_stats,
        "performance_stats": data.performance_stats,
    }

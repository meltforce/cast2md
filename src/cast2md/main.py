"""FastAPI application entry point."""

import logging
import signal
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from cast2md import __version__
from cast2md.api.episodes import router as episodes_router
from cast2md.api.feeds import router as feeds_router
from cast2md.api.itunes import router as itunes_router
from cast2md.api.nodes import router as nodes_router
from cast2md.api.queue import router as queue_router
from cast2md.api.runpod import router as runpod_router
from cast2md.api.search import router as search_router
from cast2md.api.settings import router as settings_router
from cast2md.api.system import healthz_router
from cast2md.api.system import router as system_router
from cast2md.config.settings import get_settings
from cast2md.db.connection import close_pool, init_db
from cast2md.mcp.server import create_server as create_mcp_server
from cast2md.mcp.server import http_app as mcp_http_app
from cast2md.scheduler import start_scheduler, stop_scheduler
from cast2md.web.views import configure_templates
from cast2md.web.views import router as web_router
from cast2md.worker import get_worker_manager

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


def reset_orphaned_jobs():
    """Reset any jobs left in 'running' state from previous server run.

    On server startup, any jobs marked as 'running' are orphaned since
    no workers are actively processing them yet. Reset them to 'queued'
    so they can be picked up by workers.
    """
    from cast2md.db.connection import get_db
    from cast2md.db.repository import JobRepository

    with get_db() as conn:
        job_repo = JobRepository(conn)
        requeued, failed = job_repo.reset_running_jobs()
        if requeued > 0 or failed > 0:
            logger.info(f"Reset orphaned jobs: {requeued} requeued, {failed} failed (max attempts)")


def queue_missing_embeddings():
    """Queue embedding jobs for episodes that have transcripts but no embeddings.

    Runs in a thread of its own after every start, so its duration does not
    delay the server.
    """
    from cast2md.db.connection import get_db
    from cast2md.db.repository import JobRepository
    from cast2md.search.embeddings import is_embeddings_available

    try:
        if not is_embeddings_available():
            logger.info(
                "Embeddings not available (sentence-transformers not installed), skipping backfill"
            )
            return
        with get_db() as conn:
            queued = JobRepository(conn).queue_missing_embeddings()
        if queued > 0:
            logger.info(f"Queued {queued} embedding jobs for backfill")
    except Exception:
        logger.exception("Embedding backfill failed; the next start tries again")


def setup_signal_handlers():
    """Setup signal handlers for graceful shutdown.

    Ensures SIGTERM/SIGINT trigger FastAPI lifespan shutdown.
    """

    def handle_signal(signum, frame):
        sig_name = signal.Signals(signum).name
        # Use print to ensure message appears before exit
        print(f"Received {sig_name}, initiating shutdown...", flush=True)
        # Raise SystemExit to trigger FastAPI lifespan shutdown
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler."""
    # Startup
    logger.info("Starting cast2md...")

    # Setup signal handlers for graceful shutdown
    setup_signal_handlers()

    settings = get_settings()
    settings.ensure_directories()

    # Initialize database
    init_db()
    logger.info("Database initialized")

    # Cleanup old trash and orphaned temp files
    from cast2md.storage.filesystem import cleanup_old_trash, cleanup_orphaned_temp_files

    deleted = cleanup_old_trash(days=30)
    if deleted > 0:
        logger.info(f"Cleaned up {deleted} old trash entries")

    deleted = cleanup_orphaned_temp_files(hours=24)
    if deleted > 0:
        logger.info(f"Cleaned up {deleted} orphaned temp files")

    # Cleanup orphaned RunPod nodes (from pods that terminated without notifying server)
    try:
        from cast2md.services.runpod_service import get_runpod_service

        runpod_service = get_runpod_service()
        if runpod_service.is_available():
            deleted = runpod_service.cleanup_orphaned_nodes()
            if deleted > 0:
                logger.info(f"Cleaned up {deleted} orphaned RunPod nodes")
    except Exception as e:
        logger.warning(f"Failed to cleanup orphaned RunPod nodes: {e}")

    # Reset any orphaned jobs from previous run
    reset_orphaned_jobs()

    worker_manager = get_worker_manager()
    if settings.seed_fixtures:
        # The fixture feeds cannot be polled, and their jobs would only fail.
        from cast2md.db.connection import get_db
        from cast2md.fixtures import seed_fixtures

        with get_db() as conn:
            seed_fixtures(conn)
        logger.info("SEED_FIXTURES is set: workers and scheduler stay off")
    else:
        # Start scheduler
        start_scheduler(interval_minutes=60)

        # Start workers
        worker_manager.start()
        logger.info("Workers started")

        threading.Thread(
            target=queue_missing_embeddings, name="embedding-backfill", daemon=True
        ).start()

    # Start MCP session manager (must be running for Streamable HTTP to work)
    async with _mcp_server.session_manager.run():
        logger.info("MCP server started at /mcp")
        yield

    # Shutdown
    logger.info("Shutting down cast2md...")
    worker_manager.stop()
    logger.info("Workers stopped")
    stop_scheduler()
    close_pool()
    logger.info("Shutdown complete")


# Create FastAPI app
app = FastAPI(
    title="cast2md",
    description="Podcast transcription service",
    version=__version__,
    lifespan=lifespan,
)

# Configure templates
templates_path = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(templates_path))
configure_templates(templates)

# Mount static files if directory exists
static_path = Path(__file__).parent / "static"
if static_path.exists():
    app.mount("/static", StaticFiles(directory=str(static_path)), name="static")

    # The manifest file lives under static/ but is served from the root, so its
    # default scope covers the whole app rather than /static/.
    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def manifest() -> FileResponse:
        return FileResponse(
            static_path / "manifest.webmanifest",
            media_type="application/manifest+json",
        )


# Include routers
app.include_router(feeds_router)
app.include_router(episodes_router)
app.include_router(itunes_router)
app.include_router(nodes_router)
app.include_router(queue_router)
app.include_router(runpod_router)
app.include_router(search_router)
app.include_router(settings_router)
app.include_router(system_router)
app.include_router(healthz_router)
app.include_router(web_router)

# Mount MCP server (Streamable HTTP) at /mcp. The call stays here rather than
# moving up with its import: it mounts onto `app`, so every include_router
# above has to have run first.
_mcp_server = create_mcp_server(skip_db_init=True)
_mcp_http_app = mcp_http_app(_mcp_server)
app.mount("", _mcp_http_app)


def run_server(host: str = "0.0.0.0", port: int = 8000, reload: bool = False):
    """Run the server with uvicorn."""
    import uvicorn

    uvicorn.run(
        "cast2md.main:app",
        host=host,
        port=port,
        reload=reload,
    )


if __name__ == "__main__":
    run_server()

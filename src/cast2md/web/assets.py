"""The static files shared by the server's UI and the node's."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path

STATIC_PATH = Path(__file__).parent.parent / "static"
TEMPLATES_PATH = Path(__file__).parent.parent / "templates"


@lru_cache(maxsize=1)
def asset_version() -> str:
    """Query string for the stylesheet and script links.

    A hash of the content, because the app version stays the same between two
    deploys and a browser would keep the old file.
    """
    digest = sha256()
    for name in ("cast2md.css", "cast2md.js"):
        digest.update((STATIC_PATH / name).read_bytes())
    return digest.hexdigest()[:10]

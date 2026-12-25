"""The images named in the example compose file and on the installation page."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
PAGES = ["compose.example.yml", "docs/installation/docker.md"]


def images(path: str) -> list[str]:
    return re.findall(r"^\s*image:\s*(\S+)", (ROOT / path).read_text(), re.MULTILINE)


@pytest.mark.parametrize("path", PAGES)
def test_the_database_image_is_a_pinned_debian_12_tag(path):
    """Would catch a tag that moves to another Debian release: its glibc sorts text
    differently, which breaks the text indexes of an existing installation.

    The two files need not carry the same version, because Renovate updates only
    the compose file."""
    databases = [i for i in images(path) if i.startswith("pgvector/pgvector:")]
    assert len(databases) == 1
    assert re.fullmatch(r"pgvector/pgvector:\d+\.\d+\.\d+-pg16-bookworm", databases[0])


@pytest.mark.parametrize("path", PAGES)
def test_the_app_image_is_the_one_a_release_publishes(path):
    """Would catch an image name that releases no longer publish; the installation
    page named one on Docker Hub that was eleven months old."""
    release = (ROOT / ".github/workflows/release.yml").read_text()
    published = re.search(r"^\s*(\S+/cast2md):latest$", release, re.MULTILINE).group(1)
    apps = [i for i in images(path) if "/cast2md" in i]
    assert [i.split(":")[0] for i in apps] == [published]

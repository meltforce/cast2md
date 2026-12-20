"""Tests for the /api/health build identity.

CI's deploy-gate reads the `build` field to confirm that the commit it just
deployed is the one serving. If the field disappears or stops reflecting
CAST2MD_BUILD_VERSION, that check silently degrades to "something answers" --
which is the state it was written to replace.
"""

import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    """A TestClient whose app sees whatever CAST2MD_BUILD_VERSION the test sets."""

    def _build(value: str | None):
        if value is None:
            monkeypatch.delenv("CAST2MD_BUILD_VERSION", raising=False)
        else:
            monkeypatch.setenv("CAST2MD_BUILD_VERSION", value)
        main = importlib.import_module("cast2md.main")
        return TestClient(main.app)

    return _build


def test_health_reports_the_build_env_var(client):
    """The value CI passes as VERSION comes back out of /api/health."""
    response = client("edge-0123456789abcdef0123456789abcdef01234567").get("/api/health")

    # 503 is a valid outcome here (storage or database may be unavailable in a
    # bare environment); the build field is reported either way.
    assert response.json()["build"] == "edge-0123456789abcdef0123456789abcdef01234567"


def test_health_build_defaults_to_dev(client):
    """Outside a CI-built image the field is present and reads 'dev'."""
    assert client(None).get("/api/health").json()["build"] == "dev"


def test_health_carries_the_sha_as_a_json_string(client):
    """pipeline-deploy (homelab repo) greps the body for the quoted commit SHA."""
    sha = "0123456789abcdef0123456789abcdef01234567"
    assert f'"{sha}"' in client(sha).get("/api/health").text


def test_healthz_reports_status_and_build_sha(client, monkeypatch):
    """`/healthz` answers the meltforce convention: status and the commit SHA."""
    sha = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setenv("BUILD_SHA", sha)
    response = client(None).get("/healthz")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok", "sha": sha}


def test_healthz_sha_defaults_to_dev(client, monkeypatch):
    monkeypatch.delenv("BUILD_SHA", raising=False)
    assert client(None).get("/healthz").json() == {"status": "ok", "sha": "dev"}

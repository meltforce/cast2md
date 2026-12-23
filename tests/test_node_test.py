"""The node test in the settings: it reports the last heartbeat."""

import importlib
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from cast2md.db.repository import TranscriberNodeRepository
from cast2md.distributed.coordinator import RemoteTranscriptionCoordinator


@pytest.fixture
def client(db_conn):
    return TestClient(importlib.import_module("cast2md.main").app)


@pytest.fixture
def coordinator(monkeypatch):
    coordinator = RemoteTranscriptionCoordinator()
    monkeypatch.setattr(coordinator, "_node_heartbeats", {})
    monkeypatch.setattr(coordinator, "_heartbeat_timeout_seconds", 60)
    monkeypatch.setattr("cast2md.api.nodes.get_coordinator", lambda: coordinator)
    return coordinator


@pytest.fixture
def repo(db_conn):
    repo = TranscriberNodeRepository(db_conn)
    repo.delete("node-t")
    repo.create("node-t", "Mac Mini", "http://localhost:8001", "key")
    yield repo
    repo.delete("node-t")


def ago(**kwargs):
    return datetime.now() - timedelta(**kwargs)


def run(client):
    response = client.post("/api/nodes/node-t/test")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_recent_heartbeat_in_memory_counts_before_the_database(client, repo, coordinator):
    repo.update_heartbeat("node-t", ago(minutes=5))
    coordinator._node_heartbeats["node-t"] = ago(seconds=12)
    result = run(client)
    assert result["online"] is True
    assert result["message"].startswith("Node 'Mac Mini' is online, last heartbeat 1")


def test_the_database_counts_after_a_server_restart(client, repo, coordinator):
    repo.update_heartbeat("node-t", ago(seconds=20))
    assert run(client)["online"] is True


def test_an_old_heartbeat_is_offline(client, repo, coordinator):
    repo.update_heartbeat("node-t", ago(hours=3))
    assert run(client) == {
        "online": False,
        "message": "Node 'Mac Mini' is offline, last heartbeat 3 h ago",
    }


def test_a_node_without_a_heartbeat_is_offline(client, repo, coordinator):
    repo.conn.cursor().execute(
        "UPDATE transcriber_node SET last_heartbeat = NULL WHERE id = 'node-t'"
    )
    repo.conn.commit()
    result = run(client)
    assert result["online"] is False
    assert "has not sent a heartbeat" in result["message"]


def test_the_server_does_not_call_the_node(client, repo, coordinator, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("the server called the node")

    monkeypatch.setattr(httpx, "get", fail)
    coordinator.record_heartbeat("node-t")
    assert run(client)["online"] is True


def test_an_unknown_node_is_404(client, coordinator):
    assert client.post("/api/nodes/no-such-node/test").status_code == 404

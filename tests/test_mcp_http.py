"""The MCP endpoint as a client sees it, over HTTP."""

import json

import pytest
from fastapi.testclient import TestClient

HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    # Not a loopback name: that is how a client behind the reverse proxy arrives.
    "Host": "cast2md.example.net",
}


@pytest.fixture(scope="module")
def client():
    from cast2md.main import _mcp_server, mcp_http_app

    # A fresh app: the session manager of the one main.py mounts runs only once.
    with TestClient(mcp_http_app(_mcp_server)) as c:
        yield c


def call(client, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    response = client.post("/mcp", headers=HEADERS, json=body)
    assert response.status_code == 200, response.text
    text = response.text
    if response.headers["content-type"].startswith("text/event-stream"):
        text = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
    return json.loads(text)["result"]


def test_a_client_on_the_2025_protocol_connects_through_the_proxy(client):
    """Would catch DNS rebinding protection refusing the proxy's host name, and
    an SDK update that drops the protocol version today's clients speak."""
    result = call(
        client,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    )
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"]["name"] == "cast2md"
    assert "transcript" in result["instructions"]


def test_tools_and_resources_are_listed_without_a_session(client):
    """Would catch the endpoint requiring a session, which breaks clients after
    each deploy, and tools or resources that are no longer registered."""
    tools = {t["name"] for t in call(client, "tools/list")["tools"]}
    assert {"search", "queue_episode", "get_queue_status"} <= tools
    assert len(tools) == 13
    resources = {str(r["uri"]) for r in call(client, "resources/list")["resources"]}
    assert resources == {"cast2md://feeds", "cast2md://status"}
    templates = call(client, "resources/templates/list")["resourceTemplates"]
    assert {t["uriTemplate"] for t in templates} == {
        "cast2md://feeds/{feed_id}",
        "cast2md://episodes/{episode_id}",
        "cast2md://episodes/{episode_id}/transcript",
    }


def test_a_tool_and_a_resource_answer(client, db_conn):
    """Would catch a handler that is registered but fails when it is called, as
    cast2md://status did on every call after the move from SQLite to Postgres."""
    result = call(client, "tools/call", {"name": "get_queue_status", "arguments": {}})
    assert not result.get("isError"), result
    assert result["content"][0]["type"] == "text"
    contents = call(client, "resources/read", {"uri": "cast2md://status"})["contents"]
    assert "Total Feeds" in contents[0]["text"]

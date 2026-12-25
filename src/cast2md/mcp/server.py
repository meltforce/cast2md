"""MCP server setup."""

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

# DNS rebinding protection is off: the server is behind Tailscale.
TRANSPORT_SECURITY = TransportSecuritySettings(enable_dns_rebinding_protection=False)

# Module-level server instance - will be configured before tools/resources import
mcp: MCPServer = None  # type: ignore


def create_server(skip_db_init: bool = False) -> MCPServer:
    """Create and configure the MCP server instance.

    Args:
        skip_db_init: Skip database initialization (when mounted inside FastAPI app).

    Returns:
        Configured MCPServer instance with tools and resources registered.
    """
    global mcp

    mcp = MCPServer(
        name="cast2md",
        instructions="""Podcast transcription service. Search transcripts, manage feeds, and queue episodes for processing.

IMPORTANT: When an episode was mentioned earlier in the conversation, use its ID directly with the cast2md://episodes/{id}/transcript resource instead of searching again. Search results include episode IDs for this purpose.""",
    )

    # Only initialize database in local mode (not when using remote API)
    if not skip_db_init:
        from cast2md.mcp.client import is_remote_mode

        if not is_remote_mode():
            from cast2md.db.connection import init_db

            init_db()

    # Import tools and resources to register them
    # These modules use @mcp.tool() and @mcp.resource() decorators
    from cast2md.mcp import (
        resources,  # noqa: F401
        tools,  # noqa: F401
    )

    return mcp


def http_app(server: MCPServer) -> Starlette:
    """The Streamable HTTP app serving `server` at /mcp, without session tracking."""
    return server.streamable_http_app(stateless_http=True, transport_security=TRANSPORT_SECURITY)


def run_stdio():
    """Run the MCP server with stdio transport."""
    server = create_server()
    server.run(transport="stdio")


def run_sse(host: str = "0.0.0.0", port: int = 8080):
    """Run the MCP server with SSE/HTTP transport.

    Args:
        host: Host to bind to.
        port: Port to bind to.
    """
    server = create_server()
    server.run(transport="sse", host=host, port=port, transport_security=TRANSPORT_SECURITY)

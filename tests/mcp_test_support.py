"""MCP request context for direct tool tests."""

from unittest.mock import Mock

from mcp.server.mcpserver import Context, MCPServer
from starlette.datastructures import Headers

mcp_app = MCPServer("duckdb-mcp-test")


def bearer_context(token: str) -> Context:
    return Mock(spec=Context, headers=Headers({"Authorization": f"Bearer {token}"}))

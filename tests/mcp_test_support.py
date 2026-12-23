"""MCP request context for direct tool tests."""

from unittest.mock import Mock

from mcp.server.mcpserver import Context
from starlette.datastructures import Headers


def bearer_context(token: str) -> Context:
    return Mock(spec=Context, headers=Headers({"Authorization": f"Bearer {token}"}))

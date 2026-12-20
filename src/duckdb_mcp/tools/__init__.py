"""MCP tools package — holds `list_connections`, `query`, and `execute`.

Ticket #1 mounts the MCP server with no tools. Tools come in later tickets.
"""

from mcp.server.mcpserver import MCPServer

mcp_app = MCPServer("duckdb-mcp")
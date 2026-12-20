"""MCP tools package — holds `list_connections`, `query`, and `execute`.

Ticket #1 mounts the MCP server with no tools. Tools come in later tickets.
"""

from mcp.server.mcpserver import MCPServer

from duckdb_mcp import catalog

mcp_app = MCPServer("duckdb-mcp")


@mcp_app.tool()
async def list_connections(token: str) -> list[dict]:
    """List every saved connection (id, name, allowed_databases, readonly, prod, username, host).

    Requires a valid MCP bearer token. The login cookie is not accepted.
    Password fields and the internal duckdb_mcp connection are omitted.
    """
    if not catalog.validate_bearer_token(token):
        raise ValueError("Invalid or revoked token")

    connections = catalog.list_connections()
    return [
        {
            "id": c["id"],
            "name": c["name"],
            "allowed_databases": c["allowed_databases"],
            "readonly": c["readonly"],
            "prod": c["prod"],
            "username": c["username"],
            "host": c["host"],
        }
        for c in connections
        if c["name"] != "duckdb_mcp"
    ]
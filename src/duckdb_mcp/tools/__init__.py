"""Shared MCP authentication and discovery."""

from collections.abc import Callable, Mapping

from duckdb import DuckDBPyConnection
from mcp.server.mcpserver import Context, MCPServer

from duckdb_mcp import catalog

ConnectionResources = Mapping[str, Callable[[DuckDBPyConnection, dict], dict | None]]

def require_token(ctx: Context) -> str:
    headers = ctx.headers or {}
    scheme, _, credential = headers.get("authorization", "").partition(" ")
    token = credential.strip() if scheme.lower() == "bearer" else ""

    token_id = catalog.validate_bearer_token(token) if token else None
    if token_id is None:
        raise ValueError("Invalid or revoked token")
    return token_id


def list_connections(
    ctx: Context, connection_resources: ConnectionResources
) -> list[dict]:
    require_token(ctx)

    def read(db):
        entries = []
        for connection in catalog.list_connections(db=db):
            if connection["name"] == catalog.CATALOG_DB_NAME:
                continue
            connection_type = connection["connection_type"]
            describe_resources = connection_resources.get(connection_type)
            if describe_resources is None:
                continue
            resources = describe_resources(db, connection)
            if resources is None:
                continue
            entries.append({
                **{key: connection[key] for key in ("id", "name", "connection_type", "readonly", "prod")},
                **resources,
            })
        return entries

    return catalog.transaction(read)


def create_mcp_server(
    connection_resources: ConnectionResources,
) -> MCPServer:
    server = MCPServer("duckdb-mcp")

    @server.tool(name="list_connections")
    async def discover_connections(ctx: Context) -> list[dict]:
        """List saved connection IDs, names, types, resource scopes, and flags.

        Use the connection type to choose a tool. Requires a valid MCP bearer token.
        """
        return list_connections(ctx, connection_resources)

    return server

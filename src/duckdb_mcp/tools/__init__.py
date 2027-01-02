"""Shared MCP authentication and discovery."""

from mcp.server.mcpserver import Context, MCPServer

from duckdb_mcp import catalog
from duckdb_mcp.catalog.connections import list_saved
from duckdb_mcp.connections import ConnectionModule


def require_token(ctx: Context) -> str:
    headers = ctx.headers or {}
    scheme, _, credential = headers.get("authorization", "").partition(" ")
    token = credential.strip() if scheme.lower() == "bearer" else ""

    token_id = catalog.validate_bearer_token(token) if token else None
    if token_id is None:
        raise ValueError("Invalid or revoked token")
    return token_id


def list_connections(
    ctx: Context, modules: tuple[ConnectionModule, ...],
) -> list[dict]:
    require_token(ctx)
    by_type = {module.connection_type: module for module in modules}
    stores = {module.connection_type: module.connection_store for module in modules}

    def read(db):
        entries = []
        for connection in list_saved(db, stores):
            if connection["name"] == catalog.CATALOG_DB_NAME:
                continue
            module = by_type[connection["connection_type"]]
            entries.append({
                **{key: connection[key] for key in ("id", "name", "connection_type", "readonly", "prod")},
                **module.describe_resources(connection),
            })
        return entries

    return catalog.transaction(read)


def create_mcp_server(modules: tuple[ConnectionModule, ...]) -> MCPServer:
    server = MCPServer("duckdb-mcp")

    @server.tool(name="list_connections")
    async def discover_connections(ctx: Context) -> list[dict]:
        """List saved connection IDs, names, types, resource scopes, and flags.

        Use the connection type to choose a tool. Requires a valid MCP bearer token.
        """
        return list_connections(ctx, modules)

    return server

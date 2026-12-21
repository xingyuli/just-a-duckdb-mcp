"""MCP tools package — holds ``list_connections`` and ``query``."""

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


@mcp_app.tool()
async def query(sql: str, connection_ids: list[str], token: str) -> dict:
    """Run a read-only SQL query against named connections.

    Opens a fresh in-memory DuckDB, attaches the requested connections,
    runs *sql* with a 1001-row cap, and closes the database.

    Requires a valid MCP bearer token.  The login cookie is rejected.
    Only read statements (SELECT, EXPLAIN, SHOW, DESCRIBE, FROM) are
    supported — enforcement is added in a later ticket (#7).

    Returns ``{rows, truncated, sql}`` with at most 1000 rows.
    """
    from duckdb_mcp.run import _extract_connection_names, run_query

    if not catalog.validate_bearer_token(token):
        raise ValueError("Invalid or revoked token")

    # Load every requested connection from the catalog.
    connections: list[dict] = []
    for cid in connection_ids:
        conn = catalog.get_connection_by_id(cid)
        if conn is None:
            raise ValueError(f"Connection {cid} not found")
        connections.append(conn)

    # Extract connection names from the SQL AST.
    # For now, print them; strict name-vs-id verification lands in #7.
    names = _extract_connection_names(sql)
    if names:
        print(f"Extracted connection names from SQL: {names}")

    return run_query(sql, connections)
"""MCP tools package — holds ``list_connections``, ``query``, and ``execute``."""

import asyncio
import threading

from mcp.server.mcpserver import Context, MCPServer

from duckdb_mcp import catalog

mcp_app = MCPServer("duckdb-mcp")

# Set at startup by app.py before any tool is called.
wait_registry: dict[str, threading.Event] = {}
wait_results: dict[str, dict] = {}

# Statement types for execute analysis (#6).
_ADMIN_TYPES = frozenset({
    "ATTACH", "DETACH", "COPY", "COPY_DATABASE", "IMPORT_DATABASE",
    "CONNECT", "PRAGMA", "SET", "CALL",
    "INSTALL", "LOAD", "EXPORT",
})


def _classify_statement(sql: str) -> str:
    """Classify a single SQL statement as 'read', 'admin', or 'write'."""
    stripped = sql.strip()
    upper = stripped.upper()

    if upper.startswith("CREATE SECRET"):
        return "admin"
    if upper.startswith("COPY_DATABASE"):
        return "admin"
    if upper.startswith("IMPORT_DATABASE"):
        return "admin"

    first_word = stripped.split()[0].upper() if stripped else ""

    if first_word in ("SELECT", "EXPLAIN", "SHOW", "DESCRIBE", "FROM"):
        return "read"
    if first_word in _ADMIN_TYPES:
        return "admin"
    return "write"


def _require_token(ctx: Context) -> str:
    headers = ctx.headers or {}
    scheme, _, credential = headers.get("authorization", "").partition(" ")
    token = credential.strip() if scheme.lower() == "bearer" else ""

    token_id = catalog.validate_bearer_token(token) if token else None
    if token_id is None:
        raise ValueError("Invalid or revoked token")
    return token_id


@mcp_app.tool()
async def list_connections(ctx: Context) -> list[dict]:
    """List every saved connection (id, name, allowed_databases, readonly, prod, username, host).

    ``allowed_databases`` is in case-sensitive alphanumeric order.
    Requires a valid MCP bearer token in the HTTP Authorization header.
    Password fields and the internal duckdb_mcp connection are omitted.
    """
    _require_token(ctx)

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
async def query(sql: str, connection_ids: list[str], ctx: Context) -> dict:
    """Run a read-only SQL query against named connections.

    Opens a fresh in-memory DuckDB, attaches the requested connections,
    runs *sql* with a 1001-row cap, and closes the database.

    Requires a valid MCP bearer token in the HTTP Authorization header.
    Only read statements (SELECT, EXPLAIN, SHOW, DESCRIBE, FROM) are
    supported — enforcement is added in a later ticket (#7).

    Returns ``{rows, truncated, sql}`` with at most 1000 rows.
    """
    import duckdb as duckdb_module
    import re

    from duckdb_mcp.run import _extract_connection_names, run_query

    _require_token(ctx)

    # Load every requested connection from the catalog.
    connections: list[dict] = []
    for cid in connection_ids:
        conn = catalog.get_connection_by_id(cid)
        if conn is None:
            raise ValueError(f"Connection {cid} not found")
        connections.append(conn)

    # --- Validation (ticket #7) ---

    # 1. Multi-statement check.
    raw_statements = duckdb_module.extract_statements(sql)
    statements = [s.query for s in raw_statements]
    if len(statements) > 1:
        raise ValueError("Only a single SQL statement is allowed in query")

    # 2. Admin statement check.
    for stmt in statements:
        if _classify_statement(stmt) == "admin":
            raise ValueError("Admin statements are not allowed in query")

    # 3. mysql_query / mysql_execute check.
    for forbidden in ("mysql_query", "mysql_execute"):
        if re.search(r"\b" + forbidden + r"\b", sql, re.IGNORECASE):
            raise ValueError(f"Use of {forbidden} is not allowed in query")

    # 4. Connection name verification.
    if not connection_ids:
        raise ValueError("At least one connection_id is required")

    names = _extract_connection_names(sql)
    connection_names = {c["name"] for c in connections}

    if names or connection_names:
        sql_names = set(names)
        if sql_names != connection_names:
            raise ValueError(
                "Connection names in SQL must match the connection ids provided"
            )

    return run_query(sql, connections)


@mcp_app.tool()
async def execute(sql: str, connection_ids: list[str], ctx: Context) -> dict:
    """Submit a write script for approval.

    The script is stored as WAIT_FOR_APPROVAL and the call blocks until a
    human approves, rejects, or ignores it via the web UI.

    Requires a valid MCP bearer token in the HTTP Authorization header.
    """
    import duckdb as duckdb_module

    token_id = _require_token(ctx)

    if not connection_ids:
        raise ValueError("At least one connection_id is required")

    # Load every requested connection from the catalog.
    connections: list[dict] = []
    for cid in connection_ids:
        conn = catalog.get_connection_by_id(cid)
        if conn is None:
            raise ValueError(f"Connection {cid} not found")
        connections.append(conn)

    # Determine prod_involved.
    prod_involved = any(c.get("prod", False) for c in connections)

    # Analyze statements.
    raw_statements = duckdb_module.extract_statements(sql)
    statements = [s.query for s in raw_statements]
    if not statements:
        raise ValueError("No SQL statements found")

    has_read = True
    has_admin = False
    for stmt in statements:
        kind = _classify_statement(stmt)
        if kind != "read":
            has_read = False
        if kind == "admin":
            has_admin = True
            break

    if has_read:
        raise ValueError(
            "Script contains only read statements. "
            "Use the query tool for reads."
        )
    if has_admin:
        raise ValueError(
            "Script contains admin statements which are not supported in execute."
        )

    # --- Validation (ticket #8) ---

    # 1. mysql_query / mysql_execute check.
    import re

    for forbidden in ("mysql_query", "mysql_execute"):
        if re.search(r"\b" + forbidden + r"\b", sql, re.IGNORECASE):
            raise ValueError(f"Use of {forbidden} is not allowed in execute")

    # 2. Connection name verification.
    from duckdb_mcp.run import _extract_connection_names

    all_names: set[str] = set()
    for stmt in statements:
        all_names.update(_extract_connection_names(stmt))

    connection_names = {c["name"] for c in connections}

    if all_names:
        if all_names != connection_names:
            raise ValueError(
                "Connection names in SQL must match the connection ids provided"
            )

    # 3. All read-only check — all connections are readonly but the script
    #    contains at least one non-read statement (pure reads are already
    #    rejected above).
    if all(c.get("readonly", False) for c in connections):
        raise ValueError(
            "All connections are read-only. "
            "Writes cannot be sent to read-only connections."
        )

    # Create script row in catalog.
    script = catalog.create_script(connection_ids, sql, prod_involved, token_id=token_id)
    script_id = script["id"]

    # Create asyncio.Event and wait.
    event = threading.Event()
    wait_registry[script_id] = event

    try:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, event.wait, 900)

        # Read the final state from the catalog.
        script_row = catalog.get_script(script_id)
        if script_row is None:
            return {"state": "FAILED", "error": "Script not found"}

        state = script_row["state"]

        if state == "EXPIRED":
            return {"state": "EXPIRED"}

        if state == "APPROVED":
            result = wait_results.pop(script_id, {})
            if result.get("rows") is not None:
                return {
                    "state": "APPROVED",
                    "rows": result["rows"],
                    "truncated": result.get("truncated", False),
                }
            return {"state": "APPROVED"}

        if state == "REJECTED":
            return {"state": "REJECTED", "reason": script_row.get("reason", "")}

        if state == "IGNORED":
            return {"state": "IGNORED"}

        if state == "FAILED":
            return {"state": "FAILED", "error": script_row.get("reason", "Unknown error")}

        # If we got here and event was not set, it was a timeout.
        if not event.is_set():
            catalog.update_script_state(script_id, "EXPIRED")
            return {"state": "EXPIRED"}

        return {"state": state}
    finally:
        wait_registry.pop(script_id, None)

        # If the script is still WAIT_FOR_APPROVAL after the call ends
        # (e.g. a dropped call), mark it EXPIRED.
        script_row = catalog.get_script(script_id)
        if script_row is not None and script_row["state"] == "WAIT_FOR_APPROVAL":
            catalog.update_script_state(script_id, "EXPIRED")

        wait_results.pop(script_id, None)

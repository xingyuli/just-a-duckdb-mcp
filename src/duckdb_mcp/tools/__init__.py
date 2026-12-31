"""Shared MCP authentication, discovery, and write-script approval wait."""

import asyncio
import threading
from collections.abc import Callable, Mapping

from duckdb import DuckDBPyConnection
from mcp.server.mcpserver import Context, MCPServer

from duckdb_mcp import catalog

ConnectionResources = Mapping[str, Callable[[DuckDBPyConnection, dict], dict | None]]

# Set at startup by app.py before any tool is called.
wait_registry: dict[str, threading.Event] = {}
wait_results: dict[str, dict] = {}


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


async def submit_script(
    connection_ids: list[str], sql: str, prod_involved: bool, token_id: str
) -> dict:
    """Store a validated script and wait for the Web UI decision and result."""
    # Create script row in catalog.
    script = catalog.create_script(connection_ids, sql, prod_involved, token_id=token_id)
    script_id = script["id"]

    # Register the event and wait for a Web UI decision.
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

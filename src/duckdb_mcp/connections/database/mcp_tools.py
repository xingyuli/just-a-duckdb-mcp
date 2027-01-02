"""Database MCP tools and their registered MySQL backend."""

from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from duckdb_mcp.approval_execution import OutcomeStorageError
from duckdb_mcp.tools import require_token

from .review import DatabaseApprovals
from .sql import InvalidDatabaseRequest, read_sql, validate_write_script

DatabaseConnectionIDs = Annotated[
    list[str],
    Field(
        min_length=1,
        description="One or more saved database connection IDs from list_connections. "
        "Use the corresponding saved names in connection.database.table references.",
    ),
]


class DatabaseReadRequest(BaseModel):
    sql: str = Field(description="One read statement using fully qualified table names.")


class DatabaseChangeRequest(BaseModel):
    sql: str = Field(
        description="The SQL script to run as submitted after approval. "
        "It must contain at least one write statement and may contain multiple statements.",
    )


async def database_read(
    connection_ids: DatabaseConnectionIDs, request: DatabaseReadRequest, ctx: Context
) -> dict:
    """Run one database read immediately and return at most 1000 rows.

    The result includes the rows, a truncation flag, and the SQL DuckDB ran.
    """
    require_token(ctx)
    try:
        return read_sql(request.sql, connection_ids, "database_read")
    except InvalidDatabaseRequest as exc:
        raise ToolError(str(exc)) from exc


async def database_propose_change(
    connection_ids: DatabaseConnectionIDs, request: DatabaseChangeRequest, ctx: Context,
    approvals: DatabaseApprovals,
) -> dict:
    """Submit a database write script and wait for human review and the execution result."""
    token_id = require_token(ctx)
    try:
        prod_involved = validate_write_script(
            request.sql, connection_ids, "database_propose_change", "database_read"
        )
    except InvalidDatabaseRequest as exc:
        raise ToolError(str(exc)) from exc
    try:
        return await approvals.submit(connection_ids, request.sql, prod_involved, token_id)
    except OutcomeStorageError as exc:
        raise ToolError(str(exc)) from None


def register_tools(server: MCPServer, approvals: DatabaseApprovals) -> None:
    """Register the database read and proposal tools."""
    server.add_tool(database_read, structured_output=True)

    @server.tool(name="database_propose_change", structured_output=True)
    async def propose(
        connection_ids: DatabaseConnectionIDs, request: DatabaseChangeRequest, ctx: Context,
    ) -> dict:
        """Submit a database write script and wait for human review and the execution result."""
        return await database_propose_change(connection_ids, request, ctx, approvals)

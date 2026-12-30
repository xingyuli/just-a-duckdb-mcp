"""Database MCP tools and their registered MySQL backend."""

from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from duckdb_mcp.tools import require_token, submit_script

from .settings import describe_resources as describe_resources
from .sql import execute_approved_script as execute_approved_script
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
    connection_ids: DatabaseConnectionIDs, request: DatabaseChangeRequest, ctx: Context
) -> dict:
    """Submit a database write script and wait for human review and the execution result."""
    token_id = require_token(ctx)
    try:
        prod_involved = validate_write_script(
            request.sql, connection_ids, "database_propose_change", "database_read"
        )
    except InvalidDatabaseRequest as exc:
        raise ToolError(str(exc)) from exc
    return await submit_script(connection_ids, request.sql, prod_involved, token_id)


async def query(sql: str, connection_ids: list[str], ctx: Context) -> dict:
    """Run a database read immediately using the legacy arguments for database_read."""
    require_token(ctx)
    return read_sql(sql, connection_ids, "query")


async def execute(sql: str, connection_ids: list[str], ctx: Context) -> dict:
    """Submit a write script and wait for review using the legacy arguments."""
    token_id = require_token(ctx)
    prod_involved = validate_write_script(sql, connection_ids, "execute", "query")
    return await submit_script(connection_ids, sql, prod_involved, token_id)


def register_tools(server: MCPServer) -> None:
    """Register dedicated tools and the legacy SQL compatibility names."""
    server.add_tool(database_read, structured_output=True)
    server.add_tool(database_propose_change, structured_output=True)
    server.add_tool(query)
    server.add_tool(execute)

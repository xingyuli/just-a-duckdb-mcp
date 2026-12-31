"""MCP request context for direct tool tests."""

from unittest.mock import Mock

from mcp.server.mcpserver import Context, MCPServer
from starlette.datastructures import Headers

from duckdb_mcp.connections.database import settings as database_settings

mcp_app = MCPServer("duckdb-mcp-test")


def bearer_context(token: str) -> Context:
    return Mock(spec=Context, headers=Headers({"Authorization": f"Bearer {token}"}))



def create_database_connection(
    name: str,
    host: str,
    port: int,
    password_env: str,
    allowed_databases: list[str],
    username: str = "",
    readonly: bool = False,
    prod: bool = False,
    *,
    default_schema: str,
) -> dict:
    """Supply DB fixture defaults and save settings through the database module."""
    return database_settings.create_connection({
        "name": name,
        "host": host,
        "port": port,
        "password_env": password_env,
        "allowed_databases": allowed_databases,
        "username": username,
        "readonly": readonly,
        "prod": prod,
        "default_schema": default_schema,
    })

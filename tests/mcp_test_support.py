"""MCP request context for direct tool tests."""

from unittest.mock import Mock

from mcp.server.mcpserver import Context, MCPServer
from starlette.datastructures import Headers

from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.nacos import settings as nacos_settings
from duckdb_mcp.connections.nacos.baseline import Baseline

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
    return database_settings.connection_store.create({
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


def save_nacos_connection(
    name: str, endpoint: str, username: str, password_env: str, readonly: bool,
    prod: bool, namespaces: dict[str, str], *, previous: dict | None = None,
) -> dict:
    fields = {
        "name": name, "endpoint": endpoint, "username": username, "password_env": password_env,
        "readonly": readonly, "prod": prod, "namespaces": namespaces,
    }
    store = nacos_settings.connection_store
    if previous is None:
        return store.create(fields)
    return store.update(previous["id"], fields, expected=previous)


def nacos_review_baseline(connection: dict) -> Baseline:
    namespace = connection["allowed_namespaces"][0]
    return Baseline(
        connection_id=connection["id"], endpoint=connection["endpoint"],
        endpoint_revision=connection["endpoint_revision"], selection_id=namespace["selection_id"],
        namespace_id=namespace["namespace_id"], group="DEFAULT_GROUP", data_id="application.yaml",
        record_id="fixture-record", content_digest="fixture-digest",
    )

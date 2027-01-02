"""Shared setup for catalog, browser, and MCP tests."""

from contextlib import asynccontextmanager
from unittest.mock import Mock

from fastapi import FastAPI
from mcp.server.mcpserver import Context, MCPServer
from starlette.datastructures import Headers

from duckdb_mcp import catalog
from duckdb_mcp.api import create_api_router
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.connections.database import register as register_database
from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.database.review import DatabaseApprovals
from duckdb_mcp.connections.nacos import settings as nacos_settings
from duckdb_mcp.connections.nacos.baseline import Baseline

mcp_app = MCPServer("duckdb-mcp-test")


def open_test_catalog(path: str) -> None:
    """Open the test catalog and initialize its schema."""
    catalog.init(path)
    module_rows.initialize_open_catalog()


def open_test_catalog_with_token(path: str) -> str:
    """Initialize a test catalog and return a valid bearer token."""
    open_test_catalog(path)
    return catalog.create_token("test-token")["secret"]


def build_database_approval_app(
    ui_password: str,
    active_sessions: set[str] | None = None,
    *,
    approvals: DatabaseApprovals | None = None,
) -> FastAPI:
    """Build browser routes using the same approval state as direct MCP calls."""
    if active_sessions is None:
        active_sessions = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.session_manager.run():
            yield

    app = FastAPI(lifespan=lifespan)
    app.mount("/mcp", mcp_app.streamable_http_app())
    router = create_api_router(
        ui_password, active_sessions, modules=(register_database(approvals=approvals),),
    )
    app.include_router(router, prefix="/api")
    return app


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

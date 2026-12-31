"""Exercise database settings through the Browser API and MCP tools."""

import asyncio
from functools import partial
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.app import main
from duckdb_mcp.api import create_api_router
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.database import sql as database_sql
from duckdb_mcp.connections.database.mcp_tools import DatabaseReadRequest, database_read
from duckdb_mcp.connections.nacos import client as nacos_client
from duckdb_mcp.connections.nacos import settings as nacos_settings
from duckdb_mcp.tools import list_connections
from mcp_test_support import bearer_context
from test_mcp_list_connections import _mcp_session, _rpc
from test_module_migration import _connect, _create_legacy_tables, _insert_connection
from test_nacos_connections import ConsoleFixture, _CONTENT, _PASSWORD, _SETTINGS, _TARGET

_CONNECTION_ID = "mysql-1"
_CREATED = "2024-01-02 03:04:05.123456"
_ALLOWED = '["z", "a"]'


def _open(path: Path) -> None:
    catalog.init(str(path))
    catalog.ensure_tokens_table()
    module_rows.migrate_open_catalog()


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_api_router("fixture", set()), prefix="/api")
    client = TestClient(app)
    assert client.post("/api/login", json={"password": "fixture"}).status_code == 200
    return client


def _seed_wide_mysql(path: Path) -> None:
    db = _connect(path)
    try:
        _create_legacy_tables(db)
        _insert_connection(
            db, id=_CONNECTION_ID, name="billing", username="root", host="db.example.com",
            port=3306, password_env="BILLING_PASSWORD", allowed_databases=_ALLOWED,
            default_schema="a", readonly=False, prod=True, created_at=_CREATED,
        )
    finally:
        db.close()


def _module_settings(connection_id: str):
    return catalog.execute(
        "SELECT c.name, c.connection_type, c.username, c.password_env, c.readonly, c.prod, "
        "d.engine, d.host, d.port, d.allowed_databases, d.default_schema, c.created_at "
        "FROM duckdb_mcp.connections c "
        "JOIN duckdb_mcp.database_connections d ON d.connection_id = c.id WHERE c.id = ?",
        [connection_id],
    ).fetchone()


def _discover(secret: str) -> list[dict]:
    return list_connections(
        bearer_context(secret),
        {"database": database_settings.describe_resources},
    )


def _read(secret: str, connection_id: str, name: str, schema: str) -> dict:
    return asyncio.run(database_read(
        connection_ids=[connection_id],
        request=DatabaseReadRequest(sql=f"SELECT id FROM {name}.{schema}.items"),
        ctx=bearer_context(secret),
    ))


def test_migrated_database_connection_keeps_its_id_and_serves_a_read(tmp_path, monkeypatch):
    """A copied database connection keeps its id and is read from the module rows."""
    path = tmp_path / "catalog.duckdb"
    _seed_wide_mysql(path)
    _open(path)
    secret = catalog.create_token("reader")["secret"]
    captured: list[dict] = []

    def attach(db, connections):
        captured.append(connections[0])
        name = connections[0]["name"]
        schema = connections[0]["default_schema"]
        db.execute(f"ATTACH ':memory:' AS {name}")
        db.execute(f"CREATE SCHEMA {name}.{schema}")
        db.execute(f"CREATE TABLE {name}.{schema}.items AS SELECT 7 AS id")

    monkeypatch.setattr(database_sql, "_attach_connections", attach)
    client = _client()

    assert _module_settings(_CONNECTION_ID)[:-1] == (
        "billing", "database", "root", "BILLING_PASSWORD", False, True,
        "mysql", "db.example.com", 3306, _ALLOWED, "a",
    )
    listed = client.get("/api/connections").json()
    assert listed == [{
        "created_at": _CREATED.replace(" ", "T"),
        "id": _CONNECTION_ID,
        "name": "billing",
        "username": "root",
        "host": "db.example.com",
        "port": 3306,
        "password_env": "BILLING_PASSWORD",
        "allowed_databases": ["a", "z"],
        "default_schema": "a",
        "readonly": False,
        "prod": True,
        "connection_type": "database",
        "engine": "mysql",
    }]
    assert _discover(secret) == [{
        "id": _CONNECTION_ID,
        "name": "billing",
        "connection_type": "database",
        "engine": "mysql",
        "allowed_databases": ["a", "z"],
        "readonly": False,
        "prod": True,
    }]

    catalog.execute(
        "UPDATE duckdb_mcp.connections "
        "SET name = ?, username = ?, password_env = ?, readonly = ?, prod = ? WHERE id = ?",
        ["module_billing", "module_user", "MODULE_PASSWORD", True, False, _CONNECTION_ID],
    )
    catalog.execute(
        "UPDATE duckdb_mcp.database_connections "
        "SET engine = ?, host = ?, port = ? WHERE connection_id = ?",
        ["percona", "module.example", 3308, _CONNECTION_ID],
    )

    settings = client.get("/api/connections").json()[0]
    assert settings["id"] == _CONNECTION_ID
    assert settings["name"] == "module_billing"
    assert settings["username"] == "module_user"
    assert settings["password_env"] == "MODULE_PASSWORD"
    assert settings["host"] == "module.example"
    assert settings["port"] == 3308
    assert settings["allowed_databases"] == ["a", "z"]
    assert settings["default_schema"] == "a"
    assert settings["readonly"] is True
    assert settings["prod"] is False
    assert settings["connection_type"] == "database"
    assert settings["engine"] == "percona"
    assert _discover(secret) == [{
        "id": _CONNECTION_ID,
        "name": "module_billing",
        "connection_type": "database",
        "engine": "percona",
        "allowed_databases": ["a", "z"],
        "readonly": True,
        "prod": False,
    }]
    assert _read(secret, _CONNECTION_ID, "module_billing", "a") == {
        "rows": [[7]],
        "truncated": False,
        "sql": "SELECT * FROM (SELECT id FROM module_billing.a.items) AS _cap LIMIT 1001",
    }
    assert captured[-1]["host"] == "module.example"
    assert captured[-1]["port"] == 3308
    assert captured[-1]["username"] == "module_user"
    assert captured[-1]["password_env"] == "MODULE_PASSWORD"

    tested = client.post("/api/connections/test", json={
        "name": settings["name"],
        "username": settings["username"],
        "host": settings["host"],
        "port": settings["port"],
        "password_env": settings["password_env"],
        "allowed_databases": settings["allowed_databases"],
        "default_schema": settings["default_schema"],
        "readonly": settings["readonly"],
        "prod": settings["prod"],
    })
    assert tested.status_code == 200, tested.text
    assert captured[-1]["host"] == "module.example"

    default_only = client.patch(
        f"/api/connections/{_CONNECTION_ID}", json={"default_schema": "z"},
    )
    assert default_only.status_code == 200, default_only.text
    assert default_only.json()["id"] == _CONNECTION_ID
    assert default_only.json()["default_schema"] == "z"
    assert catalog.execute(
        "SELECT allowed_databases, default_schema, engine "
        "FROM duckdb_mcp.database_connections WHERE connection_id = ?",
        [_CONNECTION_ID],
    ).fetchone() == (_ALLOWED, "z", "percona")

    edited = client.patch(f"/api/connections/{_CONNECTION_ID}", json={
        "name": "billing_edited",
        "username": "editor",
        "host": "edited.example",
        "port": 3310,
        "password_env": "EDITED_PASSWORD",
        "allowed_databases": ["extra", "a"],
        "default_schema": "extra",
        "readonly": False,
        "prod": True,
    })
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert body["id"] == _CONNECTION_ID
    assert body["name"] == "billing_edited"
    assert body["host"] == "edited.example"
    assert body["port"] == 3310
    assert body["allowed_databases"] == ["a", "extra"]
    assert body["default_schema"] == "extra"
    assert body["password_env"] == "EDITED_PASSWORD"
    assert body["username"] == "editor"
    assert body["connection_type"] == "database"
    assert body["engine"] == "percona"
    assert [body] == client.get("/api/connections").raise_for_status().json()
    assert body == client.patch(f"/api/connections/{_CONNECTION_ID}", json={}).raise_for_status().json()
    discovered = _discover(secret)[0]
    assert discovered == {key: body[key] for key in discovered}
    assert _module_settings(_CONNECTION_ID) == (
        "billing_edited", "database", "editor", "EDITED_PASSWORD", False, True,
        "percona", "edited.example", 3310, '["extra", "a"]', "extra",
        database_settings.get_saved_connection(_CONNECTION_ID)["created_at"],
    )
    assert _read(secret, _CONNECTION_ID, "billing_edited", "extra")["rows"] == [[7]]
    assert captured[-1]["host"] == "edited.example"
    assert captured[-1]["engine"] == "percona"


def test_delete_removes_the_shared_row_and_database_settings(tmp_path):
    """Deleting a database connection leaves Nacos settings available."""
    _open(tmp_path / "catalog.duckdb")
    client = _client()
    created = client.post("/api/connections", json={
        "name": "billing",
        "username": "root",
        "host": "db.example.com",
        "port": 3306,
        "password_env": "BILLING_PASSWORD",
        "allowed_databases": ["z", "a"],
        "default_schema": "a",
        "readonly": False,
        "prod": True,
    })
    assert created.status_code == 200, created.text
    connection_id = created.json()["id"]
    assert created.json()["connection_type"] == "database"
    assert created.json()["engine"] == "mysql"
    assert _module_settings(connection_id)[:2] == ("billing", "database")

    nacos = nacos_settings.save_settings(
        "nacos_main",
        endpoint="https://nacos.example.test/console",
        username="reader",
        password_env="NACOS_PASSWORD",
        readonly=False,
        prod=False,
        namespaces={"public": "Public"},
    )
    bare = FastAPI()
    bare.include_router(create_api_router("fixture", set()), prefix="/api")
    assert TestClient(bare).delete(f"/api/connections/{connection_id}").status_code == 401
    assert client.delete("/api/connections/missing").status_code == 404
    assert catalog.get_connection_by_id(nacos["id"])["name"] == "nacos_main"

    deleted = client.delete(f"/api/connections/{connection_id}")
    assert deleted.status_code == 204
    assert catalog.get_connection_by_id(connection_id) is None
    assert catalog.execute(
        "SELECT COUNT(*) FROM duckdb_mcp.database_connections WHERE connection_id = ?",
        [connection_id],
    ).fetchone() == (0,)
    assert catalog.get_connection_by_id(nacos["id"])["connection_type"] == "nacos"


def test_nacos_connection_still_saves_lists_and_reads(tmp_path, monkeypatch):
    """The app registers the Nacos module alongside the database module."""
    console = ConsoleFixture()
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    monkeypatch.setenv(_SETTINGS["password_env"], _PASSWORD)
    monkeypatch.setattr(
        nacos_client.httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(console.respond)),
    )

    def verify(application, **_kwargs):
        with TestClient(application, base_url="http://127.0.0.1:8000") as web:
            web.post("/api/login", json={"password": "fixture"}).raise_for_status()
            saved = web.post("/api/connections", json={
                **_SETTINGS,
                "name": "nacos_main",
                "connection_type": "nacos",
                "namespace_ids": ["public"],
            }).raise_for_status().json()
            listed = web.get("/api/connections").raise_for_status().json()
            assert [row["id"] for row in listed] == [saved["id"]]
            assert listed[0]["connection_type"] == "nacos"
            assert listed[0]["endpoint"] == _SETTINGS["endpoint"]
            assert catalog.execute(
                "SELECT COUNT(*) FROM duckdb_mcp.nacos_connections WHERE connection_id = ?",
                [saved["id"]],
            ).fetchone() == (1,)

            token = catalog.create_token("nacos-reader")
            headers = _mcp_session(web, token["secret"])
            tools = {
                tool["name"]
                for tool in _rpc(web, headers, 2, "tools/list", {})["tools"]
            }
            assert {"database_read", "database_propose_change", "nacos_read_config"} <= tools
            result = _rpc(web, headers, 3, "tools/call", {
                "name": "nacos_read_config",
                "arguments": {"connection_id": saved["id"], "request": _TARGET},
            })
            assert not result.get("isError"), result
            assert result["structuredContent"]["content"] == _CONTENT

    monkeypatch.setattr("uvicorn.run", verify)
    main([
        "--catalog", str(tmp_path / "nacos.duckdb"),
        "--theme", "pebble",
        "--profile", "debug",
    ])


def test_connections_page_still_labels_mysql():
    """The page keeps the MySQL label and can still edit the database fields."""
    source = Path("frontend/src/views/ConnectionsView.vue").read_text()
    assert 'mysql: "MySQL"' in source
    assert "engineLabels[row.engine]" in source
    assert "host: form.value.host" in source
    assert "payload.port = form.value.port" in source
    assert "allowed_databases: prepared.names" in source
    assert "default_schema: prepared.defaultSchema" in source
    assert "password_env: form.value.passwordEnv" in source
    assert 'method: "DELETE"' in source


def test_app_registers_the_database_module_explicitly():
    """Database tools are registered by name, not discovered through a loader."""
    source = Path("src/duckdb_mcp/app.py").read_text()
    assert '"database": database_settings.describe_resources' in source
    assert "database_tools.register_tools(mcp_app, database_approvals)" in source
    assert "entry_points" not in source
    assert "pkgutil" not in source

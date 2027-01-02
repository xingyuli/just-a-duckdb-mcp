"""Tests for ticket #4 — Agent lists connections via MCP tool."""

import json
import secrets
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.connections.database import scripts as database_scripts
from duckdb_mcp.app import main
from duckdb_mcp.connections.database import mcp_tools as database_tools
from duckdb_mcp.connections import database
from duckdb_mcp.connections.database import settings as database_settings
from duckdb_mcp.connections.database import sql as database_sql
from duckdb_mcp.tools import list_connections
from mcp_test_support import (
    bearer_context,
    create_database_connection,
    open_test_catalog_with_token,
    save_nacos_connection,
)


def _create_connection(name: str = "my_conn", username: str = "root"):
    """Insert a connection and return its full row from the catalog."""
    return create_database_connection(
        name=name,
        host="db.example.com",
        port=3306,
        password_env="DB_PASSWORD",
        allowed_databases=["mydb"],
        default_schema="mydb",
        username=username,
    )


def _call_tool(token: str) -> list[dict]:
    return list_connections(bearer_context(token), (database.register(),))


def _mcp_session(client, token):
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {token}",
    }
    initialized = client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    })
    assert initialized.status_code == 200
    headers["Mcp-Session-Id"] = initialized.headers["Mcp-Session-Id"]
    headers["Mcp-Protocol-Version"] = "2025-06-18"
    client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "method": "notifications/initialized",
    }).raise_for_status()
    return headers


def _rpc(client, headers, request_id, method, params):
    response = client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": request_id, "method": method,
        "params": params,
    })
    assert response.status_code == 200
    data = next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
    return json.loads(data)["result"]


# ---------------------------------------------------------------------------
# Field list and omissions
# ---------------------------------------------------------------------------


class TestMCPListConnections:
    """The MCP list_connections tool returns the expected fields and omits secrets."""

    def test_field_list(self):
        """A saved MySQL connection appears as a database with MySQL resource scope."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)
            connection = _create_connection()

            result = _call_tool(secret)

            assert result == [{
                "id": connection["id"],
                "name": connection["name"],
                "connection_type": "database",
                "engine": "mysql",
                "allowed_databases": ["mydb"],
                "readonly": False,
                "prod": False,
            }]

    def test_allowed_databases_are_strict_order_without_default_schema(self):
        """The tool sorts allowed databases and omits default_schema."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)
            connection = create_database_connection(
                name="qimiolab",
                host="db.example.com",
                port=3306,
                password_env="DB_PASSWORD",
                allowed_databases=[
                    "qimiolab_interaction_prod",
                    "qimiolab_production_prod",
                    "qimiolab_device_prod",
                    "qimiolab_uc_prod",
                ],
                default_schema="qimiolab_uc_prod",
                username="root",
            )

            result = _call_tool(secret)

            assert len(result) == 1
            entry = result[0]
            assert entry["allowed_databases"] == [
                "qimiolab_device_prod",
                "qimiolab_interaction_prod",
                "qimiolab_production_prod",
                "qimiolab_uc_prod",
            ]
            assert "default_schema" not in entry
            assert database_settings.connection_store.get(connection["id"])["default_schema"] == "qimiolab_uc_prod"

    def test_omits_password_fields(self):
        """The tool result excludes login and endpoint settings."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)
            _create_connection()

            result = _call_tool(secret)

            assert len(result) == 1
            entry = result[0]
            assert "password_env" not in entry
            assert "password" not in entry
            assert "port" not in entry
            assert "username" not in entry
            assert "host" not in entry

    def test_omits_internal_fields(self):
        """Discovery omits the catalog timestamp and does not expose the engine default."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)
            _create_connection()

            result = _call_tool(secret)

            assert len(result) == 1
            entry = result[0]
            assert "created_at" not in entry
            assert "default_schema" not in entry

    def test_duckdb_mcp_internal_connection_is_absent(self):
        """The internal duckdb_mcp connection is not in the result."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)
            _create_connection(name="a_conn")

            result = _call_tool(secret)

            # The duckdb_mcp internal connection name should never appear.
            names = {c["name"] for c in result}
            assert "duckdb_mcp" not in names
            assert "a_conn" in names

    def test_explicit_duckdb_mcp_connection_is_filtered(self):
        """A connection named duckdb_mcp created via the API is filtered out by the MCP tool."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)
            # Create a connection explicitly named duckdb_mcp alongside a normal one.
            _create_connection(name="duckdb_mcp")
            _create_connection(name="normal_conn")

            result = _call_tool(secret)

            # The explicitly-created duckdb_mcp should be filtered out.
            names = {c["name"] for c in result}
            assert "duckdb_mcp" not in names
            assert "normal_conn" in names


# ---------------------------------------------------------------------------
# Token validation
# ---------------------------------------------------------------------------


class TestMCPListConnectionsAuth:
    """The MCP tool rejects invalid or revoked tokens and the login cookie."""

    def test_http_tools_require_bearer_header(self, tmp_path, monkeypatch):
        catalog_path = tmp_path / "test.duckdb"
        monkeypatch.setenv("UI_PASSWORD", "fixture")

        def verify(app, **kwargs):
            secret = catalog.create_token("test-token")["secret"]
            project = catalog.create_project("/work/project")
            project_secret = catalog.create_token("project-token", project["id"])["secret"]
            _create_connection()
            with TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False) as client:
                headers = _mcp_session(client, secret)
                project_headers = _mcp_session(client, project_secret)

                def rpc(request_id, method, params):
                    return _rpc(client, headers, request_id, method, params)

                tools = rpc(2, "tools/list", {})["tools"]
                assert tools == _rpc(client, project_headers, 2, "tools/list", {})["tools"]

                result = rpc(3, "tools/call", {"name": "list_connections", "arguments": {}})
                assert not result.get("isError"), result
                assert "my_conn" in json.dumps(result)

                headers["Authorization"] = "Bearer invalid-token"
                assert rpc(4, "tools/call", {"name": "list_connections", "arguments": {}})["isError"]

                del headers["Authorization"]
                calls = [
                    ("list_connections", {}),
                    ("database_read", {"request": {"sql": "SELECT 1"}, "connection_ids": ["saved"]}),
                    ("database_propose_change", {
                        "request": {"sql": "UPDATE example SET value = 1"},
                        "connection_ids": ["saved"],
                    }),
                    ("nacos_read_config", {
                        "connection_id": "saved",
                        "request": {
                            "namespace_id": "public",
                            "group": "DEFAULT_GROUP",
                            "data_id": "app.yaml",
                        },
                    }),
                    ("nacos_propose_config_change", {
                        "connection_id": "saved",
                        "request": {"baseline": "opaque", "content": "replacement"},
                    }),
                ]
                with patch.object(catalog, "validate_bearer_token", wraps=catalog.validate_bearer_token) as validate:
                    for request_id, (name, arguments) in enumerate(calls, start=5):
                        result = rpc(request_id, "tools/call", {
                            "name": name,
                            "arguments": {**arguments, "token": secret},
                        })
                        assert result["isError"]
                    validate.assert_not_called()

                assert {tool["name"] for tool in tools} == {name for name, _ in calls}
                assert all("token" not in tool["inputSchema"]["properties"] for tool in tools)
                by_name = {tool["name"]: tool for tool in tools}
                assert "query" not in by_name
                assert "execute" not in by_name
                assert "immediately" in by_name["database_read"]["description"]
                assert "wait for human review" in by_name["database_propose_change"]["description"]
                schemas = [
                    by_name[name]["inputSchema"]
                    for name in ("database_read", "database_propose_change")
                ]
                assert schemas[0] != schemas[1]
                for schema in schemas:
                    assert set(schema["required"]) == {"connection_ids", "request"}
                    connection_ids = schema["properties"]["connection_ids"]
                    assert connection_ids["minItems"] == 1
                    assert connection_ids["items"]["type"] == "string"
                    assert "list_connections" in connection_ids["description"]
                    request_type = schema["properties"]["request"]["$ref"].rsplit("/", 1)[-1]
                    request_schema = schema["$defs"][request_type]
                    assert request_schema["required"] == ["sql"]
                    assert request_schema["properties"]["sql"]["type"] == "string"
                    assert request_schema["properties"]["sql"]["description"]

        monkeypatch.setattr("uvicorn.run", verify)
        main(
            [
                "--catalog",
                str(catalog_path),
                "--theme",
                "pebble",
                "--profile",
                "debug",
            ]
        )

    def test_invalid_token_raises(self):
        """A made-up bearer token raises ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            open_test_catalog_with_token(db_path)
            _create_connection()

            try:
                _call_tool("not-a-real-token")
            except ValueError as exc:
                assert "Invalid or revoked token" in str(exc)
            else:
                raise AssertionError("Expected ValueError for invalid token")

    def test_revoked_token_raises(self):
        """A revoked bearer token raises ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)
            _create_connection()

            # Find the token id and revoke it.
            tokens = catalog.list_tokens()
            token_id = tokens[0]["id"]
            catalog.revoke_token(token_id)

            try:
                _call_tool(secret)
            except ValueError as exc:
                assert "Invalid or revoked token" in str(exc)
            else:
                raise AssertionError("Expected ValueError for revoked token")

    def test_cookie_not_accepted(self):
        """The MCP tool does not accept a cookie-based auth path — only bearer tokens."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            open_test_catalog_with_token(db_path)
            _create_connection()

            # A session cookie value is not a valid MCP token.
            try:
                _call_tool(secrets.token_urlsafe(32))
            except ValueError:
                pass  # Expected — the cookie value is not a real token.
            else:
                raise AssertionError("Expected ValueError for cookie-like value")

    def test_successful_call_updates_last_used_at(self):
        """A successful list_connections call updates last_used_at on the token."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)
            _create_connection()

            # Before calling the tool, last_used_at should be None.
            tokens = catalog.list_tokens()
            assert tokens[0]["last_used_at"] is None

            result = _call_tool(secret)
            assert len(result) == 1

            # After a successful call, last_used_at should be set.
            tokens = catalog.list_tokens()
            assert tokens[0]["last_used_at"] is not None


def test_database_tools_read_and_approve_through_app(tmp_path, monkeypatch):
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    monkeypatch.setenv("DB_PASSWORD", "mysql-fixture-password")
    attached_connections = []

    def attach_fixture(db, connections):
        assert len(connections) == 1
        attached_connections.append(connections[0])
        db.execute("ATTACH ':memory:' AS saved_mysql")
        db.execute("CREATE SCHEMA saved_mysql.orders")
        db.execute(
            "CREATE TABLE saved_mysql.orders.items AS "
            "SELECT range AS id, 0 AS quantity FROM range(1002)"
        )

    monkeypatch.setattr(database_sql, "_attach_connections", attach_fixture)

    def verify(app, **kwargs):
        token = catalog.create_token("test-token")
        saved = create_database_connection(
            name="saved_mysql",
            host="mysql.example.test",
            port=3306,
            password_env="DB_PASSWORD",
            allowed_databases=["billing", "orders"],
            default_schema="orders",
            username="mysql_user",
            prod=True,
        )
        other = save_nacos_connection(
            "other", "https://nacos.example.test/console", "reader", "NACOS_PASSWORD",
            readonly=False, prod=False, namespaces={},
        )

        read_sql = "SELECT id FROM saved_mysql.orders.items ORDER BY id"
        cte_read_sql = f"WITH picked AS ({read_sql}) SELECT id FROM picked"
        change_sql = (
            "WITH picked AS (SELECT id FROM saved_mysql.orders.items WHERE id = 7) "
            "UPDATE saved_mysql.orders.items SET quantity = 3 WHERE id IN (SELECT id FROM picked);\n"
            "SELECT quantity FROM saved_mysql.orders.items WHERE id = 7"
        )

        with TestClient(app, base_url="http://127.0.0.1:8000") as client:
            headers = _mcp_session(client, token["secret"])

            def call(request_id, name, connection_id, sql):
                return _rpc(client, headers, request_id, "tools/call", {
                    "name": name,
                    "arguments": {"connection_ids": [connection_id], "request": {"sql": sql}},
                })

            for request_id, (name, sql) in enumerate([
                ("database_read", read_sql),
                ("database_propose_change", change_sql),
            ], start=2):
                result = call(request_id, name, other["id"], sql)
                assert result["isError"]
                assert "is not a database connection" in result["content"][0]["text"]
            assert attached_connections == []

            result = call(4, "database_read", saved["id"], f"{read_sql}; {read_sql}")
            assert result["isError"]
            assert "single SQL statement" in result["content"][0]["text"]
            result = call(5, "database_read", saved["id"], change_sql.split(";")[0])
            assert result["isError"]
            assert "Only read statements" in result["content"][0]["text"]

            result = call(6, "database_read", saved["id"], read_sql)
            assert not result.get("isError"), result
            assert result["structuredContent"] == {
                "rows": [[number] for number in range(1000)],
                "truncated": True,
                "sql": f"SELECT * FROM ({read_sql}) AS _cap LIMIT 1001",
            }
            with patch.object(database_tools.DatabaseApprovals, "submit", side_effect=AssertionError("queued a read")):
                result = call(20, "database_propose_change", saved["id"], cte_read_sql)
            assert result["isError"]
            assert "only read statements. Use the database_read tool" in result["content"][0]["text"]
            assert database_scripts.proposal_store.list_details() == []

            client.post("/api/login", json={"password": "fixture"}).raise_for_status()
            with ThreadPoolExecutor(max_workers=1) as executor:
                pending = executor.submit(
                    call, 7, "database_propose_change", saved["id"], change_sql
                )
                try:
                    deadline = time.monotonic() + 5
                    scripts = []
                    while not scripts and not pending.done() and time.monotonic() < deadline:
                        scripts = client.get("/api/approvals").raise_for_status().json()
                        if not scripts:
                            time.sleep(0.02)
                    assert len(scripts) == 1
                    script = scripts[0]
                    assert script["status"] == "WAIT_FOR_APPROVAL"
                    assert script["sql"] == change_sql
                    assert script["connection_ids"] == [saved["id"]]
                    assert script["prod_involved"] is True
                    assert database_scripts.proposal_store.get(script["id"])["token_id"] == token["id"]
                    assert not pending.done()

                    detail_url = f"/api/approvals/{script['id']}"
                    detail = client.get(detail_url).raise_for_status()
                    assert detail.headers["cache-control"] == "no-store"
                    assert detail.json()["available_actions"] == ["approve", "reject", "ignore"]
                    approval = client.post(f"{detail_url}/decision", json={"action": "approve"})
                    assert approval.status_code == 202
                    assert approval.json() == {"proposal_id": script["id"], "status": "RUNNING"}
                    result = pending.result(timeout=5)
                    assert not result.get("isError"), result
                    assert result["structuredContent"] == {
                        "proposal_id": script["id"], "status": "FINISHED", "outcome": "SUCCEEDED",
                        "rows": [[3]], "truncated": False,
                    }
                    history = client.get("/api/approvals").raise_for_status().json()
                    assert history[0]["outcome"] == "SUCCEEDED"
                    assert history[0]["sql"] == change_sql
                    assert history[0]["executed_sql"] == change_sql
                finally:
                    for script in database_scripts.proposal_store.list_details():
                        if script["status"] == "WAIT_FOR_APPROVAL":
                            client.post(f"/api/approvals/{script['id']}/decision", json={"action": "reject"})

        assert [connection["id"] for connection in attached_connections] == [saved["id"]] * 2
        assert [database_sql._schema_names(connection) for connection in attached_connections] == [
            ["orders", "billing"],
            ["orders", "billing"],
        ]

    monkeypatch.setattr("uvicorn.run", verify)
    main([
        "--catalog", str(tmp_path / "test.duckdb"),
        "--theme", "pebble",
        "--profile", "debug",
    ])

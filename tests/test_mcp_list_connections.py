"""Tests for ticket #4 — Agent lists connections via MCP tool."""

import asyncio
import json
import secrets
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.app import main
from mcp_test_support import bearer_context


def _setup_catalog(db_path: str) -> str:
    """Initialise a fresh catalog and return a valid bearer token."""
    catalog.init(db_path)
    catalog.ensure_tokens_table()
    catalog.ensure_connections_table()

    token = catalog.create_token("test-token")
    return token["secret"]


def _create_connection(name: str = "my_conn", username: str = "root"):
    """Insert a connection and return its full row from the catalog."""
    return catalog.create_connection(
        name=name,
        host="db.example.com",
        port=3306,
        password_env="DB_PASSWORD",
        allowed_databases=["mydb"],
        username=username,
    )


def _call_tool(token: str) -> list[dict]:
    """Run the async ``list_connections`` MCP tool synchronously."""
    from duckdb_mcp.tools import list_connections as list_connections_tool

    return asyncio.run(list_connections_tool(ctx=bearer_context(token)))


# ---------------------------------------------------------------------------
# Field list and omissions
# ---------------------------------------------------------------------------


class TestMCPListConnections:
    """The MCP list_connections tool returns the expected fields and omits secrets."""

    def test_field_list(self):
        """The tool returns only id, name, allowed_databases, readonly, prod, username, host."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog(db_path)
            _create_connection()

            result = _call_tool(secret)

            assert len(result) == 1
            entry = result[0]
            allowed_keys = {"id", "name", "allowed_databases", "readonly", "prod", "username", "host"}
            assert set(entry.keys()) == allowed_keys, (
                f"Expected keys {allowed_keys}, got {set(entry.keys())}"
            )

    def test_allowed_databases_are_strict_order_without_default_schema(self):
        """The tool sorts allowed databases and omits default_schema."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog(db_path)
            catalog.create_connection(
                name="qimiolab",
                host="db.example.com",
                port=3306,
                password_env="DB_PASSWORD",
                allowed_databases=[
                    "qimiolab_uc_prod",
                    "qimiolab_interaction_prod",
                    "qimiolab_production_prod",
                    "qimiolab_device_prod",
                ],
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

    def test_omits_password_fields(self):
        """The tool result does NOT contain password_env, password, or port."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog(db_path)
            _create_connection()

            result = _call_tool(secret)

            assert len(result) == 1
            entry = result[0]
            assert "password_env" not in entry
            assert "password" not in entry
            assert "port" not in entry

    def test_omits_internal_fields(self):
        """The tool result does NOT contain connection_type, created_at, or default_schema."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog(db_path)
            _create_connection()

            result = _call_tool(secret)

            assert len(result) == 1
            entry = result[0]
            assert "connection_type" not in entry
            assert "created_at" not in entry
            assert "default_schema" not in entry

    def test_duckdb_mcp_internal_connection_is_absent(self):
        """The internal duckdb_mcp connection is not in the result."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog(db_path)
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
            secret = _setup_catalog(db_path)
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
            _create_connection()
            with TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False) as client:
                headers = {
                    "Accept": "application/json, text/event-stream",
                    "Authorization": f"Bearer {secret}",
                }
                url = "/mcp"
                initialized = client.post(url, headers=headers, json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1"},
                    },
                })
                assert initialized.status_code == 200
                headers["Mcp-Session-Id"] = initialized.headers["Mcp-Session-Id"]
                headers["Mcp-Protocol-Version"] = "2025-06-18"
                client.post(url, headers=headers, json={
                    "jsonrpc": "2.0", "method": "notifications/initialized",
                }).raise_for_status()

                def rpc(request_id, method, params):
                    response = client.post(url, headers=headers, json={
                        "jsonrpc": "2.0", "id": request_id, "method": method,
                        "params": params,
                    })
                    assert response.status_code == 200
                    data = next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
                    return json.loads(data)["result"]

                result = rpc(2, "tools/call", {"name": "list_connections", "arguments": {}})
                assert not result.get("isError"), result
                assert "my_conn" in json.dumps(result)

                headers["Authorization"] = "Bearer invalid-token"
                assert rpc(3, "tools/call", {"name": "list_connections", "arguments": {}})["isError"]

                del headers["Authorization"]
                calls = [
                    ("list_connections", {}),
                    ("query", {"sql": "SELECT 1", "connection_ids": []}),
                    ("execute", {"sql": "UPDATE example SET value = 1", "connection_ids": []}),
                ]
                with patch.object(catalog, "validate_bearer_token", wraps=catalog.validate_bearer_token) as validate:
                    for request_id, (name, arguments) in enumerate(calls, start=4):
                        result = rpc(request_id, "tools/call", {
                            "name": name,
                            "arguments": {**arguments, "token": secret},
                        })
                        assert result["isError"]
                    validate.assert_not_called()

                tools = rpc(7, "tools/list", {})["tools"]
                assert {tool["name"] for tool in tools} == {name for name, _ in calls}
                assert all("token" not in tool["inputSchema"]["properties"] for tool in tools)

        monkeypatch.setattr("uvicorn.run", verify)
        main(
            [
                "--catalog",
                str(catalog_path),
                "--theme",
                "lavender",
                "--profile",
                "debug",
            ]
        )

    def test_invalid_token_raises(self):
        """A made-up bearer token raises ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            _setup_catalog(db_path)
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
            secret = _setup_catalog(db_path)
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
            _setup_catalog(db_path)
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
            secret = _setup_catalog(db_path)
            _create_connection()

            # Before calling the tool, last_used_at should be None.
            tokens = catalog.list_tokens()
            assert tokens[0]["last_used_at"] is None

            result = _call_tool(secret)
            assert len(result) == 1

            # After a successful call, last_used_at should be set.
            tokens = catalog.list_tokens()
            assert tokens[0]["last_used_at"] is not None

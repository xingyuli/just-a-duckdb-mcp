"""Tests for ticket #4 — Agent lists connections via MCP tool."""

import asyncio
import secrets
import tempfile
from pathlib import Path

from duckdb_mcp import catalog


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

    return asyncio.run(list_connections_tool(token=token))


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
        # The tool signature only takes `token`, so a cookie value cannot be
        # passed as a substitute — the token validation will fail.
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
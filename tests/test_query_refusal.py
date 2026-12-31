"""Tests for ticket #7 — A refused read stores nothing."""

import asyncio
import tempfile
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from duckdb_mcp import catalog
from duckdb_mcp.catalog import module_rows
from mcp_test_support import bearer_context, create_database_connection


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _setup_catalog_with_connections(db_path: str) -> tuple[str, dict, dict]:
    """Initialise a fresh catalog with two connections, return (token, conn_a, conn_b)."""
    catalog.init(db_path)
    catalog.ensure_tokens_table()
    module_rows.migrate_open_catalog()

    token = catalog.create_token("test-token")

    conn_a = create_database_connection(
        name="srv1",
        host="localhost",
        port=3306,
        password_env="TEST_DB_PASSWORD",
        allowed_databases=["mydb"],
        default_schema="mydb",
        username="root",
    )
    conn_b = create_database_connection(
        name="srv2",
        host="localhost",
        port=3306,
        password_env="TEST_DB_PASSWORD",
        allowed_databases=["otherdb"],
        default_schema="otherdb",
        username="root",
    )

    return token["secret"], conn_a, conn_b


def _call_query_tool(sql: str, connection_ids: list[str], token: str) -> dict:
    """Run ``database_read`` synchronously."""
    from duckdb_mcp.connections.database.mcp_tools import DatabaseReadRequest, database_read

    return asyncio.run(database_read(
        connection_ids=connection_ids,
        request=DatabaseReadRequest(sql=sql),
        ctx=bearer_context(token),
    ))


def _count_catalog_rows(db_path: str) -> dict:
    """Count rows in catalog tables for change detection."""
    counts = {}
    for table in ("connections", "tokens", "proposals", "database_scripts", "database_script_connections"):
        rows = catalog.execute(
            f"SELECT COUNT(*) FROM duckdb_mcp.{table}"
        ).fetchone()
        counts[table] = rows[0]
    return counts


# ---------------------------------------------------------------------------
# Multi-statement refusal
# ---------------------------------------------------------------------------


class TestMultiStatementRefusal:
    """More than one statement is a tool error."""

    def test_multi_statement_raises(self):
        """Two SELECT statements raise ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="single SQL statement"):
                _call_query_tool(
                    "SELECT 1; SELECT 2", [conn_a["id"]], secret
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# Admin statement refusal
# ---------------------------------------------------------------------------


class TestAdminStatementRefusal:
    """Admin statements are rejected in database_read."""

    def test_attach_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="Admin statements"):
                _call_query_tool(
                    "ATTACH ':memory:' AS x", [conn_a["id"]], secret
                )

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_detach_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="Admin statements"):
                _call_query_tool("DETACH x", [conn_a["id"]], secret)

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_set_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="Admin statements"):
                _call_query_tool("SET threads = 1", [conn_a["id"]], secret)

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_pragma_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="Admin statements"):
                _call_query_tool("PRAGMA version", [conn_a["id"]], secret)

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_create_secret_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="Admin statements"):
                _call_query_tool(
                    "CREATE SECRET x (TYPE mysql)", [conn_a["id"]], secret
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# mysql_query / mysql_execute refusal
# ---------------------------------------------------------------------------


class TestMysqlFunctionRefusal:
    """Any use of mysql_query or mysql_execute is a tool error."""

    def test_mysql_query_usage_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="mysql_query"):
                _call_query_tool(
                    "SELECT mysql_query('db', 'SELECT 1')",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_mysql_query_in_comment_still_matches(self):
        """mysql_query inside a comment is still caught (case-insensitive, whole-word)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="mysql_query"):
                _call_query_tool("-- mysql_query", [conn_a["id"]], secret)

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_mysql_query_log_not_matched(self):
        """mysql_query_log does NOT match the mysql_query boundary check."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            # This should pass validation — mysql_query_log is not mysql_query.
            # It will fail at run_query (no actual MySQL), so we expect a
            # different error, not the mysql_query ValueError.
            try:
                _call_query_tool(
                    "SELECT mysql_query_log FROM srv1.mydb.t",
                    [conn_a["id"]],
                    secret,
                )
            except ValueError as e:
                assert "mysql_query" not in str(e), (
                    f"mysql_query_log should not match mysql_query: {e}"
                )
            except Exception:
                pass  # Expected — can't actually connect to MySQL.

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_mysql_execute_usage_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="mysql_execute"):
                _call_query_tool(
                    "SELECT mysql_execute('db', 'INSERT INTO t VALUES (1)')",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# Connection name verification
# ---------------------------------------------------------------------------


class TestConnectionNameVerification:
    """Connection names in SQL must match the connection ids provided."""

    def test_empty_connection_ids_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="At least one connection_id"):
                _call_query_tool("SELECT 1", [], secret)

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_name_mismatch_wrong_name(self):
        """IDs for conn_a but SQL references conn_b's name."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, conn_b = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="Connection names in SQL must match"):
                _call_query_tool(
                    "SELECT * FROM srv2.otherdb.mytable",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_name_mismatch_extra_name(self):
        """IDs for one connection but SQL uses two different names."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, conn_b = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="Connection names in SQL must match"):
                _call_query_tool(
                    "SELECT * FROM srv1.mydb.t1 JOIN srv2.otherdb.t2 ON t1.id = t2.id",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_unqualified_table_raises(self):
        """SELECT * FROM items (no conn.db.table) with a connection id raises."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="Connection names in SQL must match"):
                _call_query_tool(
                    "SELECT * FROM items",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after

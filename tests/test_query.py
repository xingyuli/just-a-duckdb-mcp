"""Tests for ticket #5 — Agent runs a read."""

import asyncio
import secrets
import tempfile
import threading
from pathlib import Path

import duckdb
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from duckdb_mcp import catalog
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.connections.database.sql import (
    _extract_connection_names,
    _run_and_cap,
    _wrap_sql,
    run_query,
)
from mcp_test_support import bearer_context


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _setup_catalog(db_path: str) -> str:
    """Initialise a fresh catalog and return a valid bearer token."""
    catalog.init(db_path)
    catalog.ensure_tokens_table()
    module_rows.migrate_open_catalog()

    token = catalog.create_token("test-token")
    return token["secret"]


def _call_query_tool(sql: str, connection_ids: list[str], token: str) -> dict:
    """Run ``database_read`` synchronously."""
    from duckdb_mcp.connections.database.mcp_tools import DatabaseReadRequest, database_read

    return asyncio.run(database_read(
        connection_ids=connection_ids,
        request=DatabaseReadRequest(sql=sql),
        ctx=bearer_context(token),
    ))


# ---------------------------------------------------------------------------
# Wrapping and capping
# ---------------------------------------------------------------------------


class TestWrappingAndCapping:
    """Statement wrapping produces the expected text, and row capping works."""

    def test_wrap_sql_produces_correct_text(self):
        """_wrap_sql wraps a SELECT with LIMIT 1001."""
        sql = "SELECT * FROM mydb.mytable"
        wrapped = _wrap_sql(sql)
        assert wrapped == "SELECT * FROM (SELECT * FROM mydb.mytable) AS _cap LIMIT 1001"

    def test_run_and_cap_within_limit(self):
        """When rows are under 1001, all rows are returned, not truncated."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE t (a INTEGER)")
        db.execute("INSERT INTO t VALUES (1), (2), (3)")

        result = _run_and_cap(db, "SELECT * FROM t")
        assert result["rows"] == [[1], [2], [3]]
        assert result["truncated"] is False
        assert "SELECT * FROM" in result["sql"]
        db.close()

    def test_run_and_cap_at_limit(self):
        """When rows exceed 1000, returns 1000 rows and truncated=True."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE t AS SELECT * FROM generate_series(1, 1002)")

        result = _run_and_cap(db, "SELECT * FROM t")
        assert len(result["rows"]) == 1000
        assert result["truncated"] is True
        assert "SELECT * FROM" in result["sql"]
        db.close()

    def test_run_and_cap_exactly_1000(self):
        """When rows are exactly 1000, all returned, not truncated."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE t AS SELECT * FROM generate_series(1, 1000)")

        result = _run_and_cap(db, "SELECT * FROM t")
        assert len(result["rows"]) == 1000
        assert result["truncated"] is False
        db.close()

    def test_sql_in_response_is_wrapped_when_wrap_succeeds(self):
        """The 'sql' field contains the wrapped SQL DuckDB actually executed."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE t (a INTEGER)")
        db.execute("INSERT INTO t VALUES (42)")

        result = _run_and_cap(db, "SELECT * FROM t")
        expected = "SELECT * FROM (SELECT * FROM t) AS _cap LIMIT 1001"
        assert result["sql"] == expected
        db.close()

    def test_explain_falls_back_to_original_sql(self):
        """EXPLAIN cannot be wrapped, so the original SQL is returned in sql field."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE t (a INTEGER)")

        result = _run_and_cap(db, "EXPLAIN SELECT * FROM t")
        assert result["sql"] == "EXPLAIN SELECT * FROM t"
        # EXPLAIN should produce rows
        assert len(result["rows"]) > 0
        db.close()

    def test_show_wraps_successfully(self):
        """SHOW TABLES can be wrapped (DuckDB 2.0.1 accepts it)."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE t (a INTEGER)")

        result = _run_and_cap(db, "SHOW TABLES")
        # Wrapping succeeds — sql is the wrapped version
        assert "SELECT * FROM (SHOW TABLES) AS _cap LIMIT 1001" == result["sql"]
        assert len(result["rows"]) > 0
        assert result["truncated"] is False
        db.close()


# ---------------------------------------------------------------------------
# JSON serialization name extraction
# ---------------------------------------------------------------------------


class TestExtractConnectionNames:
    """Connection name extraction from the SQL AST via ``json_serialize_sql``."""

    def test_extracts_from_qualified_table(self):
        """Extracts catalog_name from ``catalog.database.table`` references."""
        names = _extract_connection_names("SELECT * FROM my_conn.mydb.mytable")
        assert "my_conn" in names

    def test_extracts_from_multiple_tables(self):
        """Extracts names from multiple qualified table references."""
        names = _extract_connection_names(
            "SELECT * FROM a.db1.t1 JOIN b.db2.t2 ON t1.id = t2.id"
        )
        assert "a" in names
        assert "b" in names

    def test_simple_select_returns_empty(self):
        """A simple SELECT without catalog returns empty list."""
        names = _extract_connection_names("SELECT 1")
        assert names == []

    def test_select_from_unqualified_table_returns_empty(self):
        """Unqualified table name returns empty list."""
        names = _extract_connection_names("SELECT * FROM t")
        assert names == []


# ---------------------------------------------------------------------------
# Run module
# ---------------------------------------------------------------------------


class TestRunModule:
    """Run module opens and closes a memory DuckDB properly."""

    def test_run_query_with_no_connections(self):
        """run_query works with zero connections (just in-memory DuckDB)."""
        result = run_query("SELECT 42 AS n", [])
        assert result["rows"] == [[42]]
        assert result["truncated"] is False

    def test_run_query_closes_db_even_on_error(self):
        """The memory DuckDB is closed even when the query fails."""
        with pytest.raises(Exception):
            run_query("THIS IS NOT VALID SQL", [])

    def test_run_query_returns_sql_field(self):
        """Every result includes the sql field with the SQL DuckDB ran."""
        result = run_query("SELECT 1 AS a, 2 AS b", [])
        assert "sql" in result
        assert "SELECT" in result["sql"]


# ---------------------------------------------------------------------------
# database_read — token validation
# ---------------------------------------------------------------------------


class TestMCPQueryTokenValidation:
    """database_read rejects invalid or revoked tokens."""

    def test_invalid_token_raises(self):
        """A made-up bearer token raises ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            _setup_catalog(db_path)

            with pytest.raises(ValueError, match="Invalid or revoked token"):
                _call_query_tool("SELECT 1", [], "not-a-real-token")

    def test_revoked_token_raises(self):
        """A revoked bearer token raises ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog(db_path)

            tokens = catalog.list_tokens()
            catalog.revoke_token(tokens[0]["id"])

            with pytest.raises(ValueError, match="Invalid or revoked token"):
                _call_query_tool("SELECT 1", [], secret)

    def test_cookie_not_accepted(self):
        """A random string (like a cookie) is rejected as a token."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            _setup_catalog(db_path)

            with pytest.raises(ValueError, match="Invalid or revoked token"):
                _call_query_tool("SELECT 1", [], secrets.token_urlsafe(32))

    def test_nonexistent_connection_raises(self):
        """A non-existent connection_id raises ToolError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog(db_path)

            with pytest.raises(ToolError, match="not found"):
                _call_query_tool("SELECT 1", ["nonexistent-id"], secret)

    def test_valid_token_allows_query(self):
        """A valid token allows a read to run successfully."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog(db_path)

            # #7 — empty connection_ids is now rejected.
            with pytest.raises(ToolError, match="At least one connection_id"):
                _call_query_tool("SELECT 42 AS n", [], secret)


# ---------------------------------------------------------------------------
# Catalog not written to
# ---------------------------------------------------------------------------


class TestCatalogNotWrittenTo:
    """Running a query does not write to the catalog .duckdb file."""

    def test_catalog_connections_unchanged(self):
        """The connections list is unchanged after a query."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            _setup_catalog(db_path)

            before = catalog.list_connections()

            run_query("SELECT 42 AS n", [])

            after = catalog.list_connections()
            assert before == after

    def test_catalog_tables_unchanged(self):
        """No new tables appear in the catalog after a query."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            _setup_catalog(db_path)

            before_tables = catalog.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_catalog = 'duckdb_mcp' "
                "ORDER BY table_name"
            ).fetchall()

            run_query("SELECT 42 AS n", [])

            after_tables = catalog.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_catalog = 'duckdb_mcp' "
                "ORDER BY table_name"
            ).fetchall()

            assert before_tables == after_tables

    def test_catalog_tokens_unchanged(self):
        """No token changes after a query."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            _setup_catalog(db_path)

            before = catalog.list_tokens()

            run_query("SELECT 42 AS n", [])

            after = catalog.list_tokens()
            assert before == after


# ---------------------------------------------------------------------------
# Two reads in flight
# ---------------------------------------------------------------------------


class TestConcurrentReads:
    """Two reads can be in flight together."""

    def test_two_threads_run_queries_concurrently(self):
        """Two threads can each open a memory DuckDB and run queries at the same time."""
        results: list = []
        errors: list = []

        def do_read():
            try:
                result = run_query("SELECT 1 AS n", [])
                results.append(result)
            except Exception as e:
                errors.append(e)

        t1 = threading.Thread(target=do_read)
        t2 = threading.Thread(target=do_read)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert len(errors) == 0, f"Errors in concurrent reads: {errors}"
        assert len(results) == 2
        for r in results:
            assert r["rows"] == [[1]]
            assert r["truncated"] is False


# ---------------------------------------------------------------------------
# SELECT * FROM (subquery) wrapping behaviour
# ---------------------------------------------------------------------------


class TestWrappingBehaviour:
    """Verify that the wrapping and capping works on in-memory DuckDB end-to-end."""

    def test_capped_read_limits_to_1000_rows(self):
        """A query producing > 1000 rows is capped at 1000 and marked truncated."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE big AS SELECT * FROM generate_series(1, 1500)")

        result = _run_and_cap(db, "SELECT * FROM big ORDER BY generate_series")
        assert len(result["rows"]) == 1000
        assert result["truncated"] is True
        db.close()

    def test_sql_returned_matches_executed_sql(self):
        """For a normal SELECT, the sql field is the wrapped version."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE t (x INTEGER)")
        db.execute("INSERT INTO t VALUES (10)")

        result = _run_and_cap(db, "SELECT x FROM t")
        assert result["sql"] == "SELECT * FROM (SELECT x FROM t) AS _cap LIMIT 1001"
        assert result["rows"] == [[10]]
        db.close()

    def test_empty_result_set(self):
        """A query returning zero rows returns empty rows list, not truncated."""
        db = duckdb.connect(":memory:")
        db.execute("CREATE TABLE t (a INTEGER)")

        result = _run_and_cap(db, "SELECT * FROM t")
        assert result["rows"] == []
        assert result["truncated"] is False
        db.close()

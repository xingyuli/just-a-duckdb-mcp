"""Tests for ticket #8 — A refused write stores nothing."""

import asyncio
import tempfile
import threading
import time
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from duckdb_mcp import catalog
from duckdb_mcp.catalog import module_rows
from mcp_test_support import bearer_context, create_database_connection


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _setup_catalog_with_connections(
    db_path: str,
) -> tuple[str, dict, dict]:
    """Initialise a fresh catalog with two connections, return (token, conn_a, conn_b).

    conn_a is ``srv1`` (writable), conn_b is ``srv2`` (writable).
    """
    catalog.init(db_path)
    catalog.ensure_tokens_table()
    module_rows.migrate_open_catalog()
    catalog.ensure_scripts_table()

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


def _setup_catalog_with_readonly_connections(
    db_path: str,
) -> tuple[str, dict, dict]:
    """Initialise a fresh catalog with two READ-ONLY connections."""
    catalog.init(db_path)
    catalog.ensure_tokens_table()
    module_rows.migrate_open_catalog()
    catalog.ensure_scripts_table()

    token = catalog.create_token("test-token")

    conn_ro_a = create_database_connection(
        name="srv_ro1",
        host="localhost",
        port=3306,
        password_env="TEST_DB_PASSWORD",
        allowed_databases=["mydb"],
        default_schema="mydb",
        username="root",
        readonly=True,
    )
    conn_ro_b = create_database_connection(
        name="srv_ro2",
        host="localhost",
        port=3306,
        password_env="TEST_DB_PASSWORD",
        allowed_databases=["otherdb"],
        default_schema="otherdb",
        username="root",
        readonly=True,
    )

    return token["secret"], conn_ro_a, conn_ro_b


def _call_execute_tool(
    sql: str,
    connection_ids: list[str],
    token: str,
    wait_registry: dict[str, threading.Event] | None = None,
    wait_results: dict[str, dict] | None = None,
) -> dict:
    """Run ``database_propose_change`` synchronously."""
    import duckdb_mcp.tools as tools_module

    if wait_registry is None:
        wait_registry = {}
    if wait_results is None:
        wait_results = {}

    tools_module.wait_registry = wait_registry
    tools_module.wait_results = wait_results

    from duckdb_mcp.connections.database.mcp_tools import (
        DatabaseChangeRequest,
        database_propose_change,
    )

    return asyncio.run(database_propose_change(
        connection_ids=connection_ids,
        request=DatabaseChangeRequest(sql=sql),
        ctx=bearer_context(token),
    ))


def _count_catalog_rows(db_path: str) -> dict:
    """Count rows in catalog tables for change detection."""
    counts = {}
    for table in ("connections", "tokens", "scripts"):
        rows = catalog.execute(
            f"SELECT COUNT(*) FROM duckdb_mcp.{table}"
        ).fetchone()
        counts[table] = rows[0]
    return counts


# ---------------------------------------------------------------------------
# Pure read refusal
# ---------------------------------------------------------------------------


class TestPureReadRefusal:
    """A pure read sent to execute is a tool error and stores nothing."""

    @pytest.mark.parametrize("sql", [
        "SELECT 1 FROM srv1.mydb.t",
        "-- 查询\nwith/* scope */ picked AS (SELECT 1 FROM srv1.mydb.t) SELECT * FROM picked",
    ])
    def test_select_refused(self, sql, monkeypatch):
        async def unexpected_submit(*args):
            pytest.fail("A read-only script reached the approval queue")

        monkeypatch.setattr("duckdb_mcp.connections.database.mcp_tools.submit_script", unexpected_submit)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="only read statements"):
                _call_execute_tool(
                    sql,
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# Admin statement refusal
# ---------------------------------------------------------------------------


class TestAdminStatementRefusal:
    """A script with an admin statement stores nothing."""

    def test_attach_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="admin statements"):
                _call_execute_tool(
                    "ATTACH ':memory:' AS x; INSERT INTO srv1.mydb.t VALUES (1)",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_set_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="admin statements"):
                _call_execute_tool(
                    "SET threads = 1; INSERT INTO srv1.mydb.t VALUES (1)",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_create_secret_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="admin statements"):
                _call_execute_tool(
                    "CREATE SECRET x (TYPE mysql); INSERT INTO srv1.mydb.t VALUES (1)",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# mysql_query / mysql_execute refusal
# ---------------------------------------------------------------------------


class TestMysqlFunctionRefusal:
    """Any use of mysql_query or mysql_execute stores nothing.

    SQL includes a write to bypass the pure-read check (which happens before
    the mysql check per the ticket #8 definition).
    """

    def test_mysql_query_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="mysql_query"):
                _call_execute_tool(
                    "INSERT INTO srv1.mydb.t VALUES (1); SELECT mysql_query('db', 'SELECT 1')",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_mysql_execute_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="mysql_execute"):
                _call_execute_tool(
                    "INSERT INTO srv1.mydb.t VALUES (1); SELECT mysql_execute('db', 'INSERT INTO t VALUES (1)')",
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
                _call_execute_tool(
                    "INSERT INTO srv1.mydb.t VALUES (1); -- mysql_query",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# Empty connection_ids refusal
# ---------------------------------------------------------------------------


class TestEmptyConnectionIdsRefusal:
    """An empty set of connection ids stores nothing."""

    def test_empty_connection_ids_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, _ = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(ToolError, match="At least one connection_id"):
                _call_execute_tool(
                    "INSERT INTO srv1.mydb.t VALUES (1)",
                    [],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# Connection name mismatch refusal
# ---------------------------------------------------------------------------


class TestConnectionNameMismatchRefusal:
    """A name mismatch stores nothing.

    Uses SELECT statements because only SELECT exposes catalog_name in the
    DuckDB AST — INSERT and other DML don't carry it.
    """

    def test_name_mismatch_wrong_connection(self):
        """IDs for srv1 but SQL references srv2."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, conn_b = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(
                ToolError, match="Connection names in SQL must match"
            ):
                # Must include a write to pass the pure-read check.
                _call_execute_tool(
                    "INSERT INTO srv1.mydb.t VALUES (1); SELECT * FROM srv2.otherdb.t",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after

    def test_name_mismatch_extra_name(self):
        """IDs for one connection but SQL uses multiple names."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_a, conn_b = _setup_catalog_with_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(
                ToolError, match="Connection names in SQL must match"
            ):
                _call_execute_tool(
                    "INSERT INTO srv1.mydb.t1 VALUES (1); SELECT * FROM srv1.mydb.t1 JOIN srv2.otherdb.t2 ON t1.id = t2.id",
                    [conn_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# All read-only refusal
# ---------------------------------------------------------------------------


class TestAllReadOnlyRefusal:
    """A non-read whose named connections are all read-only stores nothing."""

    def test_all_readonly_refused(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret, conn_ro_a, _ = _setup_catalog_with_readonly_connections(db_path)
            before = _count_catalog_rows(db_path)

            with pytest.raises(
                ToolError, match="All connections are read-only"
            ):
                _call_execute_tool(
                    "INSERT INTO srv_ro1.mydb.t VALUES (1)",
                    [conn_ro_a["id"]],
                    secret,
                )

            after = _count_catalog_rows(db_path)
            assert before == after


# ---------------------------------------------------------------------------
# Not all read-only — write succeeds
# ---------------------------------------------------------------------------


class TestNotAllReadOnlySucceeds:
    """When at least one connection is writable, the execute proceeds."""

    def test_one_writable_succeeds(self):
        """One read-only, one writable — INSERT stores a script in WAIT_FOR_APPROVAL."""
        import secrets as secrets_module
        from contextlib import asynccontextmanager

        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from unittest.mock import patch

        from duckdb_mcp.api import create_api_router
        from mcp_test_support import mcp_app

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            catalog.init(db_path)
            catalog.ensure_tokens_table()
            module_rows.migrate_open_catalog()
            catalog.ensure_scripts_table()

            token = catalog.create_token("test-token")
            secret = token["secret"]

            # One read-only, one writable.
            conn_ro = create_database_connection(
                name="srv_ro",
                host="localhost",
                port=3306,
                password_env="TEST_DB_PASSWORD",
                allowed_databases=["ro_db"],
                default_schema="ro_db",
                username="root",
                readonly=True,
            )
            conn_rw = create_database_connection(
                name="srv_rw",
                host="localhost",
                port=3306,
                password_env="TEST_DB_PASSWORD",
                allowed_databases=["rw_db"],
                default_schema="rw_db",
                username="root",
                readonly=False,
            )

            wait_reg: dict[str, threading.Event] = {}
            wait_res: dict[str, dict] = {}

            result_holder: dict = {}

            def do_execute():
                result_holder["result"] = _call_execute_tool(
                    "INSERT INTO srv_rw.rw_db.t VALUES (1)",
                    [conn_ro["id"], conn_rw["id"]],
                    secret,
                    wait_reg,
                    wait_res,
                )

            t = threading.Thread(target=do_execute)
            t.start()

            # Give the proposal tool time to create the script.
            time.sleep(0.3)

            # Verify a script was stored.
            scripts = catalog.list_scripts()
            assert len(scripts) == 1
            assert scripts[0]["state"] == "WAIT_FOR_APPROVAL"
            assert scripts[0]["sql"] == "INSERT INTO srv_rw.rw_db.t VALUES (1)"

            # Approve to unblock.
            pw = secrets_module.token_urlsafe(16)
            active_sessions: set[str] = set()

            @asynccontextmanager
            async def lifespan(app: FastAPI):
                async with mcp_app.session_manager.run():
                    yield

            app = FastAPI(lifespan=lifespan)
            app.mount("/mcp", mcp_app.streamable_http_app())
            api_router = create_api_router(
                pw, active_sessions, wait_reg, wait_res
            )
            app.include_router(api_router, prefix="/api")

            client = TestClient(app)

            # Login.
            resp = client.post("/api/login", json={"password": pw})
            cookie = None
            for header in resp.headers.get_list("set-cookie"):
                if header.startswith("duckdb_mcp_session="):
                    cookie = header.split(";")[0].split("=", 1)[1]
            assert cookie is not None

            script_id = scripts[0]["id"]
            with patch("duckdb_mcp.connections.database.sql.run_execute") as mock_run:
                mock_run.return_value = {}
                resp = client.post(
                    f"/api/scripts/{script_id}/approve",
                    cookies={"duckdb_mcp_session": cookie},
                )
            assert resp.status_code == 200

            t.join(timeout=5)
            assert not t.is_alive()

            result = result_holder.get("result", {})
            assert result["state"] == "APPROVED"

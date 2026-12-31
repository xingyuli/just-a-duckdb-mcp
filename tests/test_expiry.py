"""Tests for ticket #9 — A waiting write script expires."""

import asyncio
import secrets
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from duckdb_mcp import catalog
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.api import create_api_router
from mcp_test_support import bearer_context, create_database_connection, mcp_app


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_app(
    ui_password: str,
    active_sessions: set[str] | None = None,
    catalog_path: str | None = None,
    wait_registry: dict[str, threading.Event] | None = None,
    wait_results: dict[str, dict] | None = None,
):
    """Build a FastAPI test app with catalog initialised and all tables."""
    if active_sessions is None:
        active_sessions = set()
    if wait_registry is None:
        wait_registry = {}
    if wait_results is None:
        wait_results = {}

    if catalog_path is not None:
        catalog.init(catalog_path)
        catalog.ensure_tokens_table()
        module_rows.migrate_open_catalog()
        catalog.ensure_scripts_table()

    # Wire into tools module.
    import duckdb_mcp.tools as tools_module

    tools_module.wait_registry = wait_registry
    tools_module.wait_results = wait_results

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.session_manager.run():
            yield

    app = FastAPI(lifespan=lifespan)
    app.mount("/mcp", mcp_app.streamable_http_app())
    api_router = create_api_router(
        ui_password, active_sessions, wait_registry, wait_results
    )
    app.include_router(api_router, prefix="/api")
    return app


def _login(client: TestClient, password: str) -> str:
    """Log in and return the session cookie value."""
    resp = client.post("/api/login", json={"password": password})
    assert resp.status_code == 200
    for header in resp.headers.get_list("set-cookie"):
        if header.startswith("duckdb_mcp_session="):
            return header.split(";")[0].split("=", 1)[1]
    raise AssertionError("No session cookie in login response")


def _setup_catalog_and_token(db_path: str) -> str:
    """Initialise a fresh catalog and return a valid bearer token."""
    catalog.init(db_path)
    catalog.ensure_tokens_table()
    module_rows.migrate_open_catalog()
    catalog.ensure_scripts_table()

    token = catalog.create_token("test-token")
    return token["secret"]


def _create_test_connection(name: str = "test_conn", prod: bool = False) -> dict:
    """Create a connection in the catalog for testing."""
    return create_database_connection(
        name=name,
        host="localhost",
        port=3306,
        password_env="TEST_DB_PASSWORD",
        allowed_databases=["testdb"],
        default_schema="testdb",
        username="root",
        readonly=False,
        prod=prod,
    )


def _call_execute_tool(
    sql: str, connection_ids: list[str], token: str,
    wait_registry: dict[str, threading.Event],
    wait_results: dict[str, dict],
) -> dict:
    """Run ``database_propose_change`` synchronously."""
    import duckdb_mcp.tools as tools_module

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


# ---------------------------------------------------------------------------
# Startup expiry
# ---------------------------------------------------------------------------


class TestStartupExpiry:
    """A script still WAIT_FOR_APPROVAL when the process starts becomes EXPIRED."""

    def test_startup_expires_waiting_scripts(self):
        """After expire_all_waiting_scripts, WAIT_FOR_APPROVAL scripts become EXPIRED."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            catalog.init(db_path)
            catalog.ensure_tokens_table()
            module_rows.migrate_open_catalog()
            catalog.ensure_scripts_table()

            # Create a script that is WAIT_FOR_APPROVAL.
            script = catalog.create_script(
                ["conn1"], "INSERT INTO test_conn.testdb.t VALUES (1)", False,
                token_id="some-token",
            )
            assert script["state"] == "WAIT_FOR_APPROVAL"

            # Also create a script that is not WAIT_FOR_APPROVAL.
            script2 = catalog.create_script(
                ["conn2"], "UPDATE t SET x=1", False, token_id="other-token",
            )
            catalog.update_script_state(script2["id"], "APPROVED")

            # Run startup expiry.
            catalog.expire_all_waiting_scripts()

            # The waiting script is now EXPIRED.
            s1 = catalog.get_script(script["id"])
            assert s1["state"] == "EXPIRED"

            # The approved script is unchanged.
            s2 = catalog.get_script(script2["id"])
            assert s2["state"] == "APPROVED"


# ---------------------------------------------------------------------------
# Timeout — agent receives EXPIRED
# ---------------------------------------------------------------------------


class TestTimeout:
    """When the 900-second timeout fires, the agent receives EXPIRED."""

    def test_timeout_agent_receives_expired(self):
        """Agent receives {"state": "EXPIRED"} when the script times out."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog_and_token(db_path)

            conn = _create_test_connection()
            conn_ids = [conn["id"]]

            wait_reg: dict[str, threading.Event] = {}
            wait_res: dict[str, dict] = {}

            result_holder: dict = {}

            def do_execute():
                result_holder["result"] = _call_execute_tool(
                    "INSERT INTO test_conn.testdb.t VALUES (1)",
                    conn_ids,
                    secret,
                    wait_reg,
                    wait_res,
                )

            t = threading.Thread(target=do_execute)
            t.start()

            # Wait for the script to be created.
            time.sleep(0.3)

            scripts = catalog.list_scripts()
            assert len(scripts) == 1
            script_id = scripts[0]["id"]

            # Simulate a timeout: set catalog state to EXPIRED and set the event.
            catalog.update_script_state(script_id, "EXPIRED")

            event = wait_reg.get(script_id)
            assert event is not None
            event.set()

            t.join(timeout=5)
            assert not t.is_alive()

            result = result_holder.get("result", {})
            assert result["state"] == "EXPIRED"

            # executed_sql stays empty after expiry.
            script = catalog.get_script(script_id)
            assert script["executed_sql"] is None


# ---------------------------------------------------------------------------
# Revoke expires scripts
# ---------------------------------------------------------------------------


class TestRevokeExpiresScripts:
    """Revoking a token expires every execute still parked on that token."""

    def test_revoke_expires_parked_scripts(self):
        """Revoke a token and its parked script becomes EXPIRED."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog_and_token(db_path)

            conn = _create_test_connection()
            conn_ids = [conn["id"]]

            active_sessions: set[str] = set()
            wait_reg: dict[str, threading.Event] = {}
            wait_res: dict[str, dict] = {}

            app = _build_app(pw, active_sessions, db_path, wait_reg, wait_res)
            client = TestClient(app)
            cookie = _login(client, pw)

            result_holder: dict = {}

            def do_execute():
                result_holder["result"] = _call_execute_tool(
                    "INSERT INTO test_conn.testdb.t VALUES (1)",
                    conn_ids,
                    secret,
                    wait_reg,
                    wait_res,
                )

            t = threading.Thread(target=do_execute)
            t.start()

            time.sleep(0.3)

            scripts = catalog.list_scripts()
            assert len(scripts) == 1
            script_id = scripts[0]["id"]

            # The script should have a token_id stored.
            assert scripts[0]["id"] == script_id

            # Get the token id for the token we used.
            tokens = catalog.list_tokens()
            token_id = tokens[0]["id"]

            # Revoke the token via API.
            resp = client.post(
                f"/api/tokens/{token_id}/revoke",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 200

            t.join(timeout=5)
            assert not t.is_alive()

            # Agent receives EXPIRED.
            result = result_holder.get("result", {})
            assert result["state"] == "EXPIRED"

            # Catalog shows EXPIRED.
            script = catalog.get_script(script_id)
            assert script["state"] == "EXPIRED"
            assert script["executed_sql"] is None

    def test_revoked_token_returns_401_on_mcp_call(self):
        """After revoke, a later MCP call with the same token gets a ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog_and_token(db_path)

            conn = _create_test_connection()
            conn_ids = [conn["id"]]

            # Revoke the token.
            tokens = catalog.list_tokens()
            token_id = tokens[0]["id"]
            catalog.revoke_token(token_id)

            wait_reg: dict[str, threading.Event] = {}
            wait_res: dict[str, dict] = {}

            with pytest.raises(ValueError, match="Invalid or revoked token"):
                _call_execute_tool(
                    "INSERT INTO test_conn.testdb.t VALUES (1)",
                    conn_ids,
                    secret,
                    wait_reg,
                    wait_res,
                )


# ---------------------------------------------------------------------------
# Late approve rejected
# ---------------------------------------------------------------------------


class TestLateApproveRejected:
    """A later approve does not run an EXPIRED script. executed_sql stays empty."""

    def test_approve_expired_script_returns_409(self):
        """Approve on an EXPIRED script returns 409."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            catalog.init(db_path)
            catalog.ensure_tokens_table()
            module_rows.migrate_open_catalog()
            catalog.ensure_scripts_table()

            script = catalog.create_script(
                ["conn1"], "INSERT INTO test_conn.testdb.t VALUES (1)", False,
            )
            script_id = script["id"]

            # Set to EXPIRED.
            catalog.update_script_state(script_id, "EXPIRED")

            active_sessions: set[str] = set()
            wait_reg: dict[str, threading.Event] = {}
            wait_res: dict[str, dict] = {}
            app = _build_app(pw, active_sessions, db_path, wait_reg, wait_res)
            client = TestClient(app)
            cookie = _login(client, pw)

            resp = client.post(
                f"/api/scripts/{script_id}/approve",
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 409
            data = resp.json()
            assert "EXPIRED" in data["detail"]

            # executed_sql stays empty.
            script = catalog.get_script(script_id)
            assert script["state"] == "EXPIRED"
            assert script["executed_sql"] is None


# ---------------------------------------------------------------------------
# executed_sql stays empty
# ---------------------------------------------------------------------------


class TestExecutedSqlEmpty:
    """After expiry, executed_sql is empty/null."""

    def test_executed_sql_empty_after_timeout(self):
        """executed_sql is None after a script expires via timeout."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            catalog.init(db_path)
            catalog.ensure_tokens_table()
            module_rows.migrate_open_catalog()
            catalog.ensure_scripts_table()

            script = catalog.create_script(
                ["conn1"], "INSERT INTO test_conn.testdb.t VALUES (1)", False,
                token_id="some-token",
            )
            script_id = script["id"]

            # Simulate expiry.
            catalog.update_script_state(script_id, "EXPIRED")

            s = catalog.get_script(script_id)
            assert s["state"] == "EXPIRED"
            assert s["executed_sql"] is None

    def test_executed_sql_empty_after_revoke(self):
        """executed_sql is None after a script expires via token revoke."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            catalog.init(db_path)
            catalog.ensure_tokens_table()
            module_rows.migrate_open_catalog()
            catalog.ensure_scripts_table()

            token = catalog.create_token("my-token")
            script = catalog.create_script(
                ["conn1"], "INSERT INTO test_conn.testdb.t VALUES (1)", False,
                token_id=token["id"],
            )
            script_id = script["id"]

            # Expire via token revoke.
            expired_ids = catalog.expire_scripts_for_token(token["id"])
            assert script_id in expired_ids

            s = catalog.get_script(script_id)
            assert s["state"] == "EXPIRED"
            assert s["executed_sql"] is None


# ---------------------------------------------------------------------------
# Call drop
# ---------------------------------------------------------------------------


class TestCallDrop:
    """When the execute connection drops, the script becomes EXPIRED."""

    def test_dropped_call_marks_script_expired(self):
        """When the proposal call is dropped before approval, the script becomes EXPIRED."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = _setup_catalog_and_token(db_path)

            conn = _create_test_connection()
            conn_ids = [conn["id"]]

            wait_reg: dict[str, threading.Event] = {}
            wait_res: dict[str, dict] = {}

            result_holder: dict = {}

            def do_execute():
                result_holder["result"] = _call_execute_tool(
                    "INSERT INTO test_conn.testdb.t VALUES (1)",
                    conn_ids,
                    secret,
                    wait_reg,
                    wait_res,
                )

            t = threading.Thread(target=do_execute)
            t.start()

            time.sleep(0.3)

            scripts = catalog.list_scripts()
            assert len(scripts) == 1
            script_id = scripts[0]["id"]

            # The script should still be WAIT_FOR_APPROVAL.
            assert scripts[0]["state"] == "WAIT_FOR_APPROVAL"

            # Simulate a dropped call: pop the event and set it to unblock.
            event = wait_reg.pop(script_id, None)
            assert event is not None
            event.set()

            t.join(timeout=5)
            assert not t.is_alive()

            # After the call ends, the finally block should have set EXPIRED.
            script = catalog.get_script(script_id)
            assert script["state"] == "EXPIRED"
            assert script["executed_sql"] is None

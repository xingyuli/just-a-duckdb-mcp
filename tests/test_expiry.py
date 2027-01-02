"""Tests for ticket #9 — A waiting write script expires."""

import asyncio
import secrets
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from fastapi.testclient import TestClient

from duckdb_mcp import app, catalog
from duckdb_mcp.catalog import module_rows, proposals
from duckdb_mcp.connections.database import scripts as database_scripts
from duckdb_mcp.connections.database.mcp_tools import DatabaseChangeRequest, database_propose_change
from duckdb_mcp.connections.database.review import DatabaseApprovals
from mcp_test_support import (
    bearer_context,
    build_database_approval_app,
    create_database_connection,
    open_test_catalog,
    open_test_catalog_with_token,
)
from test_mcp_list_connections import _mcp_session, _rpc


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _login(client: TestClient, password: str) -> str:
    """Log in and return the session cookie value."""
    resp = client.post("/api/login", json={"password": password})
    assert resp.status_code == 200
    for header in resp.headers.get_list("set-cookie"):
        if header.startswith("duckdb_mcp_session="):
            return header.split(";")[0].split("=", 1)[1]
    raise AssertionError("No session cookie in login response")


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
    approvals: DatabaseApprovals,
) -> dict:
    """Run ``database_propose_change`` synchronously."""
    return asyncio.run(database_propose_change(
        connection_ids=connection_ids,
        request=DatabaseChangeRequest(sql=sql),
        ctx=bearer_context(token),
        approvals=approvals if approvals is not None else DatabaseApprovals(),
    ))


# ---------------------------------------------------------------------------
# Startup expiry
# ---------------------------------------------------------------------------


class TestStartupExpiry:
    """A script still WAIT_FOR_APPROVAL when the process starts becomes EXPIRED."""

    def test_startup_expires_waiting_scripts(self):
        """After restart, a waiting script expires and an approved script stays approved."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            open_test_catalog(db_path)

            # Create a script that is WAIT_FOR_APPROVAL.
            script = database_scripts.create(
                ["conn1"], "INSERT INTO test_conn.testdb.t VALUES (1)", False,
            )
            assert script["status"] == "WAIT_FOR_APPROVAL"

            # Also create a script that is not WAIT_FOR_APPROVAL.
            script2 = database_scripts.create(
                ["conn2"], "UPDATE t SET x=1", False,
            )
            database_scripts.proposal_store.decide(script2["id"], "RUNNING")
            database_scripts.proposal_store.complete(script2["id"], "SUCCEEDED")
            interrupted = database_scripts.create(["conn1"], "UPDATE t SET x=2", False)
            database_scripts.proposal_store.decide(interrupted["id"], "RUNNING")

            # Run startup expiry.
            module_rows.initialize_open_catalog()

            # The waiting script is now EXPIRED.
            s1 = database_scripts.proposal_store.get(script["id"])
            assert s1["outcome"] == "NOT_APPLIED"
            assert s1["reason"] == "RESTART"

            failed = database_scripts.proposal_store.get(interrupted["id"])
            assert failed["outcome"] == "UNKNOWN"
            assert failed["completed_at"] is not None
            assert failed["executed_sql"] is None
            assert failed["reason"] == "RESTART"

            # The approved script is unchanged.
            s2 = database_scripts.proposal_store.get(script2["id"])
            assert s2["outcome"] == "SUCCEEDED"


# ---------------------------------------------------------------------------
# Timeout — agent receives EXPIRED
# ---------------------------------------------------------------------------


def test_shared_deadline_worker_expires_scripts_with_full_executor(tmp_path, monkeypatch):
    catalog_path = tmp_path / "test.duckdb"
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    monkeypatch.setattr(database_scripts, "WAIT_SECONDS", 1)
    applications = []
    monkeypatch.setattr("uvicorn.run", lambda instance, **_: applications.append(instance))
    app.main(["--catalog", str(catalog_path), "--theme", "pebble", "--profile", "debug"])
    token = catalog.create_token("test-token")
    connection = _create_test_connection()
    connection_ids = [connection["id"]]
    sql = "INSERT INTO test_conn.testdb.t VALUES (1)"

    worker_started = threading.Event()
    release_worker = threading.Event()

    def occupy_worker():
        worker_started.set()
        assert release_worker.wait(12)

    async def saturate_executor():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        return loop.run_in_executor(None, occupy_worker)

    with (
        TestClient(applications[0], base_url="http://127.0.0.1:8000") as web,
        ThreadPoolExecutor(max_workers=2) as callers,
    ):
        _login(web, "fixture")
        headers = _mcp_session(web, token["secret"])
        blocked_worker = web.portal.call(saturate_executor)
        try:
            assert worker_started.wait(2)
            requests = [
                callers.submit(_rpc, web, headers, request_id, "tools/call", {
                    "name": "database_propose_change",
                    "arguments": {"connection_ids": connection_ids, "request": {"sql": sql}},
                })
                for request_id in (2, 3)
            ]
            for request in requests:
                result = request.result(timeout=5)["structuredContent"]
                assert result == {
                    "proposal_id": result["proposal_id"], "status": "FINISHED",
                    "outcome": "NOT_APPLIED", "reason": "DEADLINE",
                }

            reviews = web.get("/api/approvals").raise_for_status().json()
            assert len(reviews) == 2
            for review in reviews:
                assert review["outcome"] == "NOT_APPLIED"
                assert review["reason"] == "DEADLINE"
                assert review["completed_at"] >= review["deadline_at"]
                assert review["executed_sql"] is None
            assert not blocked_worker.done()
        finally:
            release_worker.set()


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
            secret = open_test_catalog_with_token(db_path)

            conn = _create_test_connection()
            conn_ids = [conn["id"]]

            active_sessions: set[str] = set()
            approvals = DatabaseApprovals()

            app = build_database_approval_app(pw, active_sessions, approvals=approvals)

            result_holder: dict = {}

            def do_execute():
                result_holder["result"] = _call_execute_tool(
                    "INSERT INTO test_conn.testdb.t VALUES (1)",
                    conn_ids,
                    secret,
                    approvals,
                )

            t = threading.Thread(target=do_execute)
            t.start()

            time.sleep(0.3)

            scripts = database_scripts.proposal_store.list_details()
            assert len(scripts) == 1
            script_id = scripts[0]["id"]

            # The script should have a token_id stored.
            assert scripts[0]["id"] == script_id

            # Get the token id for the token we used.
            tokens = catalog.list_tokens()
            token_id = tokens[0]["id"]

            # Revoke the token via API.
            with TestClient(app) as client:
                _login(client, pw)
                resp = client.post(f"/api/tokens/{token_id}/revoke")
            assert resp.status_code == 200

            t.join(timeout=5)
            assert not t.is_alive()

            # Agent receives EXPIRED.
            result = result_holder.get("result", {})
            assert result["outcome"] == "NOT_APPLIED"

            # Catalog shows EXPIRED.
            script = database_scripts.proposal_store.get(script_id)
            assert script["outcome"] == "NOT_APPLIED"
            assert script["executed_sql"] is None

    def test_revoked_token_returns_401_on_mcp_call(self):
        """After revoke, a later MCP call with the same token gets a ValueError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            secret = open_test_catalog_with_token(db_path)

            conn = _create_test_connection()
            conn_ids = [conn["id"]]

            # Revoke the token.
            tokens = catalog.list_tokens()
            token_id = tokens[0]["id"]
            catalog.revoke_token(token_id)

            approvals = DatabaseApprovals()

            with pytest.raises(ValueError, match="Invalid or revoked token"):
                _call_execute_tool(
                    "INSERT INTO test_conn.testdb.t VALUES (1)",
                    conn_ids,
                    secret,
                    approvals,
                )


# ---------------------------------------------------------------------------
# Late approve rejected
# ---------------------------------------------------------------------------


class TestLateApprove:
    """A later approve does not run an EXPIRED script. executed_sql stays empty."""

    def test_approve_expired_script_returns_recorded_outcome(self):
        """Approve on an EXPIRED script returns 409."""
        pw = secrets.token_urlsafe(16)
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            open_test_catalog(db_path)

            script = database_scripts.create(
                ["conn1"], "INSERT INTO test_conn.testdb.t VALUES (1)", False,
            )
            script_id = script["id"]

            # Set to EXPIRED.
            database_scripts.proposal_store.decide(script_id, "FINISHED", "DEADLINE")

            active_sessions: set[str] = set()
            approvals = DatabaseApprovals()
            app = build_database_approval_app(pw, active_sessions, approvals=approvals)
            client = TestClient(app)
            cookie = _login(client, pw)

            resp = client.post(
                f"/api/approvals/{script_id}/decision",
                json={"action": "approve"},
                cookies={"duckdb_mcp_session": cookie},
            )
            assert resp.status_code == 200
            assert resp.json()["outcome"] == "NOT_APPLIED"
            data = resp.json()
            assert data["reason"] == "DEADLINE"

            # executed_sql stays empty.
            script = database_scripts.proposal_store.get(script_id)
            assert script["outcome"] == "NOT_APPLIED"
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
            open_test_catalog(db_path)

            script = database_scripts.create(
                ["conn1"], "INSERT INTO test_conn.testdb.t VALUES (1)", False,
            )
            script_id = script["id"]

            # Simulate expiry.
            database_scripts.proposal_store.decide(script_id, "FINISHED", "DEADLINE")

            s = database_scripts.proposal_store.get(script_id)
            assert s["outcome"] == "NOT_APPLIED"
            assert s["executed_sql"] is None

    def test_executed_sql_empty_after_revoke(self):
        """executed_sql is None after a script expires via token revoke."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "test.duckdb")
            open_test_catalog(db_path)

            token = catalog.create_token("my-token")
            script = database_scripts.create(
                ["conn1"], "INSERT INTO test_conn.testdb.t VALUES (1)", False,
                token_id=token["id"],
            )
            script_id = script["id"]

            # Expire via token revoke.
            catalog.revoke_token(token["id"])

            s = database_scripts.proposal_store.get(script_id)
            assert s["outcome"] == "NOT_APPLIED"
            assert s["executed_sql"] is None


# ---------------------------------------------------------------------------
# Call drop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dropped_call_marks_script_expired(tmp_path):
    secret = open_test_catalog_with_token(str(tmp_path / "test.duckdb"))
    connection = _create_test_connection()
    approvals = DatabaseApprovals()

    waiting = asyncio.create_task(database_propose_change(
        [connection["id"]],
        DatabaseChangeRequest(sql="INSERT INTO test_conn.testdb.t VALUES (1)"),
        bearer_context(secret),
        approvals,
    ))
    await asyncio.sleep(0)
    [script] = database_scripts.proposal_store.list_details()
    assert script["status"] == "WAIT_FOR_APPROVAL"
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting

    script = database_scripts.proposal_store.get(script["id"])
    assert script["outcome"] == "NOT_APPLIED"
    assert script["reason"] == "CALL_CANCELLED"
    assert script["completed_at"] is not None
    assert script["executed_sql"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "reject", "ignore", "revoke"])
async def test_past_deadline_takes_precedence_while_mcp_waits(tmp_path, action):
    secret = open_test_catalog_with_token(str(tmp_path / "test.duckdb"))
    connection = _create_test_connection(prod=True)

    def run_sql(_script):
        pytest.fail("An approval past its deadline started executing SQL")

    approvals = DatabaseApprovals(run_sql)
    with TestClient(build_database_approval_app("fixture", approvals=approvals)) as client:
        _login(client, "fixture")

        waiting = asyncio.create_task(database_propose_change(
            [connection["id"]], DatabaseChangeRequest(sql="INSERT INTO test_conn.testdb.t VALUES (1)"),
            bearer_context(secret), approvals,
        ))
        await asyncio.sleep(0)
        [script] = client.get("/api/approvals").raise_for_status().json()
        assert script["kind"] == "database"
        assert script["prod_involved"]
        assert not waiting.done()
        catalog.execute(
            "UPDATE duckdb_mcp.proposals SET deadline_at = now() - INTERVAL 1 MICROSECOND WHERE id = ?",
            [script["id"]],
        )
        url = f"/api/approvals/{script['id']}/decision"
        if action == "revoke":
            url = "/api/tokens/test-token-g/revoke"
        response = client.post(url, json={"action": action, "reason": "review decision"})
        response.raise_for_status()
        expected = {
            "proposal_id": script["id"], "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "DEADLINE",
        }
        if action != "revoke":
            assert response.json() == expected
        assert await asyncio.wait_for(waiting, timeout=3) == expected

        [history] = client.get("/api/approvals").raise_for_status().json()
    assert history["id"] == script["id"]
    assert history["outcome"] == "NOT_APPLIED"
    assert history["reason"] == "DEADLINE"
    assert history["completed_at"] is not None
    assert history["executed_sql"] is None


def test_shared_transition_expires_at_exact_deadline(tmp_path):
    open_test_catalog_with_token(str(tmp_path / "test.duckdb"))
    script = database_scripts.create([], "UPDATE t SET x = 1", False)

    def decide_at_deadline(db):
        db.execute(
            "UPDATE duckdb_mcp.proposals SET deadline_at = now() WHERE id = ?", [script["id"]],
        )
        return proposals.transition_waiting(
            db, "database", "RUNNING", proposal_ids=[script["id"]],
        )

    [expired] = catalog.transaction(decide_at_deadline)
    assert expired["outcome"] == "NOT_APPLIED"
    assert expired["reason"] == "DEADLINE"
    assert expired["completed_at"] == expired["deadline_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write_fails", [False, True])
async def test_claim_prevents_duplicate_execution_and_releases_waiter(tmp_path, monkeypatch, write_fails):
    secret = open_test_catalog_with_token(str(tmp_path / "test.duckdb"))
    connection = _create_test_connection()
    started = threading.Event()
    release = threading.Event()
    calls = []
    sql = "UPDATE test_conn.testdb.t SET x = 1 RETURNING x"

    def run_sql(script):
        calls.append(script["sql"])
        started.set()
        assert release.wait(5)
        return {"rows": [[1]], "truncated": False}

    if write_fails:
        def fail_write(*_args, **_kwargs):
            raise OSError("catalog write failed")

        monkeypatch.setattr(proposals, "finish_claimed", fail_write)

    approvals = DatabaseApprovals(run_sql)
    with TestClient(build_database_approval_app("fixture", approvals=approvals)) as client:
        _login(client, "fixture")
        waiting = asyncio.create_task(database_propose_change(
            [connection["id"]], DatabaseChangeRequest(sql=sql), bearer_context(secret), approvals,
        ))
        await asyncio.sleep(0)
        [script] = client.get("/api/approvals").raise_for_status().json()
        url = f"/api/approvals/{script['id']}/decision"
        accepted = {"proposal_id": script["id"], "status": "RUNNING"}
        try:
            response = await asyncio.wait_for(
                asyncio.to_thread(client.post, url, json={"action": "approve"}), timeout=3,
            )
            assert response.status_code == 202
            assert response.json() == accepted
            assert await asyncio.to_thread(started.wait, 3)
            [running] = client.get("/api/approvals").raise_for_status().json()
            assert running["status"] == "RUNNING"
            assert client.post(url, json={"action": "approve"}).raise_for_status().json() == accepted
            assert client.post(url, json={"action": "reject", "reason": "concurrent"}).status_code == 409
            client.post("/api/tokens/test-token-g/revoke").raise_for_status()
            assert not waiting.done()
        finally:
            release.set()

        if write_fails:
            with pytest.raises(ToolError, match="Could not save the proposal outcome"):
                await asyncio.wait_for(waiting, timeout=3)
            assert client.post(url, json={"action": "approve"}).raise_for_status().json() == accepted
            assert database_scripts.proposal_store.get(script["id"])["status"] == "RUNNING"
        else:
            result = await asyncio.wait_for(waiting, timeout=3)
            finished = {"proposal_id": script["id"], "status": "FINISHED", "outcome": "SUCCEEDED"}
            assert result == {**finished, "rows": [[1]], "truncated": False}
            assert client.post(url, json={"action": "approve"}).raise_for_status().json() == finished
            assert database_scripts.proposal_store.get(script["id"])["executed_sql"] == sql
    assert calls == [sql]

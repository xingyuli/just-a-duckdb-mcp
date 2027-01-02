"""Exercise an added connection package through the app's registration."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from fastapi.testclient import TestClient
from mcp.server.mcpserver import Context
from pydantic import BaseModel

from duckdb_mcp import app, catalog
from duckdb_mcp.api import create_api_router
from duckdb_mcp.catalog import module_rows, proposals
from duckdb_mcp.connections import ConnectionModule, DraftOperation
from duckdb_mcp.tools import require_token
from test_mcp_list_connections import _mcp_session, _rpc


class FixtureConnection(BaseModel):
    connection_type: Literal["fixture"]
    name: str


def _register_fixture(deadline_changed):
    connection_type = "fixture"
    pending = {}

    def ensure_tables(db):
        db.execute("CREATE TABLE IF NOT EXISTS duckdb_mcp.fixture_settings (id TEXT PRIMARY KEY)")

    def recover_approvals(db):
        proposals.transition_waiting(db, connection_type, "EXPIRED", "RESTART")

    def describe_resources(db, connection):
        row = db.execute("SELECT id FROM duckdb_mcp.fixture_settings WHERE id = ?", [connection["id"]]).fetchone()
        return {"resource": row[0]} if row is not None else None

    def browser_connection(db, connection):
        return {**connection, **describe_resources(db, connection)}

    async def create_connection(body):
        def write(db):
            connection_id = "fixture-id"
            catalog.insert_connection(db, connection_id, connection_type, {
                "name": body.name, "username": "", "password_env": None, "readonly": False, "prod": False,
            })
            db.execute("INSERT INTO duckdb_mcp.fixture_settings VALUES (?)", [connection_id])
            return browser_connection(db, catalog.get_connection_by_id(connection_id, db=db))

        return catalog.transaction(write)

    async def update_connection(connection_id, body):
        def write(db):
            catalog.update_connection(db, connection_id, {"name": body.name})
            return browser_connection(db, catalog.get_connection_by_id(connection_id, db=db))

        return catalog.transaction(write)

    def delete_connection(connection_id):
        def write(db):
            db.execute("DELETE FROM duckdb_mcp.fixture_settings WHERE id = ?", [connection_id])
            return catalog.delete_connection(db, connection_id, connection_type)

        return catalog.transaction(write)

    async def test_draft(body):
        return {"ok": True, "name": body.name}

    def detail(proposal_id):
        return catalog.transaction(lambda db: proposals.get(db, proposal_id, connection_type))

    async def decide(proposal_id, action, reason):
        assert action == "reject"
        [updated] = catalog.transaction(lambda db: proposals.transition_waiting(
            db, connection_type, "REJECTED", reason, proposal_ids=[proposal_id],
        ))
        wake_waiter(proposal_id)
        return {"state": updated["state"], "reason": updated["reason"]}

    def register_tools(server):
        @server.tool(structured_output=True)
        async def fixture_propose(ctx: Context) -> dict:
            token_id = require_token(ctx)
            proposal_id = "fixture-pending"
            event = pending[proposal_id] = asyncio.Event()
            try:
                catalog.transaction(lambda db: proposals.create(db, proposal_id, connection_type, token_id, False, 900))
                deadline_changed()
                await asyncio.wait_for(event.wait(), timeout=5)
                row = catalog.transaction(lambda db: proposals.get(db, proposal_id, connection_type))
                return {"state": row["state"], "reason": row["reason"]}
            finally:
                del pending[proposal_id]

    def wake_waiter(proposal_id):
        if proposal_id in pending:
            pending[proposal_id].set()

    def wake_completed():
        for proposal_id in proposals.completed_ids(connection_type, list(pending)):
            wake_waiter(proposal_id)

    return ConnectionModule(
        connection_type=connection_type,
        ensure_tables=ensure_tables,
        recover_approvals=recover_approvals,
        create_request=FixtureConnection,
        update_request=FixtureConnection,
        create_connection=create_connection,
        update_connection=update_connection,
        delete_connection=delete_connection,
        browser_connection=browser_connection,
        summarize_approvals=lambda db, rows: [{**row, "kind": connection_type} for row in rows],
        approval_detail=detail,
        decide_approval=decide,
        describe_resources=describe_resources,
        register_tools=register_tools,
        wake_completed=wake_completed,
        wake_waiter=wake_waiter,
        test_draft=DraftOperation(FixtureConnection, test_draft),
    )


def test_third_registration_works_on_an_already_upgraded_catalog(tmp_path, monkeypatch):
    catalog_path = str(tmp_path / "catalog.duckdb")
    catalog.init(catalog_path)
    module_rows.initialize_open_catalog()
    old_token = catalog.create_token("fixture-restart")
    catalog.transaction(lambda db: proposals.create(db, "fixture-restart", "fixture", old_token["id"], False, 900))

    applications = []
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    monkeypatch.setattr("uvicorn.run", lambda application, **_: applications.append(application))
    built_in_modules = app.built_in_modules
    built_ins = built_in_modules(None)
    base_routes = create_api_router("fixture", set(), modules=built_ins).routes
    extended_routes = create_api_router("fixture", set(), modules=(*built_ins, _register_fixture(None))).routes
    assert [(route.path, route.methods) for route in extended_routes] == [
        (route.path, route.methods) for route in base_routes
    ]
    monkeypatch.setattr(app, "built_in_modules", lambda notify: (*built_in_modules(notify), _register_fixture(notify)))
    app.main(["--catalog", catalog_path, "--theme", "pebble", "--profile", "debug"])
    token = catalog.create_token("fixture-live")

    with TestClient(applications[0], base_url="http://127.0.0.1:8000") as web:
        web.post("/api/login", json={"password": "fixture"}).raise_for_status()
        old = web.get("/api/approvals/fixture-restart").raise_for_status().json()
        assert (old["state"], old["reason"]) == ("EXPIRED", "RESTART")

        payload = {"connection_type": "fixture", "name": "before"}
        assert web.post("/api/connections/test", json=payload).raise_for_status().json() == {
            "ok": True, "name": "before",
        }
        assert web.post("/api/connections/resources", json=payload).status_code == 400
        connection = web.post("/api/connections", json=payload).raise_for_status().json()
        url = f"/api/connections/{connection['id']}"
        edited = web.patch(url, json={**payload, "name": "after"}).raise_for_status().json()
        assert edited["name"] == "after"
        assert web.get("/api/connections").raise_for_status().json() == [edited]

        headers = _mcp_session(web, token["secret"])
        discovered = _rpc(web, headers, 2, "tools/call", {"name": "list_connections", "arguments": {}})
        resource = discovered["structuredContent"]["result"][0]
        assert (resource["connection_type"], resource["resource"]) == ("fixture", connection["id"])

        known_routes = {route["path"] for route in web.get("/api/routes").raise_for_status().json()}
        assert {
            "/api/connections/test", "/api/connections/resources", "/api/approvals/{proposal_id}/decision",
        } <= known_routes
        assert known_routes.isdisjoint({
            "/api/scripts", "/api/connections/nacos/test", "/api/connections/nacos/namespaces",
            "/api/approvals/nacos/{proposal_id}", "/api/approvals/fixture/{proposal_id}",
        })
        assert web.get("/api/scripts").status_code == 404
        assert web.get("/api/approvals/nacos/fixture-restart").status_code == 404
        catalog.transaction(lambda db: proposals.create(db, "fixture-decision", "fixture", token["id"], False, 900))
        decision = web.post("/api/approvals/fixture-decision/decision", json={"action": "reject", "reason": "test"})
        assert decision.raise_for_status().json() == {"state": "REJECTED", "reason": "test"}
        assert web.get("/api/approvals/fixture-decision").raise_for_status().json()["state"] == "REJECTED"

        with ThreadPoolExecutor(max_workers=1) as calls:
            waiting = calls.submit(_rpc, web, headers, 3, "tools/call", {"name": "fixture_propose", "arguments": {}})
            for _ in range(100):
                rows = web.get("/api/approvals").raise_for_status().json()
                if any(row["kind"] == "fixture" and row["state"] == "WAIT_FOR_APPROVAL" for row in rows):
                    break
                time.sleep(0.01)
            else:
                raise AssertionError("The registered module's waiting proposal is missing from Approvals")

            web.post(f"/api/tokens/{token['id']}/revoke").raise_for_status()
            assert waiting.result(timeout=2)["structuredContent"] == {"state": "EXPIRED", "reason": "TOKEN_REVOKED"}

        web.delete(url).raise_for_status()
        assert web.get("/api/connections").raise_for_status().json() == []

"""Nacos proposals through the mounted MCP transport and signed-in queue."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from duckdb_mcp import app, catalog
from duckdb_mcp.catalog import nacos_proposals
from duckdb_mcp.connections.nacos import review
from test_mcp_list_connections import _mcp_session, _rpc
from test_nacos_connections import (
    _CONTENT, _DIGEST, _ENDPOINT, _PASSWORD, _RECORD_ID, _SETTINGS, _TARGET, _UPSTREAM_TOKEN,
    console,
)

_REPLACEMENT = "timeout_seconds: 30\r\nmessage: café  \r\n# proposed\t \n"
_QUEUE = "/api/approvals"


@pytest.fixture
def service(tmp_path, monkeypatch, console):
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    application = []
    monkeypatch.setattr("uvicorn.run", lambda instance, **_: application.append(instance))
    app.main([
        "--catalog", str(tmp_path / "catalog.duckdb"), "--theme", "pebble", "--profile", "debug",
    ])
    token = catalog.create_token("nacos-review")
    connection = catalog.save_nacos_connection(
        "nacos_main", **_SETTINGS, readonly=False, prod=True, namespaces={"public": "Public"},
    )
    with TestClient(application[0], base_url="http://127.0.0.1:8000") as web:
        assert web.get(_QUEUE).status_code == 401
        assert web.get(f"{_QUEUE}/nacos/anything").status_code == 401
        for action in ("reject", "ignore"):
            assert web.post(f"{_QUEUE}/nacos/anything/{action}").status_code == 401
        web.post("/api/login", json={"password": "fixture"}).raise_for_status()
        yield web, _mcp_session(web, token["secret"]), connection, token


def _read(web, headers, connection_id):
    return _rpc(web, headers, 2, "tools/call", {
        "name": "nacos_read_config",
        "arguments": {"connection_id": connection_id, "request": _TARGET},
    })["structuredContent"]


def _parameters(connection_id, request):
    return {
        "name": "nacos_propose_config_change",
        "arguments": {"connection_id": connection_id, "request": request},
    }


def _propose(web, headers, connection_id, request):
    return _rpc(web, headers, 3, "tools/call", _parameters(connection_id, request))


@contextmanager
def _pending(web, headers, connection, *, replacement=_REPLACEMENT, raw_response=False):
    baseline = _read(web, headers, connection["id"])["baseline"]
    request = {"baseline": baseline, "content": replacement}
    with ThreadPoolExecutor(max_workers=1) as pool:
        if raw_response:
            future = pool.submit(web.post, "/mcp", headers=headers, json={
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": _parameters(connection["id"], request),
            })
        else:
            future = pool.submit(_propose, web, headers, connection["id"], request)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                proposals = [
                    row for row in web.get(_QUEUE).raise_for_status().json()
                    if row["kind"] == "nacos" and row["state"] == "WAIT_FOR_APPROVAL"
                ]
                if proposals:
                    proposal = proposals[0]
                    assert not future.done()
                    yield proposal, future
                    return
                if future.done():
                    pytest.fail(f"Proposal returned before review: {future.result()}")
                time.sleep(0.01)
            pytest.fail("Timed out waiting for a pending proposal")
        finally:
            for row in nacos_proposals.list_all():
                if row["state"] == "WAIT_FOR_APPROVAL":
                    web.post(f"{_QUEUE}/nacos/{row['id']}/reject")


@pytest.mark.parametrize("action", ["reject", "ignore"])
def test_review_decline_and_keep_only_metadata(service, console, caplog, action):
    caplog.set_level("INFO")
    web, headers, connection, token = service
    mysql = catalog.create_connection("mysql_live", "db.example.test", 3306, "SQL_PASSWORD", ["orders"])
    script = catalog.create_script([mysql["id"]], "UPDATE mysql_live.orders.items SET enabled = true", False)
    replacement = _CONTENT.rstrip("\r\n") + "\t "
    with _pending(web, headers, connection, replacement=replacement) as (proposal, waiting):
        url = f"{_QUEUE}/nacos/{proposal['id']}"
        rows = web.get(_QUEUE).raise_for_status().json()
        assert rows[0] == proposal
        assert rows[1]["id"] == script["id"]
        assert rows[1]["connection_names"] == ["mysql_live"]
        assert rows[1]["kind"] == "database"
        assert web.get("/api/scripts").raise_for_status().json()[0]["id"] == script["id"]
        assert {
            k: proposal[k] for k in (
                "connection_id", "connection_name", "namespace_id", "namespace_name", "group",
                "data_id", "token_id", "prod_involved",
            )
        } == {
            **_TARGET, "connection_id": connection["id"], "connection_name": "nacos_main",
            "namespace_name": "Public", "token_id": token["id"], "prod_involved": True,
        }
        detail = web.get(url).raise_for_status()
        assert detail.headers["cache-control"] == "no-store"
        assert detail.json() == {
            **{key: value for key, value in proposal.items() if key != "kind"},
            "diff": [
                "@@ -1,2 +1,2 @@\n", " timeout_seconds: 30\r\n",
                "-message: café  \r\n", "+message: café  \t ",
            ],
        }
        assert all("diff" not in row for row in rows)
        outcome = web.post(f"{url}/{action}").raise_for_status().json()
        assert outcome == {
            "proposal_id": proposal["id"], "state": {"reject": "REJECTED", "ignore": "IGNORED"}[action],
        }
        assert waiting.result(timeout=5)["structuredContent"] == outcome
        assert web.post(f"{url}/ignore").status_code == 409
        completed = web.get(url).raise_for_status().json()
        assert completed["completed_at"] >= completed["created_at"]
        assert completed["state"] == outcome["state"]
        assert completed["token_id"] == token["id"]
        assert "diff" not in completed
        assert console.calls.count("/console/v3/console/cs/config") == 2

    durable = str(nacos_proposals.list_all())
    for private in ("message: café", _UPSTREAM_TOKEN, _PASSWORD, _DIGEST, _RECORD_ID):
        assert private not in durable
        assert private not in caplog.text
    assert _ENDPOINT not in durable


def test_schema_stale_baselines_and_readonly(service, console, caplog):
    caplog.set_level("INFO")
    web, headers, connection, _ = service
    connection_id = connection["id"]
    tools = _rpc(web, headers, 19, "tools/list", {})["tools"]
    tool = next(tool for tool in tools if tool["name"] == "nacos_propose_config_change")
    assert set(tool["inputSchema"]["required"]) == {"connection_id", "request"}
    payload = tool["inputSchema"]["$defs"]["NacosChangeRequest"]
    assert set(payload["required"]) == {"baseline", "content"}
    assert "nacos_read_config" in payload["properties"]["baseline"]["description"]
    assert "complete replacement" in payload["properties"]["content"]["description"]
    assert "wait for human review" in tool["description"]
    baseline = _read(web, headers, connection_id)["baseline"]
    request = {"baseline": baseline, "content": _REPLACEMENT}
    stale = {"state": "STALE", "reason": "BASELINE_MISMATCH"}

    before = len(console.calls)
    for target, payload in (
        (connection_id, {"content": _REPLACEMENT}),
        (connection_id, {**request, "baseline": "not-a-baseline"}),
        ("other-connection", request),
    ):
        assert _propose(web, headers, target, payload)["structuredContent"] == stale
    malformed = _propose(web, headers, connection_id, {**request, "content": [_REPLACEMENT]})
    assert malformed["isError"]
    assert "# proposed" not in str(malformed)
    assert baseline not in caplog.text
    assert "# proposed" not in caplog.text
    assert len(console.calls) == before

    for data in (
        {"id": "replacement", "content": _CONTENT, "md5": _DIGEST},
        {"id": _RECORD_ID, "content": "other", "md5": "0123456789abcdef" * 2},
    ):
        console.config_error = httpx.Response(200, json={
            "code": 0, "data": {
                **data, "namespaceId": "public", "groupName": "DEFAULT_GROUP", "dataId": "application.yaml",
            },
        })
        assert _propose(web, headers, connection_id, request)["structuredContent"] == stale

    console.config_error = httpx.Response(200, json={"code": 0, "data": None})
    assert _propose(web, headers, connection_id, request)["structuredContent"] == {
        "state": "STALE", "reason": "CONFIG_MISSING",
    }
    console.config_error = httpx.Response(502, text=_CONTENT)
    assert _propose(web, headers, connection_id, request)["structuredContent"] == {
        "state": "FAILED", "reason": "READ_FAILED",
    }
    url = f"/api/connections/{connection_id}"
    web.patch(url, json={"connection_type": "nacos", "readonly": True}).raise_for_status()
    assert _propose(web, headers, connection_id, request)["structuredContent"] == {
        "state": "FAILED", "reason": "READ_ONLY",
    }
    assert web.get(_QUEUE).raise_for_status().json() == []
    assert "message: café" not in caplog.text


@pytest.mark.parametrize("edit", ["readonly", "namespace", "endpoint"])
def test_target_invalidation_wakes_the_call(service, edit):
    web, headers, connection, _ = service
    change = {
        "readonly": {"readonly": True},
        "namespace": {"namespace_ids": []},
        "endpoint": {"endpoint": "https://repointed.example.test", "namespace_ids": []},
    }[edit]
    with _pending(web, headers, connection) as (proposal, waiting):
        web.patch(f"/api/connections/{connection['id']}", json={
            "connection_type": "nacos", **change,
        }).raise_for_status()
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == {"proposal_id": proposal["id"], "state": "FAILED", "reason": "TARGET_CHANGED"}
        assert "diff" not in web.get(f"{_QUEUE}/nacos/{proposal['id']}").raise_for_status().json()


@pytest.mark.parametrize("change", ["endpoint", "selection", "token"])
def test_submission_rechecks_the_binding_after_the_upstream_read(service, console, change):
    web, headers, connection, token = service
    baseline = _read(web, headers, connection["id"])["baseline"]

    def edit_during_read():
        if change == "token":
            catalog.revoke_token(token["id"])
            return
        settings = {**_SETTINGS}
        if change == "endpoint":
            settings["endpoint"] = "https://repointed.example.test"
        catalog.save_nacos_connection(
            connection["name"], **settings, readonly=False, prod=True,
            namespaces={"public": "Public"} if change == "endpoint" else {},
            previous=connection,
        )

    console.before_config = edit_during_read
    result = _propose(web, headers, connection["id"], {
        "baseline": baseline, "content": _REPLACEMENT,
    })["structuredContent"]
    assert result == (
        {"state": "EXPIRED", "reason": "TOKEN_REVOKED"} if change == "token"
        else {"state": "STALE", "reason": "BASELINE_MISMATCH"}
    )
    assert web.get(_QUEUE).raise_for_status().json() == []


def test_one_of_two_concurrent_decisions_wins(service):
    web, headers, connection, _ = service
    with _pending(web, headers, connection) as (proposal, waiting):
        url = f"{_QUEUE}/nacos/{proposal['id']}"
        with ThreadPoolExecutor(max_workers=2) as pool:
            reject = pool.submit(web.post, f"{url}/reject")
            ignore = pool.submit(web.post, f"{url}/ignore")
            responses = sorted([reject.result(timeout=5), ignore.result(timeout=5)], key=lambda r: r.status_code)
        assert [response.status_code for response in responses] == [200, 409]
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == responses[0].json()
        detail = web.get(url).raise_for_status().json()
        assert detail["state"] == result["state"]
        assert "diff" not in detail


def test_label_updates_keep_the_review_and_revocation_expires_it(service, console):
    web, headers, connection, token = service
    with _pending(web, headers, connection) as (proposal, waiting):
        console.namespaces["public"] = "Public renamed"
        web.patch(f"/api/connections/{connection['id']}", json={
            "connection_type": "nacos", "name": "renamed", "namespace_ids": ["public"],
        }).raise_for_status()
        detail_url = f"{_QUEUE}/nacos/{proposal['id']}"
        detail = web.get(detail_url).raise_for_status().json()
        assert detail["state"] == "WAIT_FOR_APPROVAL"
        assert detail["connection_name"] == "nacos_main"
        assert detail["namespace_name"] == "Public"
        assert "diff" in detail
        renamed = web.patch(f"/api/tokens/{token['id']}", json={"name": "renamed-token"}).raise_for_status().json()
        web.post(f"/api/tokens/{renamed['id']}/revoke").raise_for_status()
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == {"proposal_id": proposal["id"], "state": "EXPIRED", "reason": "TOKEN_REVOKED"}
        completed = web.get(detail_url).raise_for_status().json()
        assert completed["token_id"] == renamed["id"]
        assert "diff" not in completed


def test_review_deadline(service, monkeypatch):
    web, headers, connection, _ = service
    monkeypatch.setattr(review, "WAIT_SECONDS", 0.5)
    with _pending(web, headers, connection) as (proposal, waiting):
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == {"proposal_id": proposal["id"], "state": "EXPIRED", "reason": "DEADLINE"}
        assert "diff" not in web.get(f"{_QUEUE}/nacos/{proposal['id']}").raise_for_status().json()


def test_mcp_cancellation_expires_review(service):
    web, headers, connection, _ = service
    with _pending(web, headers, connection, raw_response=True) as (proposal, waiting):
        web.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 3},
        }).raise_for_status()
        response = waiting.result(timeout=5).raise_for_status()
        frame = next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
        assert "cancelled" in json.loads(frame)["error"]["message"].lower()
        detail = web.get(f"{_QUEUE}/nacos/{proposal['id']}").raise_for_status().json()
        assert detail["state"] == "EXPIRED"
        assert detail["reason"] == "CALL_CANCELLED"
        assert "diff" not in detail


def test_restart_expires_leftover_review(service, tmp_path):
    web, _, connection, token = service
    assert nacos_proposals.open_review(
        "leftover", connection_id=connection["id"], endpoint_revision=connection["endpoint_revision"],
        namespace_id="public", selection_id=connection["allowed_namespaces"][0]["selection_id"],
        group="DEFAULT_GROUP", data_id="application.yaml", token_id=token["id"], wait_seconds=900,
    ) is None
    catalog.init(str(tmp_path / "catalog.duckdb"))
    nacos_proposals.initialize()
    detail = web.get(f"{_QUEUE}/nacos/leftover").raise_for_status().json()
    assert detail["state"] == "EXPIRED"
    assert detail["reason"] == "RESTART"
    assert detail["completed_at"] is not None
    assert "diff" not in detail

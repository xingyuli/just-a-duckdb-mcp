"""Nacos proposals through the mounted MCP transport and signed-in queue."""

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from duckdb_mcp import app, catalog
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.catalog import proposals as shared_proposals
from duckdb_mcp.connections.database import scripts as database_scripts
from duckdb_mcp.connections.nacos import proposals as nacos_proposals
from duckdb_mcp.connections.nacos import review, settings
from test_mcp_list_connections import _mcp_session, _rpc
from test_nacos_connections import (
    _CONSOLE_TARGET, _CONTENT, _DIGEST, _ENDPOINT, _METADATA, _PASSWORD, _RECORD_ID, _SETTINGS,
    _TARGET, _UPSTREAM_TOKEN,
    console,
)
from mcp_test_support import create_database_connection, nacos_review_baseline, save_nacos_connection

_REPLACEMENT = "timeout_seconds: 30\r\nmessage: café  \r\n# proposed\t \n"
_QUEUE = "/api/approvals"


@pytest.fixture
def service(tmp_path, monkeypatch, console):
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    monkeypatch.delenv("NACOS_PUBLISH_DEPLOYMENTS", raising=False)
    catalog_path = str(tmp_path / "catalog.duckdb")
    application = []
    monkeypatch.setattr("uvicorn.run", lambda instance, **_: application.append(instance))
    app.main([
        "--catalog", catalog_path, "--theme", "pebble", "--profile", "debug",
    ])
    connection = save_nacos_connection(
        "nacos_main", **_SETTINGS, readonly=False, prod=True, namespaces={"public": "Public"},
    )
    token = catalog.create_token("nacos-review")
    with TestClient(application[0], base_url="http://127.0.0.1:8000") as web:
        assert web.get(_QUEUE).status_code == 401
        assert web.get(f"{_QUEUE}/anything").status_code == 401
        for action in ("approve", "reject", "ignore"):
            assert web.post(f"{_QUEUE}/anything/decision", json={"action": action}).status_code == 401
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


def _durable_nacos_rows():
    return (
        catalog.execute("SELECT * FROM duckdb_mcp.proposals WHERE connection_type = 'nacos'").fetchall(),
        catalog.execute("SELECT * FROM duckdb_mcp.nacos_proposal_targets").fetchall(),
    )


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
                    if row["kind"] == "nacos" and row["status"] == "WAIT_FOR_APPROVAL"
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
            for row in web.get(_QUEUE).raise_for_status().json():
                if row["kind"] == "nacos" and row["status"] == "WAIT_FOR_APPROVAL":
                    web.post(f"{_QUEUE}/{row['id']}/decision", json={"action": "reject"})


@pytest.mark.parametrize("action", ["reject", "ignore"])
def test_review_decline_and_keep_only_metadata(service, console, caplog, action):
    caplog.set_level("INFO")
    web, headers, connection, token = service
    mysql = create_database_connection(
        "mysql_live", "db.example.test", 3306, "SQL_PASSWORD", ["orders"], default_schema="orders"
    )
    script = database_scripts.create([mysql["id"]], "UPDATE mysql_live.orders.items SET enabled = true", False)
    replacement = _CONTENT.rstrip("\r\n") + "\t "
    with _pending(web, headers, connection, replacement=replacement) as (proposal, waiting):
        url = f"{_QUEUE}/{proposal['id']}"
        rows = web.get(_QUEUE).raise_for_status().json()
        assert rows[0] == proposal
        assert rows[1]["id"] == script["id"]
        assert rows[1]["connection_names"] == ["mysql_live"]
        assert rows[1]["kind"] == "database"
        database_detail = web.get(f"{_QUEUE}/{script['id']}").raise_for_status().json()
        assert database_detail["kind"] == "database"
        assert database_detail["available_actions"] == ["approve", "reject"]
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
            **proposal,
            "available_actions": ["approve", "reject", "ignore"],
            "publish_available": True,
            "diff": [
                "@@ -1,2 +1,2 @@\n", " timeout_seconds: 30\r\n",
                "-message: café  \r\n", "+message: café  \t ",
            ],
        }
        assert all("diff" not in row for row in rows)
        outcome = web.post(f"{url}/decision", json={"action": action}).raise_for_status().json()
        assert outcome == {
            "proposal_id": proposal["id"], "status": "FINISHED", "outcome": "NOT_APPLIED",
            "reason": {"reject": "REJECTED", "ignore": "IGNORED"}[action],
        }
        assert waiting.result(timeout=5)["structuredContent"] == outcome
        assert web.post(f"{url}/decision", json={"action": "ignore"}).status_code == 409
        completed = web.get(url).raise_for_status().json()
        assert completed["completed_at"] >= completed["created_at"]
        assert completed["outcome"] == outcome["outcome"]
        assert completed["token_id"] == token["id"]
        assert "diff" not in completed
        assert console.config_reads == 2

    durable = str(_durable_nacos_rows())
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
    assert "wait for the recorded approval and publish outcome" in tool["description"]
    baseline = _read(web, headers, connection_id)["baseline"]
    request = {"baseline": baseline, "content": _REPLACEMENT}
    stale = {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "BASELINE_MISMATCH"}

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
        "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "CONFIG_MISSING",
    }
    console.config_error = httpx.Response(502, text=_CONTENT)
    assert _propose(web, headers, connection_id, request)["structuredContent"] == {
        "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "READ_FAILED",
    }
    url = f"/api/connections/{connection_id}"
    web.patch(url, json={"connection_type": "nacos", "readonly": True}).raise_for_status()
    assert _propose(web, headers, connection_id, request)["structuredContent"] == {
        "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "READ_ONLY",
    }
    assert web.get(_QUEUE).raise_for_status().json() == []
    assert "message: café" not in caplog.text


@pytest.mark.parametrize("change", [{"readonly": True}, {"namespace_ids": []}, {
    "endpoint": "https://repointed.example.test", "namespace_ids": [],
}, None], ids=["readonly", "namespace", "endpoint", "delete"])
def test_target_invalidation_wakes_the_call(service, change):
    web, headers, connection, _ = service
    with _pending(web, headers, connection) as (proposal, waiting):
        url = f"/api/connections/{connection['id']}"
        if change is None:
            assert web.delete(url).status_code == 204
        else:
            web.patch(url, json={"connection_type": "nacos", **change}).raise_for_status()
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == {"proposal_id": proposal["id"], "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "TARGET_CHANGED"}
        assert "diff" not in web.get(f"{_QUEUE}/{proposal['id']}").raise_for_status().json()


@pytest.mark.parametrize(("change", "outcome", "reason"), [
    ("revoke", "NOT_APPLIED", "TOKEN_REVOKED"),
    ("edit", "NOT_APPLIED", "TARGET_CHANGED"),
    ("delete", "NOT_APPLIED", "TARGET_CHANGED"),
])
def test_direct_catalog_invalidation_releases_the_review(service, console, monkeypatch, change, outcome, reason):
    web, headers, connection, token = service
    registries = []
    open_review = review.NacosApprovals.open

    def capture_registry(self, *args, **kwargs):
        registries.append(self)
        return open_review(self, *args, **kwargs)

    monkeypatch.setattr(review.NacosApprovals, "open", capture_registry)
    with _pending(web, headers, connection, raw_response=True) as (proposal, waiting):
        proposal_id = proposal["id"]
        registry, = registries
        assert proposal_id in registry._pending
        url = f"{_QUEUE}/{proposal_id}"
        assert web.get(url).raise_for_status().json()["diff"]

        if change == "revoke":
            assert catalog.revoke_token(token["id"])["revoked_at"] is not None
        elif change == "edit":
            save_nacos_connection(
                connection["name"], **_SETTINGS, readonly=True, prod=True,
                namespaces={"public": "Public"}, previous=connection,
            )
        else:
            assert settings.connection_store.delete(connection["id"])

        try:
            response = waiting.result(timeout=3).raise_for_status()
        finally:
            if not waiting.done():
                web.post("/mcp", headers=headers, json={
                    "jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 3},
                }).raise_for_status()
        frame = next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
        assert json.loads(frame)["result"]["structuredContent"] == {
            "proposal_id": proposal_id, "status": "FINISHED", "outcome": outcome, "reason": reason,
        }
        assert proposal_id not in registry._pending
        assert "diff" not in web.get(url).raise_for_status().json()
    assert console.publishes == []


def test_rolled_back_catalog_invalidation_keeps_the_review(service, console):
    web, headers, connection, _ = service
    store = settings.connection_store

    def fail_after_invalidation(db, connection_id, fields, previous):
        invalidated = store.write_settings(db, connection_id, fields, previous)
        assert invalidated[0]["outcome"] == "NOT_APPLIED"
        raise RuntimeError("settings write rolled back")

    failing_store = replace(store, write_settings=fail_after_invalidation)
    with _pending(web, headers, connection) as (proposal, waiting):
        url = f"{_QUEUE}/{proposal['id']}"
        fields = {
            **_SETTINGS, "name": connection["name"], "readonly": True, "prod": True,
            "namespaces": {"public": "Public"},
        }
        with pytest.raises(RuntimeError, match="settings write rolled back"):
            failing_store.update(connection["id"], fields, expected=connection)
        assert store.get(connection["id"]) == connection
        detail = web.get(url).raise_for_status().json()
        assert detail["status"] == "WAIT_FOR_APPROVAL"
        assert detail["diff"]
        assert not waiting.done()

        result = web.post(f"{url}/decision", json={"action": "reject"}).raise_for_status().json()
        assert result == {"proposal_id": proposal["id"], "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "REJECTED"}
        assert waiting.result(timeout=3)["structuredContent"] == result
    assert console.publishes == []


@pytest.mark.parametrize("change", ["endpoint", "selection", "token"])
def test_submission_rechecks_the_binding_after_the_upstream_read(service, console, change):
    web, headers, connection, token = service
    baseline = _read(web, headers, connection["id"])["baseline"]

    def edit_during_read():
        if change == "token":
            catalog.revoke_token(token["id"])
            return
        endpoint_settings = {**_SETTINGS}
        if change == "endpoint":
            endpoint_settings["endpoint"] = "https://repointed.example.test"
        save_nacos_connection(
            connection["name"], **endpoint_settings, readonly=False, prod=True,
            namespaces={"public": "Public"} if change == "endpoint" else {},
            previous=connection,
        )

    console.before_config = edit_during_read
    result = _propose(web, headers, connection["id"], {
        "baseline": baseline, "content": _REPLACEMENT,
    })["structuredContent"]
    assert result == (
        {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "TOKEN_REVOKED"} if change == "token"
        else {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "BASELINE_MISMATCH"}
    )
    assert web.get(_QUEUE).raise_for_status().json() == []


def test_one_of_two_concurrent_decisions_wins(service):
    web, headers, connection, _ = service
    with _pending(web, headers, connection) as (proposal, waiting):
        url = f"{_QUEUE}/{proposal['id']}"
        with ThreadPoolExecutor(max_workers=2) as pool:
            reject = pool.submit(web.post, f"{url}/decision", json={"action": "reject"})
            ignore = pool.submit(web.post, f"{url}/decision", json={"action": "ignore"})
            responses = sorted([reject.result(timeout=5), ignore.result(timeout=5)], key=lambda r: r.status_code)
        assert [response.status_code for response in responses] == [200, 409]
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == responses[0].json()
        detail = web.get(url).raise_for_status().json()
        assert detail["outcome"] == result["outcome"]
        assert "diff" not in detail


def test_label_updates_keep_the_review_and_revocation_expires_it(service, console):
    web, headers, connection, token = service
    with _pending(web, headers, connection) as (proposal, waiting):
        console.namespaces["public"] = "Public renamed"
        web.patch(f"/api/connections/{connection['id']}", json={
            "connection_type": "nacos", "name": "renamed", "namespace_ids": ["public"],
        }).raise_for_status()
        detail_url = f"{_QUEUE}/{proposal['id']}"
        detail = web.get(detail_url).raise_for_status().json()
        assert detail["status"] == "WAIT_FOR_APPROVAL"
        assert detail["connection_name"] == "nacos_main"
        assert detail["namespace_name"] == "Public"
        assert "diff" in detail
        renamed = web.patch(f"/api/tokens/{token['id']}", json={"name": "renamed-token"}).raise_for_status().json()
        web.post(f"/api/tokens/{renamed['id']}/revoke").raise_for_status()
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == {"proposal_id": proposal["id"], "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "TOKEN_REVOKED"}
        completed = web.get(detail_url).raise_for_status().json()
        assert completed["token_id"] == renamed["id"]
        assert "diff" not in completed


@pytest.mark.parametrize("action", ["delete", "revoke"])
def test_passed_deadline_takes_precedence_over_target_deletion_and_revocation(service, console, action):
    web, headers, connection, token = service
    with _pending(web, headers, connection) as (proposal, waiting):
        catalog.execute("UPDATE duckdb_mcp.proposals SET deadline_at = now() WHERE id = ?", [proposal["id"]])
        if action == "delete":
            assert web.delete(f"/api/connections/{connection['id']}").status_code == 204
        else:
            web.post(f"/api/tokens/{token['id']}/revoke").raise_for_status()
        result = {"proposal_id": proposal["id"], "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "DEADLINE"}
        assert waiting.result(timeout=5)["structuredContent"] == result
        url = f"{_QUEUE}/{proposal['id']}"
        assert web.post(f"{url}/decision", json={"action": "approve"}).raise_for_status().json() == result
        completed = web.get(url).raise_for_status().json()
        assert completed["completed_at"] is not None
        assert "diff" not in completed
    assert console.config_reads == 2
    assert console.publishes == []


def test_nacos_submission_wakes_idle_deadline_worker(service, monkeypatch):
    web, headers, connection, _ = service
    monkeypatch.setattr(review, "WAIT_SECONDS", 0.5)
    with _pending(web, headers, connection) as (proposal, waiting):
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == {"proposal_id": proposal["id"], "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "DEADLINE"}
        assert "diff" not in web.get(f"{_QUEUE}/{proposal['id']}").raise_for_status().json()


def test_shared_worker_expires_database_and_nacos_at_their_stored_deadlines(service, console, monkeypatch):
    web, headers, connection, _ = service
    mysql = create_database_connection(
        "mysql_live", "db.example.test", 3306, "SQL_PASSWORD", ["orders"], default_schema="orders"
    )
    monkeypatch.setattr(database_scripts, "WAIT_SECONDS", 0.5)
    open_review = nacos_proposals.open_review

    def open_with_shorter_deadline(proposal_id, target, *, token_id, wait_seconds):
        return open_review(proposal_id, target, token_id=token_id, wait_seconds=1)

    monkeypatch.setattr(nacos_proposals, "open_review", open_with_shorter_deadline)
    with _pending(web, headers, connection) as (proposal, waiting):
        result = _rpc(web, headers, 4, "tools/call", {
            "name": "database_propose_change",
            "arguments": {
                "connection_ids": [mysql["id"]],
                "request": {"sql": "UPDATE mysql_live.orders.items SET enabled = true"},
            },
        })
        database_result = result["structuredContent"]
        assert database_result == {
            "proposal_id": database_result["proposal_id"], "status": "FINISHED",
            "outcome": "NOT_APPLIED", "reason": "DEADLINE",
        }
        result = waiting.result(timeout=5)["structuredContent"]
        assert result == {"proposal_id": proposal["id"], "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "DEADLINE"}

    completed = web.get(_QUEUE).raise_for_status().json()
    assert {row["kind"] for row in completed} == {"database", "nacos"}
    for row in completed:
        assert (row["outcome"], row["reason"]) == ("NOT_APPLIED", "DEADLINE")
        assert row["completed_at"] >= row["deadline_at"]
    detail = web.get(f"{_QUEUE}/{proposal['id']}").raise_for_status().json()
    assert "diff" not in detail
    assert console.publishes == []


def test_mcp_cancellation_expires_review(service):
    web, headers, connection, _ = service
    with _pending(web, headers, connection, raw_response=True) as (proposal, waiting):
        web.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 3},
        }).raise_for_status()
        response = waiting.result(timeout=5).raise_for_status()
        frame = next(line[6:] for line in response.text.splitlines() if line.startswith("data: "))
        assert "cancelled" in json.loads(frame)["error"]["message"].lower()
        detail = web.get(f"{_QUEUE}/{proposal['id']}").raise_for_status().json()
        assert detail["outcome"] == "NOT_APPLIED"
        assert detail["reason"] == "CALL_CANCELLED"
        assert "diff" not in detail


def test_restart_expires_leftover_review(service, tmp_path):
    web, _, connection, token = service
    assert nacos_proposals.open_review(
        "leftover", nacos_review_baseline(connection), token_id=token["id"], wait_seconds=900,
    ) is None
    catalog.init(str(tmp_path / "catalog.duckdb"))
    module_rows.initialize_open_catalog()
    detail = web.get(f"{_QUEUE}/leftover").raise_for_status().json()
    assert detail["outcome"] == "NOT_APPLIED"
    assert detail["reason"] == "RESTART"
    assert detail["completed_at"] is not None
    assert "diff" not in detail


def _assert_publish_decision(web, url, waiting, expected, *, will_run=True):
    decision = web.post(f"{url}/decision", json={"action": "approve"})
    if will_run:
        assert decision.status_code == 202
        assert decision.json() == {"proposal_id": expected["proposal_id"], "status": "RUNNING"}
    else:
        assert decision.status_code == 200
        assert decision.json() == expected
    assert waiting.result(timeout=5)["structuredContent"] == expected
    assert web.post(f"{url}/decision", json={"action": "approve"}).raise_for_status().json() == expected
    completed = web.get(url).raise_for_status().json()
    assert completed["completed_at"] is not None
    assert completed["outcome"] == expected["outcome"]
    assert "diff" not in completed
    assert "publish_available" not in completed
    assert completed["reason"] == expected.get("reason")


@pytest.mark.parametrize("failure", ["no-legacy-route", "generic-410", "unsupported-storage", "anonymous-read"])
def test_unverified_console_cannot_open_a_review_but_preserves_reads(service, console, failure):
    web, headers, connection, _ = service
    if failure == "no-legacy-route":
        console.legacy_state = httpx.Response(404)
    elif failure == "generic-410":
        console.legacy_state = httpx.Response(410, json={"code": 40000, "message": "Deprecated."})
    elif failure == "unsupported-storage":
        console.state["datasource_platform"] = "postgresql"
    else:
        console.anonymous_status = 200
    read = _read(web, headers, connection["id"])
    assert read["content"] == _CONTENT
    result = _propose(web, headers, connection["id"], {
        "baseline": read["baseline"], "content": _REPLACEMENT,
    })["structuredContent"]
    assert result["outcome"] == "NOT_APPLIED"
    assert result["reason"] == "PUBLISH_UNAVAILABLE"
    assert result["message"]
    assert web.get(_QUEUE).raise_for_status().json() == []
    assert console.publishes == []


@pytest.mark.parametrize(("change", "outcome", "reason"), [
    ("record-replaced", "NOT_APPLIED", "BASELINE_MISMATCH"),
    ("digest-changed", "NOT_APPLIED", "BASELINE_MISMATCH"),
    ("missing", "NOT_APPLIED", "CONFIG_MISSING"),
    ("proxy-not-found", "NOT_APPLIED", "READ_FAILED"),
    ("invalid-metadata", "NOT_APPLIED", "READ_FAILED"),
    ("wrong-target", "NOT_APPLIED", "READ_FAILED"),
    ("encrypted", "NOT_APPLIED", "PUBLISH_UNAVAILABLE"),
    ("legacy-config-type", "NOT_APPLIED", "PUBLISH_UNAVAILABLE"),
    ("unverified-storage", "NOT_APPLIED", "PUBLISH_UNAVAILABLE"),
    ("unverified-version", "NOT_APPLIED", "PUBLISH_UNAVAILABLE"),
    ("auth-disabled", "NOT_APPLIED", "PUBLISH_UNAVAILABLE"),
    ("console-changed", "NOT_APPLIED", "PUBLISH_UNAVAILABLE"),
])
def test_final_read_or_deployment_failure_sends_no_mutation(service, console, change, outcome, reason):
    web, headers, connection, _ = service
    state_mismatches = {
        "unverified-storage": {"datasource_platform": "postgresql"},
        "unverified-version": {"version": "3.0.4"},
        "auth-disabled": {"auth_enabled": "false"},
    }
    with _pending(web, headers, connection) as (proposal, waiting):
        reads_before_approval = console.config_reads
        if change == "missing":
            console.config_error = httpx.Response(200, json={"code": 0, "data": None})
        elif change == "proxy-not-found":
            console.config_error = httpx.Response(404, text="proxy could not route the request")
        elif change == "console-changed":
            console.legacy_state = httpx.Response(404)
        elif change in state_mismatches:
            console.state.update(state_mismatches[change])
        else:
            console.config.update({
                "record-replaced": {"id": "different-record"},
                "digest-changed": {"md5": "0123456789abcdef" * 2},
                "invalid-metadata": {"configTags": ["unknown", "format"]},
                "wrong-target": {"dataId": "different.yaml"},
                "encrypted": {"encryptedDataKey": "key"},
                "legacy-config-type": {"type": None},
            }[change])
        _assert_publish_decision(web, f"{_QUEUE}/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "status": "FINISHED", "outcome": outcome, "reason": reason,
        })
    assert console.publishes == []
    expected_reads = 0 if change in state_mismatches or change == "console-changed" else 1
    assert console.config_reads - reads_before_approval == expected_reads


@pytest.mark.parametrize("race", [None, "recreate", "same-digest-replacement"])
def test_publish_confirmation_and_stock_races(service, console, caplog, race):
    caplog.set_level("INFO")
    web, headers, connection, _ = service
    console.race = race
    with _pending(web, headers, connection) as (proposal, waiting):
        url = f"{_QUEUE}/{proposal['id']}"
        assert web.get(url).raise_for_status().json()["publish_available"] is True
        console.namespaces["public"] = "Refreshed label"
        web.patch(f"/api/connections/{connection['id']}", json={
            "connection_type": "nacos", "name": "renamed", "namespace_ids": ["public"],
        }).raise_for_status()
        _assert_publish_decision(web, url, waiting, {"proposal_id": proposal["id"], "status": "FINISHED", "outcome": "SUCCEEDED"})

    assert console.publishes == [{**_CONSOLE_TARGET, **_METADATA, "content": _REPLACEMENT}]
    assert console.config_reads == 3
    if race is not None:
        assert console.config["id"] == race
        assert console.config["content"] == _REPLACEMENT
    for private in ("message: café", "# proposed", _UPSTREAM_TOKEN, _PASSWORD, _DIGEST, _RECORD_ID):
        assert private not in str(_durable_nacos_rows())
        assert private not in caplog.text


@pytest.mark.parametrize(("response", "outcome", "reason"), [
    (httpx.Response(500, json={"code": 20005}), "NOT_APPLIED", "BASELINE_MISMATCH"),
    (httpx.Response(403), "NOT_APPLIED", "PUBLISH_REJECTED"),
    (httpx.Response(400, json={"code": 10000}), "NOT_APPLIED", "PUBLISH_REJECTED"),
    (httpx.Response(400, json={"code": 20002}), "NOT_APPLIED", "PUBLISH_REJECTED"),
    (httpx.Response(502, text="upstream error"), "UNKNOWN", "PUBLISH_UNCONFIRMED"),
    (httpx.Response(200, json={"code": 0, "data": 1}), "UNKNOWN", "PUBLISH_UNCONFIRMED"),
    (httpx.Response(307, headers={"Location": "/console/v3/console/cs/config"}), "UNKNOWN", "PUBLISH_UNCONFIRMED"),
])
def test_publish_result_is_persisted_after_one_attempt(service, console, response, outcome, reason):
    web, headers, connection, _ = service
    console.publish_result = response
    with _pending(web, headers, connection) as (proposal, waiting):
        _assert_publish_decision(web, f"{_QUEUE}/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "status": "FINISHED", "outcome": outcome, "reason": reason,
        })
    assert console.publishes == [{**_CONSOLE_TARGET, **_METADATA, "content": _REPLACEMENT}]


@pytest.mark.parametrize("error_type", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout])
def test_publish_failure_before_send_is_persisted(service, console, monkeypatch, error_type):
    web, headers, connection, _ = service
    handle_request = httpx.MockTransport.handle_async_request
    attempts = 0

    async def fail_before_send(transport, request):
        nonlocal attempts
        if request.method == "POST" and str(request.url) == f"{_ENDPOINT}/v3/console/cs/config":
            attempts += 1
            raise error_type("Publish could not be sent")
        return await handle_request(transport, request)

    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", fail_before_send)
    with _pending(web, headers, connection) as (proposal, waiting):
        _assert_publish_decision(web, f"{_QUEUE}/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "PUBLISH_NOT_SENT",
        })

    assert attempts == 1
    assert console.publishes == []
    assert _read(web, headers, connection["id"])["content"] == _CONTENT


def test_lost_publish_response_leaves_committed_write_unknown(service, console):
    web, headers, connection, _ = service
    console.race = "same-digest-replacement"
    console.publish_result = httpx.ReadError("Publish response lost after the write")
    with _pending(web, headers, connection) as (proposal, waiting):
        _assert_publish_decision(web, f"{_QUEUE}/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "status": "FINISHED", "outcome": "UNKNOWN", "reason": "PUBLISH_UNCONFIRMED",
        })

    assert console.publishes == [{**_CONSOLE_TARGET, **_METADATA, "content": _REPLACEMENT}]
    assert _read(web, headers, connection["id"])["content"] == _REPLACEMENT


@pytest.mark.parametrize("disconnect", [False, True])
def test_claim_survives_an_inflight_target_edit_and_mcp_disconnect(service, console, monkeypatch, disconnect):
    web, headers, connection, _ = service
    if not disconnect:
        monkeypatch.setattr(review, "WAIT_SECONDS", 0.5)
    with _pending(web, headers, connection, raw_response=disconnect) as (proposal, waiting):
        console.resume_read = threading.Event()
        url = f"{_QUEUE}/{proposal['id']}"
        with ThreadPoolExecutor(max_workers=1) as executor:
            approving = executor.submit(web.post, f"{url}/decision", json={"action": "approve"})
            try:
                assert console.read_started.wait(5)
                assert web.post(f"{url}/decision", json={"action": "approve"}).raise_for_status().json() == {
                    "proposal_id": proposal["id"], "status": "RUNNING",
                }
                assert web.post(f"{url}/decision", json={"action": "reject"}).status_code == 409
                detail = web.get(url).raise_for_status().json()
                assert detail["status"] == "RUNNING"
                assert "diff" not in detail
                # This must succeed while the final HTTP read is in progress.
                web.patch(f"/api/connections/{connection['id']}", json={
                    "connection_type": "nacos", "endpoint": "https://changed.example.test", "namespace_ids": [],
                }).raise_for_status()
                if disconnect:
                    web.post("/mcp", headers=headers, json={
                        "jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 3},
                    }).raise_for_status()
                    cancelled = waiting.result(timeout=5).raise_for_status()
                    assert "cancelled" in cancelled.text.lower()
                else:
                    time.sleep(0.6)
                    assert not waiting.done()
            finally:
                console.resume_read.set()

            result = {"proposal_id": proposal["id"], "status": "FINISHED", "outcome": "SUCCEEDED"}
            accepted = approving.result(timeout=5)
            assert accepted.status_code == 202
            assert accepted.json() == {"proposal_id": proposal["id"], "status": "RUNNING"}
            if not disconnect:
                assert waiting.result(timeout=5)["structuredContent"] == result
            deadline = time.monotonic() + 5
            while web.get(url).raise_for_status().json()["status"] == "RUNNING":
                assert time.monotonic() < deadline
                time.sleep(0.01)
            assert web.get(url).raise_for_status().json()["outcome"] == "SUCCEEDED"
    assert console.publishes == [{**_CONSOLE_TARGET, **_METADATA, "content": _REPLACEMENT}]


@pytest.mark.parametrize(("change", "outcome", "reason"), [
    ("deadline", "NOT_APPLIED", "DEADLINE"),
    ("token", "NOT_APPLIED", "TOKEN_REVOKED"),
    ("endpoint", "NOT_APPLIED", "TARGET_CHANGED"),
    ("namespace", "NOT_APPLIED", "TARGET_CHANGED"),
    ("credentials", "NOT_APPLIED", "TARGET_CHANGED"),
    ("readonly", "NOT_APPLIED", "TARGET_CHANGED"),
])
def test_approval_claim_rechecks_bindings_under_the_catalog_lock(service, console, change, outcome, reason):
    web, headers, connection, token = service
    with _pending(web, headers, connection) as (proposal, waiting):
        calls_before_approval = list(console.calls)
        if change == "credentials":
            save_nacos_connection(
                connection["name"], **{**_SETTINGS, "password_env": "OTHER_PASSWORD"},
                readonly=False, prod=True, namespaces={"public": "Public"}, previous=connection,
            )
        else:
            # Bypass the eager catalog invalidation paths so the claim has to
            # decide whether the durable waiting proposal is still eligible.
            sql, key = {
                "deadline": ("UPDATE duckdb_mcp.proposals SET deadline_at = now() WHERE id = ?", proposal["id"]),
                "token": ("UPDATE duckdb_mcp.tokens SET revoked_at = now() WHERE id = ?", token["id"]),
                "endpoint": ("UPDATE duckdb_mcp.nacos_connections SET endpoint = 'https://different.test' WHERE connection_id = ?", connection["id"]),
                "namespace": ("DELETE FROM duckdb_mcp.nacos_namespace_selections WHERE connection_id = ?", connection["id"]),
                "readonly": ("UPDATE duckdb_mcp.connections SET readonly = true WHERE id = ?", connection["id"]),
            }[change]
            catalog.execute(sql, [key])

        _assert_publish_decision(web, f"{_QUEUE}/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "status": "FINISHED", "outcome": outcome, "reason": reason,
        }, will_run=False)
    assert console.calls == calls_before_approval


def test_restart_records_unresolved_claim_as_unknown(service, console, tmp_path):
    web, _, connection, token = service
    baseline = nacos_review_baseline(connection)
    assert nacos_proposals.open_review(
        "unresolved", baseline, token_id=token["id"], wait_seconds=900,
    ) is None
    proposal, credentials = nacos_proposals.claim("unresolved", baseline)
    assert proposal["status"] == "RUNNING"
    assert credentials is not None
    catalog.init(str(tmp_path / "catalog.duckdb"))
    module_rows.initialize_open_catalog()
    url = f"{_QUEUE}/unresolved"
    assert web.post(f"{url}/decision", json={"action": "approve"}).raise_for_status().json() == {
        "proposal_id": "unresolved", "status": "FINISHED", "outcome": "UNKNOWN", "reason": "RESTART",
    }
    detail = web.get(url).raise_for_status().json()
    assert detail["completed_at"] is not None
    assert "diff" not in detail
    assert console.calls == []


def test_transient_outcome_write_failure_retries_only_the_catalog(service, console, monkeypatch):
    web, headers, connection, _ = service
    finish_claimed = shared_proposals.finish_claimed
    writes = 0

    def fail_first_write(*args, **kwargs):
        nonlocal writes
        writes += 1
        completed = finish_claimed(*args, **kwargs)
        if writes == 1:
            raise RuntimeError("catalog write failed")
        return completed

    with _pending(web, headers, connection) as (proposal, waiting):
        monkeypatch.setattr(shared_proposals, "finish_claimed", fail_first_write)
        _assert_publish_decision(web, f"{_QUEUE}/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "status": "FINISHED", "outcome": "SUCCEEDED",
        })

    assert writes == 2
    assert console.publishes == [{**_CONSOLE_TARGET, **_METADATA, "content": _REPLACEMENT}]


def test_persistent_outcome_write_failure_reports_error_and_preserves_claim(service, console, monkeypatch):
    web, headers, connection, _ = service
    writes = 0

    def fail_write(*_args, **_kwargs):
        nonlocal writes
        writes += 1
        raise RuntimeError("catalog write failed")

    with _pending(web, headers, connection) as (proposal, waiting):
        url = f"{_QUEUE}/{proposal['id']}"
        with monkeypatch.context() as failure:
            failure.setattr(shared_proposals, "finish_claimed", fail_write)
            response = web.post(f"{url}/decision", json={"action": "approve"})
            assert response.status_code == 202
            assert response.json() == {"proposal_id": proposal["id"], "status": "RUNNING"}
            message = "Could not save the proposal outcome."
            result = waiting.result(timeout=5)
            assert result["isError"] is True
            assert message in result["content"][0]["text"]
            assert web.post(f"{url}/decision", json={"action": "approve"}).raise_for_status().json() == {
                "proposal_id": proposal["id"], "status": "RUNNING",
            }
        detail = web.get(url).raise_for_status().json()
        assert detail["status"] == "RUNNING"
        assert detail["completed_at"] is None
        assert "diff" not in detail

    assert writes == 2
    module_rows.initialize_open_catalog()
    assert web.post(f"{url}/decision", json={"action": "approve"}).raise_for_status().json() == {
        "proposal_id": proposal["id"], "status": "FINISHED", "outcome": "UNKNOWN", "reason": "RESTART",
    }
    assert console.publishes == [{**_CONSOLE_TARGET, **_METADATA, "content": _REPLACEMENT}]

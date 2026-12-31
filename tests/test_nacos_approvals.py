"""Nacos proposals through the mounted MCP transport and signed-in queue."""

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from duckdb_mcp import app, catalog
from duckdb_mcp.catalog import nacos_proposals
from duckdb_mcp.connections.nacos import client as nacos_client, review
from duckdb_mcp.connections.nacos.settings import VERIFIED_PUBLISH_PROFILE
from test_mcp_list_connections import _mcp_session, _rpc
from test_nacos_connections import (
    _CONTENT, _DIGEST, _ENDPOINT, _PASSWORD, _RECORD_ID, _SETTINGS, _TARGET, _UPSTREAM_TOKEN,
    console,
)

_REPLACEMENT = "timeout_seconds: 30\r\nmessage: café  \r\n# proposed\t \n"
_QUEUE = "/api/approvals"
_ADMIN_ENDPOINT = "https://admin.example.test/nacos"
_ADMIN_TARGET = {"namespaceId": "public", "groupName": "DEFAULT_GROUP", "dataId": "application.yaml"}
_DEPLOYMENT = {"profile": VERIFIED_PUBLISH_PROFILE, "console_endpoint": _ENDPOINT, "admin_endpoint": _ADMIN_ENDPOINT}
_METADATA = {"type": "yaml", "appName": "fixture", "desc": "current description", "configTags": "one,two"}


class AdminFixture:
    def __init__(self):
        self.calls = []
        self.publishes = []
        self.state = {
            "version": "3.0.3", "startup_mode": "standalone", "datasource_platform": "",
            "auth_enabled": "true", "auth_system_type": "nacos",
        }
        self.config = {
            **_ADMIN_TARGET, **_METADATA, "content": _CONTENT, "id": _RECORD_ID, "md5": _DIGEST,
        }
        self.read_error = None
        self.publish_result = httpx.Response(200, json={"code": 0, "data": True})
        self.read_started = threading.Event()
        self.resume_read = None
        self.race = None

    async def respond(self, request):
        assert str(request.url).startswith(_ADMIN_ENDPOINT + "/")
        path = request.url.path.removeprefix("/nacos")
        self.calls.append((request.method, path))
        if path == "/v3/auth/user/login":
            assert request.method == "POST"
            assert parse_qs(request.content.decode()) == {"username": ["reader"], "password": [_PASSWORD]}
            return httpx.Response(200, json={"accessToken": _UPSTREAM_TOKEN})

        assert request.headers["Authorization"] == f"Bearer {_UPSTREAM_TOKEN}"
        assert "accessToken" not in request.url.params
        if path == "/v3/admin/core/state":
            assert request.method == "GET"
            return httpx.Response(200, json={"code": 0, "data": self.state})
        assert path == "/v3/admin/cs/config"

        if request.method == "GET":
            assert dict(request.url.params) == _ADMIN_TARGET
            self.read_started.set()
            if self.resume_read is not None:
                assert await asyncio.to_thread(self.resume_read.wait, 5)
            if self.read_error is not None:
                return self.read_error
            return httpx.Response(200, json={"code": 0, "data": self.config})

        assert request.method == "POST"
        assert request.headers["casMd5"] == _DIGEST
        form = {key: values[0] for key, values in parse_qs(request.content.decode(), keep_blank_values=True).items()}
        self.publishes.append(form)
        if self.race in ("recreate", "same-digest-replacement"):
            # The stock transport accepts both cases after the final read.
            self.config.update(id=self.race, content=form["content"])
        if isinstance(self.publish_result, Exception):
            raise self.publish_result
        return self.publish_result


@pytest.fixture
def admin(monkeypatch, console):
    admin = AdminFixture()

    async def respond(request):
        if request.url.host == "admin.example.test":
            return await admin.respond(request)
        return console.respond(request)

    monkeypatch.setattr(nacos_client.httpx, "AsyncClient", partial(
        httpx.AsyncClient, transport=httpx.MockTransport(respond),
    ))
    return admin


@pytest.fixture
def service(tmp_path, monkeypatch, console, request):
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    monkeypatch.delenv("NACOS_PUBLISH_DEPLOYMENTS", raising=False)
    catalog_path = str(tmp_path / "catalog.duckdb")
    catalog.init(catalog_path)
    catalog.ensure_connections_table()
    connection = catalog.save_nacos_connection(
        "nacos_main", **_SETTINGS, readonly=False, prod=True, namespaces={"public": "Public"},
    )
    deployment = getattr(request, "param", None)
    if deployment is not None:
        monkeypatch.setenv("NACOS_PUBLISH_DEPLOYMENTS", json.dumps({connection["id"]: deployment}))

    application = []
    monkeypatch.setattr("uvicorn.run", lambda instance, **_: application.append(instance))
    app.main([
        "--catalog", catalog_path, "--theme", "pebble", "--profile", "debug",
    ])
    token = catalog.create_token("nacos-review")
    with TestClient(application[0], base_url="http://127.0.0.1:8000") as web:
        assert web.get(_QUEUE).status_code == 401
        assert web.get(f"{_QUEUE}/nacos/anything").status_code == 401
        for action in ("approve", "reject", "ignore"):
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
    mysql = catalog.create_connection(
        "mysql_live", "db.example.test", 3306, "SQL_PASSWORD", ["orders"], default_schema="orders"
    )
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
            "publish_available": False,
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


def _assert_publish_decision(web, url, waiting, expected):
    decision = web.post(f"{url}/approve").raise_for_status().json()
    assert decision == expected
    assert waiting.result(timeout=5)["structuredContent"] == expected
    assert web.post(f"{url}/approve").raise_for_status().json() == expected
    completed = web.get(url).raise_for_status().json()
    assert completed["completed_at"] is not None
    assert completed["state"] == expected["state"]
    assert "diff" not in completed
    assert "publish_available" not in completed
    assert completed["reason"] == expected.get("reason")


@pytest.mark.parametrize("service", [
    None,
    {**_DEPLOYMENT, "profile": "unverified-build"},
    {**_DEPLOYMENT, "console_endpoint": "https://another.example.test/console"},
    {**_DEPLOYMENT, "admin_endpoint": "https://admin.example.test/unknown"},
], indirect=True)
def test_approval_without_verified_deployment_preserves_reads(service, admin):
    web, headers, connection, _ = service
    assert _read(web, headers, connection["id"])["content"] == _CONTENT
    with _pending(web, headers, connection) as (proposal, waiting):
        url = f"{_QUEUE}/nacos/{proposal['id']}"
        assert web.get(url).raise_for_status().json()["publish_available"] is False
        _assert_publish_decision(web, url, waiting, {
            "proposal_id": proposal["id"], "state": "FAILED", "reason": "PUBLISH_UNAVAILABLE",
        })
    assert admin.calls == []


@pytest.mark.parametrize("service", [_DEPLOYMENT], indirect=True)
@pytest.mark.parametrize(("change", "state", "reason"), [
    ("record-replaced", "STALE", "BASELINE_MISMATCH"),
    ("digest-changed", "STALE", "BASELINE_MISMATCH"),
    ("missing", "STALE", "CONFIG_MISSING"),
    ("proxy-not-found", "FAILED", "READ_FAILED"),
    ("invalid-metadata", "FAILED", "READ_FAILED"),
    ("wrong-target", "FAILED", "READ_FAILED"),
    ("encrypted", "FAILED", "PUBLISH_UNAVAILABLE"),
    ("legacy-config-type", "FAILED", "PUBLISH_UNAVAILABLE"),
    ("unverified-storage", "FAILED", "PUBLISH_UNAVAILABLE"),
    ("unverified-version", "FAILED", "PUBLISH_UNAVAILABLE"),
    ("auth-disabled", "FAILED", "PUBLISH_UNAVAILABLE"),
])
def test_final_read_or_deployment_failure_sends_no_mutation(service, admin, change, state, reason):
    web, headers, connection, _ = service
    state_mismatches = {
        "unverified-storage": {"datasource_platform": "mysql"},
        "unverified-version": {"version": "3.0.4"},
        "auth-disabled": {"auth_enabled": "false"},
    }
    with _pending(web, headers, connection) as (proposal, waiting):
        if change == "missing":
            admin.read_error = httpx.Response(404, json={"code": 20004, "data": None})
        elif change == "proxy-not-found":
            admin.read_error = httpx.Response(404, text="proxy could not route the request")
        elif change in state_mismatches:
            admin.state.update(state_mismatches[change])
        else:
            admin.config.update({
                "record-replaced": {"id": "different-record"},
                "digest-changed": {"md5": "0123456789abcdef" * 2},
                "invalid-metadata": {"configTags": ["unknown", "format"]},
                "wrong-target": {"dataId": "different.yaml"},
                "encrypted": {"encryptedDataKey": "key"},
                "legacy-config-type": {"type": None},
            }[change])
        _assert_publish_decision(web, f"{_QUEUE}/nacos/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "state": state, "reason": reason,
        })
    assert admin.publishes == []
    assert admin.calls.count(("GET", "/v3/admin/cs/config")) == (0 if change in state_mismatches else 1)


@pytest.mark.parametrize("service", [_DEPLOYMENT], indirect=True)
@pytest.mark.parametrize("race", [None, "recreate", "same-digest-replacement"])
def test_publish_confirmation_and_stock_races(service, admin, console, caplog, race):
    caplog.set_level("INFO")
    web, headers, connection, _ = service
    admin.race = race
    with _pending(web, headers, connection) as (proposal, waiting):
        url = f"{_QUEUE}/nacos/{proposal['id']}"
        assert web.get(url).raise_for_status().json()["publish_available"] is True
        console.namespaces["public"] = "Refreshed label"
        web.patch(f"/api/connections/{connection['id']}", json={
            "connection_type": "nacos", "name": "renamed", "namespace_ids": ["public"],
        }).raise_for_status()
        _assert_publish_decision(web, url, waiting, {"proposal_id": proposal["id"], "state": "PUBLISHED"})

    assert admin.publishes == [{**_ADMIN_TARGET, **_METADATA, "content": _REPLACEMENT}]
    assert admin.calls.count(("GET", "/v3/admin/cs/config")) == 1
    if race is not None:
        assert admin.config["id"] == race
        assert admin.config["content"] == _REPLACEMENT
    for private in ("message: café", "# proposed", _UPSTREAM_TOKEN, _PASSWORD, _DIGEST, _RECORD_ID):
        assert private not in str(nacos_proposals.list_all())
        assert private not in caplog.text


@pytest.mark.parametrize("service", [_DEPLOYMENT], indirect=True)
@pytest.mark.parametrize(("response", "state", "reason"), [
    (httpx.Response(500, json={"code": 20005}), "STALE", "BASELINE_MISMATCH"),
    (httpx.Response(403), "FAILED", "PUBLISH_REJECTED"),
    (httpx.Response(400, json={"code": 10000}), "FAILED", "PUBLISH_REJECTED"),
    (httpx.Response(400, json={"code": 20002}), "FAILED", "PUBLISH_REJECTED"),
    (httpx.ReadError("reply lost"), "OUTCOME_UNKNOWN", "PUBLISH_UNCONFIRMED"),
    (httpx.Response(502, text="upstream error"), "OUTCOME_UNKNOWN", "PUBLISH_UNCONFIRMED"),
    (httpx.Response(200, json={"code": 0, "data": 1}), "OUTCOME_UNKNOWN", "PUBLISH_UNCONFIRMED"),
    (httpx.Response(307, headers={"Location": "/nacos/v3/admin/cs/config"}), "OUTCOME_UNKNOWN", "PUBLISH_UNCONFIRMED"),
])
def test_publish_result_is_persisted_after_one_attempt(service, admin, response, state, reason):
    web, headers, connection, _ = service
    admin.publish_result = response
    with _pending(web, headers, connection) as (proposal, waiting):
        _assert_publish_decision(web, f"{_QUEUE}/nacos/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "state": state, "reason": reason,
        })
    assert admin.publishes == [{**_ADMIN_TARGET, **_METADATA, "content": _REPLACEMENT}]


@pytest.mark.parametrize("service", [_DEPLOYMENT], indirect=True)
@pytest.mark.parametrize("disconnect", [False, True])
def test_claim_survives_an_inflight_target_edit_and_mcp_disconnect(service, admin, monkeypatch, disconnect):
    web, headers, connection, _ = service
    if not disconnect:
        monkeypatch.setattr(review, "WAIT_SECONDS", 0.5)
    admin.resume_read = threading.Event()
    with _pending(web, headers, connection, raw_response=disconnect) as (proposal, waiting):
        url = f"{_QUEUE}/nacos/{proposal['id']}"
        with ThreadPoolExecutor(max_workers=1) as executor:
            approving = executor.submit(web.post, f"{url}/approve")
            try:
                assert admin.read_started.wait(5)
                assert web.post(f"{url}/approve").raise_for_status().json() == {
                    "proposal_id": proposal["id"], "state": "PUBLISHING",
                }
                assert web.post(f"{url}/reject").status_code == 409
                detail = web.get(url).raise_for_status().json()
                assert detail["state"] == "PUBLISHING"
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
                admin.resume_read.set()

            result = {"proposal_id": proposal["id"], "state": "PUBLISHED"}
            assert approving.result(timeout=5).raise_for_status().json() == result
            if not disconnect:
                assert waiting.result(timeout=5)["structuredContent"] == result
            assert web.get(url).raise_for_status().json()["state"] == "PUBLISHED"
    assert admin.publishes == [{**_ADMIN_TARGET, **_METADATA, "content": _REPLACEMENT}]


@pytest.mark.parametrize("service", [_DEPLOYMENT], indirect=True)
@pytest.mark.parametrize(("change", "state", "reason"), [
    ("deadline", "EXPIRED", "DEADLINE"),
    ("token", "EXPIRED", "TOKEN_REVOKED"),
    ("endpoint", "FAILED", "TARGET_CHANGED"),
    ("namespace", "FAILED", "TARGET_CHANGED"),
    ("credentials", "FAILED", "TARGET_CHANGED"),
    ("readonly", "FAILED", "TARGET_CHANGED"),
])
def test_approval_claim_rechecks_bindings_under_the_catalog_lock(service, admin, change, state, reason):
    web, headers, connection, token = service
    with _pending(web, headers, connection) as (proposal, waiting):
        if change == "credentials":
            catalog.save_nacos_connection(
                connection["name"], **{**_SETTINGS, "password_env": "OTHER_PASSWORD"},
                readonly=False, prod=True, namespaces={"public": "Public"}, previous=connection,
            )
        else:
            # Bypass the eager catalog invalidation paths so the claim has to
            # decide whether the durable waiting proposal is still eligible.
            sql, key = {
                "deadline": ("UPDATE duckdb_mcp.nacos_proposals SET deadline_at = now() WHERE id = ?", proposal["id"]),
                "token": ("UPDATE duckdb_mcp.tokens SET revoked_at = now() WHERE id = ?", token["id"]),
                "endpoint": ("UPDATE duckdb_mcp.connections SET endpoint = 'https://different.test' WHERE id = ?", connection["id"]),
                "namespace": ("DELETE FROM duckdb_mcp.nacos_namespace_selections WHERE connection_id = ?", connection["id"]),
                "readonly": ("UPDATE duckdb_mcp.connections SET readonly = true WHERE id = ?", connection["id"]),
            }[change]
            catalog.execute(sql, [key])

        _assert_publish_decision(web, f"{_QUEUE}/nacos/{proposal['id']}", waiting, {
            "proposal_id": proposal["id"], "state": state, "reason": reason,
        })
    assert admin.calls == []


@pytest.mark.parametrize("service", [_DEPLOYMENT], indirect=True)
def test_restart_records_unresolved_claim_as_unknown(service, admin, tmp_path):
    web, _, connection, token = service
    selection_id = connection["allowed_namespaces"][0]["selection_id"]
    assert nacos_proposals.open_review(
        "unresolved", connection_id=connection["id"], endpoint_revision=connection["endpoint_revision"],
        namespace_id="public", selection_id=selection_id, group="DEFAULT_GROUP", data_id="application.yaml",
        token_id=token["id"], wait_seconds=900,
    ) is None
    proposal, credentials = nacos_proposals.claim(
        "unresolved", endpoint=connection["endpoint"], endpoint_revision=connection["endpoint_revision"],
        selection_id=selection_id, publish_available=True,
    )
    assert proposal["state"] == "PUBLISHING"
    assert credentials is not None
    catalog.init(str(tmp_path / "catalog.duckdb"))
    nacos_proposals.initialize()
    url = f"{_QUEUE}/nacos/unresolved"
    assert web.post(f"{url}/approve").raise_for_status().json() == {
        "proposal_id": "unresolved", "state": "OUTCOME_UNKNOWN", "reason": "RESTART",
    }
    detail = web.get(url).raise_for_status().json()
    assert detail["completed_at"] is not None
    assert "diff" not in detail
    assert admin.calls == []

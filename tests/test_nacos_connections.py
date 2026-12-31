"""Exercise the browser and MCP adapters against Nacos v3 Console response shapes."""

import asyncio
import json
import threading
from functools import partial
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from duckdb_mcp import catalog, app
from duckdb_mcp.catalog import module_rows
from duckdb_mcp.connections.nacos import client as nacos_client
from duckdb_mcp.connections.nacos import mcp_tools as nacos_tools
from duckdb_mcp.connections.nacos import settings as nacos_settings
from duckdb_mcp.connections.nacos.baseline import Baseline, BaselineCodec
from test_mcp_list_connections import _mcp_session, _rpc

_ENDPOINT = "https://nacos.example.test/console"
_DEV_ID = "7b35acf5-e316-4ab3-83ca-93fd0d0d033d"
_CONTENT = "timeout_seconds: 30\r\nmessage: café  \r\n"
_DIGEST = "098f6bcd4621d373cade4e832627b4f6"
_RECORD_ID = "873472517803610112"
_PASSWORD = "fixture-password&1"
_UPSTREAM_TOKEN = "fixture-upstream-token"
_SETTINGS = {
    "endpoint": _ENDPOINT,
    "username": "reader",
    "password_env": "FIXTURE_NACOS_PASSWORD",
}
_TARGET = {
    "namespace_id": "public",
    "group": "DEFAULT_GROUP",
    "data_id": "application.yaml",
}
_CONSOLE_TARGET = {"namespaceId": "public", "groupName": "DEFAULT_GROUP", "dataId": "application.yaml"}
_METADATA = {"type": "yaml", "appName": "fixture", "desc": "current description", "configTags": "one,two"}


class ConsoleFixture:
    def __init__(self):
        self.namespaces = {"public": "Public", _DEV_ID: "Development", "other": "Other"}
        self.before_config = lambda: None
        self.login_error = None
        self.config_error = None
        self.calls = []
        self.state = {
            "version": "3.0.3", "startup_mode": "standalone", "datasource_platform": "mysql",
            "auth_enabled": "true", "auth_system_type": "nacos",
        }
        self.legacy_state = httpx.Response(410, json={"status": 410, "message": json.dumps({
            "code": 40000, "message": "Use GET /v3/console/server/state instead.", "data": None,
        })})
        self.anonymous_status = 403
        self.config = {
            **_CONSOLE_TARGET, **_METADATA, "content": _CONTENT, "id": _RECORD_ID, "md5": _DIGEST,
        }
        self.config_reads = 0
        self.publishes = []
        self.publish_result = httpx.Response(200, json={"code": 0, "data": True})
        self.read_started = threading.Event()
        self.resume_read = None
        self.race = None

    async def respond(self, request: httpx.Request):
        self.calls.append(request.url.path)
        assert str(request.url).startswith(_ENDPOINT + "/")
        assert "accessToken" not in request.url.params
        route = request.url.path.removeprefix("/console")
        if route == "/v3/auth/user/login":
            assert request.method == "POST"
            assert parse_qs(request.content.decode()) == {
                "username": ["reader"], "password": [_PASSWORD],
            }
            if self.login_error is not None:
                return self.login_error
            return httpx.Response(200, json={
                "accessToken": _UPSTREAM_TOKEN, "tokenTtl": 18000, "globalAdmin": False,
            })

        if route == "/v3/console/cs/config" and "accessToken" not in request.headers:
            assert request.method == "GET"
            assert "Authorization" not in request.headers and "Cookie" not in request.headers
            return httpx.Response(self.anonymous_status)
        assert request.headers["accessToken"] == _UPSTREAM_TOKEN
        if route == "/v3/console/server/state":
            assert request.method == "GET"
            return httpx.Response(200, json=self.state)
        if route == "/v1/console/server/state":
            assert request.method == "GET"
            return self.legacy_state
        if request.method == "POST":
            assert route == "/v3/console/cs/config"
            assert request.headers["casMd5"] == _DIGEST
            form = {key: values[0] for key, values in parse_qs(request.content.decode(), keep_blank_values=True).items()}
            self.publishes.append(form)
            if self.race in ("recreate", "same-digest-replacement"):
                self.config.update(id=self.race, content=form["content"])
            if isinstance(self.publish_result, Exception):
                raise self.publish_result
            return self.publish_result

        assert request.method == "GET"
        if route == "/v3/console/core/namespace/list":
            data = [
                {"namespace": namespace_id, "namespaceShowName": name, "quota": 200,
                 "configCount": 1, "type": 0 if namespace_id == "public" else 2}
                for namespace_id, name in self.namespaces.items()
            ]
        else:
            assert route == "/v3/console/cs/config"
            assert dict(request.url.params) == _CONSOLE_TARGET
            self.config_reads += 1
            self.before_config()
            if self.resume_read is not None:
                self.read_started.set()
                assert await asyncio.to_thread(self.resume_read.wait, 5)
            if self.config_error is not None:
                return self.config_error
            data = self.config
        return httpx.Response(200, json={"code": 0, "message": "success", "data": data})


@pytest.fixture
def console(monkeypatch):
    console = ConsoleFixture()
    monkeypatch.setenv(_SETTINGS["password_env"], _PASSWORD)
    monkeypatch.setattr(
        nacos_client.httpx, "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(console.respond)),
    )
    return console


def test_nacos_connection_settings_and_exact_read(tmp_path, monkeypatch, console, caplog):
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    caplog.set_level("INFO", logger="httpx")
    baselines = BaselineCodec()
    monkeypatch.setattr(app, "BaselineCodec", lambda: baselines)

    def verify(application, **_):
        token = catalog.create_token("nacos-test")
        mysql = catalog.create_connection(
            "mysql_connection", "mysql.example.test", 3306, "DB_PASSWORD",
            ["analytics"], username="mysql-reader", default_schema="analytics",
        )
        namespaces_url = "/api/connections/nacos/namespaces"
        test_url = "/api/connections/nacos/test"
        with TestClient(application, base_url="http://127.0.0.1:8000") as web:
            assert web.post(namespaces_url, json=_SETTINGS).status_code == 401
            assert web.post(test_url, json=_SETTINGS).status_code == 401
            web.post("/api/login", json={"password": "fixture"}).raise_for_status()
            assert web.post(test_url, json=_SETTINGS).raise_for_status().json() == {
                "ok": True, "publish_available": True, "message": "Nacos account verified. Merged mode confirmed.",
            }
            legacy_state = console.legacy_state
            console.legacy_state = httpx.Response(404)
            unverified = web.post(test_url, json=_SETTINGS).raise_for_status().json()
            assert unverified["ok"] and not unverified["publish_available"]
            assert "Could not confirm merged mode" in unverified["message"]
            console.legacy_state = legacy_state
            console.login_error = httpx.Response(403, text=_PASSWORD)
            failed_login = web.post(test_url, json=_SETTINGS)
            assert failed_login.status_code == 502
            assert "rejected the credentials" in failed_login.json()["detail"]
            assert _PASSWORD not in failed_login.text
            console.login_error = None
            assert len(catalog.list_connections()) == 1
            assert not console.publishes
            choices = web.post(namespaces_url, json=_SETTINGS).raise_for_status().json()
            assert choices == [
                {"namespace_id": namespace_id, "namespace_name": name}
                for namespace_id, name in console.namespaces.items()
            ]
            payload = {
                **_SETTINGS, "name": "nacos_main", "connection_type": "nacos",
                "readonly": True, "prod": True, "namespace_ids": [_DEV_ID, "public"],
            }
            unknown = web.post("/api/connections", json={**payload, "namespace_ids": ["invented"]})
            assert unknown.status_code == 400
            assert len(catalog.list_connections()) == 1
            saved = web.post("/api/connections", json=payload).raise_for_status().json()
            assert saved["allowed_namespaces"] == [choices[1], choices[0]]
            assert "endpoint_revision" not in saved
            assert _PASSWORD not in json.dumps(saved)

            headers = _mcp_session(web, token["secret"])
            discovered = _rpc(web, headers, 2, "tools/list", {})["tools"]
            schema = next(tool for tool in discovered if tool["name"] == "nacos_read_config")["inputSchema"]
            assert set(schema["required"]) == {"connection_id", "request"}
            assert schema["properties"]["connection_id"]["type"] == "string"
            request_schema = schema["$defs"]["NacosReadRequest"]
            assert set(request_schema["required"]) == {"namespace_id", "group", "data_id"}
            assert all(field["description"] for field in request_schema["properties"].values())

            result = _rpc(web, headers, 3, "tools/call", {"name": "list_connections"})
            entries = result["structuredContent"]["result"]
            listed = next(entry for entry in entries if entry["id"] == saved["id"])
            assert listed == {
                "id": saved["id"], "name": "nacos_main", "connection_type": "nacos",
                "allowed_namespaces": saved["allowed_namespaces"], "readonly": True, "prod": True,
            }

            def read(request_id, connection_id=saved["id"], request=_TARGET):
                return _rpc(web, headers, request_id, "tools/call", {
                    "name": "nacos_read_config",
                    "arguments": {"connection_id": connection_id, "request": request},
                })

            before = len(console.calls)
            assert read(4, mysql["id"])["isError"]
            assert read(5, "missing")["isError"]
            assert read(6, request={**_TARGET, "namespace_id": "other"})["isError"]
            assert read(7, request={**_TARGET, "namespace_id": ""})["isError"]
            assert len(console.calls) == before
            result = read(8)["structuredContent"]
            assert result["content"] == _CONTENT
            stored = nacos_settings.get_saved_connection(saved["id"])
            baseline = baselines.resolve(result["baseline"])
            assert baseline == Baseline(
                saved["id"], _ENDPOINT, stored["endpoint_revision"],
                stored["allowed_namespaces"][1]["selection_id"], "public", "DEFAULT_GROUP",
                "application.yaml", _RECORD_ID, _DIGEST,
            )
            assert _ENDPOINT not in json.dumps(result)

            console.namespaces["public"] = "Public renamed"
            del console.namespaces[_DEV_ID]
            choices = web.post(namespaces_url, json=_SETTINGS).raise_for_status().json()
            assert [row["namespace_id"] for row in choices] == ["public", "other"]
            refreshed = web.patch(f"/api/connections/{saved['id']}", json={
                "connection_type": "nacos", "namespace_ids": [_DEV_ID, "public"],
            }).raise_for_status().json()
            assert refreshed["allowed_namespaces"] == [
                {"namespace_id": _DEV_ID, "namespace_name": "Development"},
                {"namespace_id": "public", "namespace_name": "Public renamed"},
            ]
            assert baselines.resolve(read(9)["structuredContent"]["baseline"]) == baseline
            assert read(10, request={**_TARGET, "namespace_id": _DEV_ID})["isError"]
            assert console.calls[-1].endswith("/namespace/list")

            console.config_error = httpx.Response(200, json={
                "code": 500, "message": f"backend accidentally included {_PASSWORD}",
                "data": {"content": _CONTENT},
            })
            failure = read(11)
            assert failure["isError"]
            error = failure["content"][0]["text"]
            assert "config is unavailable" in error
            assert "timeout_seconds" not in error
            assert _PASSWORD not in error
            assert _UPSTREAM_TOKEN not in caplog.text
            assert _PASSWORD not in caplog.text
            assert "timeout_seconds" not in caplog.text

            connection_url = f"/api/connections/{saved['id']}"
            assert web.delete(connection_url).status_code == 204
            assert web.delete(connection_url).status_code == 404
            assert read(12)["isError"]
            assert [row["id"] for row in web.get("/api/connections").json()] == [mysql["id"]]
            for table, key in (
                (module_rows.MODULE_CONNECTIONS, "id"), ("duckdb_mcp.connections", "id"),
                ("duckdb_mcp.nacos_connections", "connection_id"),
                ("duckdb_mcp.nacos_namespace_selections", "connection_id"),
            ):
                assert catalog.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE {key} = ?", [saved["id"]],
                ).fetchone() == (0,)

    monkeypatch.setattr("uvicorn.run", verify)
    app.main(["--catalog", str(tmp_path / "catalog.duckdb"), "--theme", "pebble", "--profile", "debug"])


def test_startup_serves_legacy_nacos_saves_after_the_first_copy(tmp_path, monkeypatch, console):
    path = str(tmp_path / "catalog.duckdb")
    catalog.init(path)
    catalog.ensure_connections_table()
    catalog.execute(
        "INSERT INTO duckdb_mcp.connections "
        "(id, name, connection_type, endpoint, endpoint_revision, username, password_env) "
        "VALUES ('before-copy', 'old_nacos', 'nacos', 'https://old.example.test', "
        "'old-revision', 'old_user', 'OLD_PASSWORD')"
    )
    module_rows.migrate_open_catalog()

    # Before this ticket, Nacos edits and creates changed only the wide row.
    catalog.execute(
        "UPDATE duckdb_mcp.connections SET name = 'nacos_live', endpoint = ?, "
        "endpoint_revision = 'live-revision', username = ?, password_env = ?, "
        "readonly = true, prod = true WHERE id = 'before-copy'",
        [_ENDPOINT, _SETTINGS["username"], _SETTINGS["password_env"]],
    )
    catalog.execute(
        "INSERT INTO duckdb_mcp.connections "
        "(id, name, connection_type, endpoint, endpoint_revision, username, password_env) "
        "VALUES ('after-copy', 'nacos_new', 'nacos', ?, 'new-revision', ?, ?)",
        [_ENDPOINT, _SETTINGS["username"], _SETTINGS["password_env"]],
    )
    catalog.execute(
        "INSERT INTO duckdb_mcp.nacos_namespace_selections VALUES "
        "('before-copy', ?, 'Development', 'dev-selection'), "
        "('before-copy', 'public', 'Public', 'public-selection'), "
        "('after-copy', 'public', 'Public', 'new-selection')",
        [_DEV_ID],
    )
    baselines = BaselineCodec()
    monkeypatch.setenv("UI_PASSWORD", "fixture")
    monkeypatch.setattr(app, "BaselineCodec", lambda: baselines)

    def verify(application, **_):
        allowed = [
            {"namespace_id": _DEV_ID, "namespace_name": "Development"},
            {"namespace_id": "public", "namespace_name": "Public"},
        ]
        saved = nacos_settings.get_saved_connection("before-copy")
        expected = {
            **_SETTINGS, "id": "before-copy", "name": "nacos_live", "connection_type": "nacos",
            "readonly": True, "prod": True,
        }
        assert {key: saved[key] for key in expected} == expected
        assert saved["endpoint_revision"] == "live-revision"
        assert saved["allowed_namespaces"] == [
            {**allowed[0], "selection_id": "dev-selection"},
            {**allowed[1], "selection_id": "public-selection"},
        ]
        assert nacos_settings.get_saved_connection("after-copy")["endpoint_revision"] == "new-revision"

        # The module binds lists and reads to its settings once the switch is recorded.
        catalog.execute(
            "UPDATE duckdb_mcp.connections SET name = 'wide_only', endpoint = 'https://old.example.test', "
            "endpoint_revision = 'old-revision', readonly = false, prod = false WHERE id = 'before-copy'"
        )
        module_rows.migrate_nacos_connections()

        token = catalog.create_token("migrated-reader")
        with TestClient(application, base_url="http://127.0.0.1:8000") as web:
            web.post("/api/login", json={"password": "fixture"}).raise_for_status()
            entries = {row["id"]: row for row in web.get("/api/connections").raise_for_status().json()}
            assert set(entries) == {"before-copy", "after-copy"}
            assert entries["before-copy"] == {
                **expected, "allowed_namespaces": allowed, "created_at": saved["created_at"].isoformat(),
            }

            headers = _mcp_session(web, token["secret"])
            result = _rpc(web, headers, 2, "tools/call", {"name": "list_connections"})
            entries = {row["id"]: row for row in result["structuredContent"]["result"]}
            assert entries["before-copy"] == {
                "id": "before-copy", "name": "nacos_live", "connection_type": "nacos",
                "readonly": True, "prod": True, "allowed_namespaces": allowed,
            }
            result = _rpc(web, headers, 3, "tools/call", {
                "name": "nacos_read_config",
                "arguments": {"connection_id": "before-copy", "request": _TARGET},
            })["structuredContent"]
            assert result["content"] == _CONTENT
            assert baselines.resolve(result["baseline"]) == Baseline(
                "before-copy", _ENDPOINT, "live-revision", "public-selection", "public",
                "DEFAULT_GROUP", "application.yaml", _RECORD_ID, _DIGEST,
            )

            edited = web.patch("/api/connections/before-copy", json={
                "connection_type": "nacos", "name": "nacos_edited",
            }).raise_for_status().json()
            assert edited["id"] == "before-copy"
            assert edited["name"] == "nacos_edited"
            assert nacos_settings.get_saved_connection("before-copy") == {**saved, "name": "nacos_edited"}

    monkeypatch.setattr("uvicorn.run", verify)
    app.main(["--catalog", path, "--theme", "pebble", "--profile", "debug"])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["labels", "deselect", "reselect", "repoint"])
async def test_in_flight_read_checks_endpoint_and_selection(tmp_path, console, change):
    catalog.init(str(tmp_path / "catalog.duckdb"))
    catalog.ensure_connections_table()
    module_rows.migrate_open_catalog()
    module_rows.migrate_nacos_connections()
    stored = nacos_settings.save_settings(
        "nacos_main", **_SETTINGS, readonly=False, prod=False, namespaces={"public": "Public"},
    )

    def edit(previous, *, endpoint=_ENDPOINT, namespaces=None):
        return nacos_settings.save_settings(
            "renamed_connection", **{**_SETTINGS, "endpoint": endpoint}, readonly=False, prod=False,
            namespaces=namespaces if namespaces is not None else {"public": "Renamed namespace"},
            previous=previous,
        )

    def edit_during_read():
        if change == "labels":
            edit(stored)
        elif change == "deselect":
            edit(stored, namespaces={})
        elif change == "reselect":
            edit(edit(stored, namespaces={}))
        else:
            edit(edit(stored, endpoint="https://another.example.test"))

    console.before_config = edit_during_read
    request = nacos_tools.NacosReadRequest(**_TARGET)
    baselines = BaselineCodec()
    if change == "labels":
        result = await nacos_tools.read_config(stored["id"], request, baselines)
        assert result["content"] == _CONTENT
        assert baselines.resolve(result["baseline"]).selection_id == stored["allowed_namespaces"][0]["selection_id"]
    else:
        with pytest.raises(nacos_client.NacosError, match="allowed selection|changed during the read"):
            await nacos_tools.read_config(stored["id"], request, baselines)


def test_baseline_is_authenticated_and_process_bound():
    fields = Baseline(
        "abc", _ENDPOINT, "endpoint-revision", "selection-id",
        "public", "DEFAULT_GROUP", "application.yaml", _RECORD_ID, _DIGEST,
    )
    baselines = BaselineCodec()
    token = baselines.issue(fields)
    assert baselines.resolve(token) == fields
    for codec, supplied in (
        (BaselineCodec(), token),
        (baselines, token[:8] + ("A" if token[8] != "A" else "B") + token[9:]),
    ):
        with pytest.raises(nacos_client.NacosError, match="Invalid Nacos baseline"):
            codec.resolve(supplied)

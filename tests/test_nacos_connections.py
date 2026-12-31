"""Exercise the browser and MCP adapters against Nacos v3 Console response shapes."""

import json
from functools import partial
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from duckdb_mcp import catalog, app
from duckdb_mcp.connections import nacos
from duckdb_mcp.connections.nacos import client as nacos_client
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


class ConsoleFixture:
    def __init__(self):
        self.namespaces = {"public": "Public", _DEV_ID: "Development", "other": "Other"}
        self.before_config = lambda: None
        self.config_error = None
        self.calls = []

    def respond(self, request: httpx.Request):
        self.calls.append(request.url.path)
        assert str(request.url).startswith(_ENDPOINT + "/")
        assert "accessToken" not in request.url.params
        route = request.url.path.removeprefix("/console")
        if route == "/v3/auth/user/login":
            assert request.method == "POST"
            assert parse_qs(request.content.decode()) == {
                "username": ["reader"], "password": [_PASSWORD],
            }
            return httpx.Response(200, json={
                "accessToken": _UPSTREAM_TOKEN, "tokenTtl": 18000, "globalAdmin": False,
            })

        assert request.method == "GET"
        assert request.headers["accessToken"] == _UPSTREAM_TOKEN
        if route == "/v3/console/core/namespace/list":
            data = [
                {"namespace": namespace_id, "namespaceShowName": name, "quota": 200,
                 "configCount": 1, "type": 0 if namespace_id == "public" else 2}
                for namespace_id, name in self.namespaces.items()
            ]
        else:
            assert route == "/v3/console/cs/config"
            assert dict(request.url.params) == {
                "namespaceId": _TARGET["namespace_id"],
                "groupName": _TARGET["group"],
                "dataId": _TARGET["data_id"],
            }
            self.before_config()
            if self.config_error is not None:
                return self.config_error
            data = {
                "content": _CONTENT, "id": _RECORD_ID, "md5": _DIGEST,
                "namespaceId": "public", "groupName": "DEFAULT_GROUP",
                "dataId": "application.yaml", "type": "yaml", "appName": "",
                "createTime": 1741681316620,
            }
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
        with TestClient(application, base_url="http://127.0.0.1:8000") as web:
            assert web.post(namespaces_url, json=_SETTINGS).status_code == 401
            web.post("/api/login", json={"password": "fixture"}).raise_for_status()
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
            stored = catalog.get_connection_by_id(saved["id"])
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

    monkeypatch.setattr("uvicorn.run", verify)
    app.main(["--catalog", str(tmp_path / "catalog.duckdb"), "--theme", "pebble", "--profile", "debug"])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["labels", "deselect", "reselect", "repoint"])
async def test_in_flight_read_checks_endpoint_and_selection(tmp_path, console, change):
    catalog.init(str(tmp_path / "catalog.duckdb"))
    catalog.ensure_connections_table()
    stored = catalog.save_nacos_connection(
        "nacos_main", **_SETTINGS, readonly=False, prod=False, namespaces={"public": "Public"},
    )

    def edit(previous, *, endpoint=_ENDPOINT, namespaces=None):
        return catalog.save_nacos_connection(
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
    request = nacos.NacosReadRequest(**_TARGET)
    baselines = BaselineCodec()
    if change == "labels":
        result = await nacos.read_config(stored["id"], request, baselines)
        assert result["content"] == _CONTENT
        assert baselines.resolve(result["baseline"]).selection_id == stored["allowed_namespaces"][0]["selection_id"]
    else:
        with pytest.raises(nacos_client.NacosError, match="allowed selection|changed during the read"):
            await nacos.read_config(stored["id"], request, baselines)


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

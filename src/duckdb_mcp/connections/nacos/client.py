"""Nacos v3 Console reads and guarded compare-and-swap publishing."""

from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from duckdb_mcp.catalog.proposals import Outcome

from .. import ConnectionOperationError

if TYPE_CHECKING:
    from .baseline import Baseline

_CONTENT_DIGEST = re.compile(r"[0-9a-fA-F]{32}")
_STATE_ROUTE = "v3/console/server/state"
_CONFIG_ROUTE = "v3/console/cs/config"
_STATE_KEYS = ("version", "startup_mode", "datasource_platform", "auth_enabled", "auth_system_type")
_CONFIG_TYPES = ("properties", "xml", "json", "text", "html", "yaml", "toml", "unset")


class NacosError(ConnectionOperationError):
    """A safe message for the browser and MCP clients."""


class ConfigMissing(NacosError):
    """Nacos confirmed that the exact config is absent."""

    def __init__(self):
        super().__init__("The Nacos config is unavailable.", 404)


class PublishUnavailable(NacosError):
    """The Console or config does not meet the requirements for publishing."""


@dataclass(frozen=True)
class ConfigRecord:
    content: str
    record_id: str
    content_digest: str
    publish_problem: str | None = None


def normalized_endpoint(endpoint: str) -> str:
    """Accept a Console origin and optional deployment path prefix."""
    endpoint = endpoint.strip()
    error = NacosError("Enter an HTTP or HTTPS Nacos Console URL without credentials, a query, or a fragment.")
    if any(character.isspace() or character in "\\?#" for character in endpoint):
        raise error
    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL:
        raise error from None
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.port is not None and not 1 <= url.port <= 65535
    ):
        raise error
    return str(url).rstrip("/")


def _json(response: httpx.Response) -> dict:
    if response.status_code in (401, 403):
        raise NacosError("Nacos rejected the credentials or denied access.", 502)
    if not response.is_success:
        raise NacosError("The Nacos Console request failed.", 502)
    body = _response_object(response)
    if body is None:
        raise NacosError("Nacos returned an invalid Console response.", 502)
    return body


def _response_object(response: httpx.Response) -> dict | None:
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _data(response: httpx.Response, error_message: str):
    body = _json(response)
    code = body.get("code")
    if type(code) is not int or code != 0 or "data" not in body:
        raise NacosError(error_message, 502)
    return body["data"]


async def _login(client: httpx.AsyncClient, username: str, password_env: str) -> str:
    password = os.environ.get(password_env)
    if not password:
        raise NacosError("The Nacos password environment variable is missing or empty in the service.")
    login = _json(await client.post("v3/auth/user/login", data={"username": username, "password": password}))
    credentials = login.get("data", login)
    token = credentials.get("accessToken") if isinstance(credentials, dict) else None
    if not isinstance(token, str) or not token or any(not 32 < ord(character) < 127 for character in token):
        raise NacosError("Nacos login did not return an access token.", 502)
    return token


@asynccontextmanager
async def _console(endpoint: str, username: str, password_env: str):
    try:
        async with asyncio.timeout(15), httpx.AsyncClient(
            base_url=endpoint,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            client.headers["accessToken"] = await _login(client, username, password_env)
            yield client
    except (httpx.HTTPError, TimeoutError):
        raise NacosError("Could not reach the configured Nacos Console.", 502) from None


async def _namespaces(client: httpx.AsyncClient) -> dict[str, str]:
    data = _data(
        await client.get("v3/console/core/namespace/list"),
        "Nacos could not list namespaces.",
    )
    error = NacosError("Nacos returned an invalid namespace list.", 502)
    if not isinstance(data, list):
        raise error
    namespaces: dict[str, str] = {}
    for row in data:
        if not isinstance(row, dict):
            raise error
        namespace_id = row.get("namespace")
        name = row.get("namespaceShowName")
        if not isinstance(namespace_id, str) or not isinstance(name, str):
            raise error
        namespace_id = namespace_id or "public"
        if namespace_id in namespaces:
            raise error
        namespaces[namespace_id] = name
    return namespaces


async def list_namespaces(endpoint: str, username: str, password_env: str) -> dict[str, str]:
    async with _console(endpoint, username, password_env) as client:
        return await _namespaces(client)


def _merged_state(response: httpx.Response, state: dict) -> bool:
    body = _response_object(response) or {}
    if response.status_code == 200:
        return all(key in body and body[key] == state.get(key) for key in _STATE_KEYS)
    if response.status_code != 410:
        return False
    if "code" not in body and isinstance(body.get("message"), str):
        # The servlet error handler can wrap the Nacos deprecation envelope as text.
        try:
            body = json.loads(body["message"])
        except (ValueError, RecursionError):
            return False
    return (
        isinstance(body, dict) and body.get("code") == 40000
        and isinstance(body.get("message"), str)
        and f"/{_STATE_ROUTE}" in body["message"]
    )


async def _require_publish_deployment(client: httpx.AsyncClient, target: dict[str, str]) -> None:
    try:
        async with asyncio.timeout(8):
            state = _json(await client.get(_STATE_ROUTE))
            if state.get("version") != "3.0.3":
                raise PublishUnavailable("Publishing requires the Nacos 3.0.3 merged Console.")
            if not _merged_state(await client.get("v1/console/server/state"), state):
                raise PublishUnavailable("Could not confirm merged mode. Use the URL of a merged Nacos Console.")
            if state.get("startup_mode") != "standalone" or state.get("datasource_platform") not in ("", "mysql", "derby"):
                raise PublishUnavailable("Merged mode confirmed. Publishing requires standalone Nacos with MySQL or embedded Derby.")
            if state.get("auth_enabled") != "true" or state.get("auth_system_type") != "nacos":
                raise PublishUnavailable("Merged mode confirmed. Enable built-in Nacos Console authentication to publish.")
            # A fresh request carries neither the session token nor any cookies.
            anonymous = httpx.Request("GET", client.base_url.join(_CONFIG_ROUTE), params=target)
            if (await client.send(anonymous, auth=None)).status_code not in (401, 403):
                raise PublishUnavailable("Merged mode confirmed, but the Console did not deny an unauthenticated config read.")
    except PublishUnavailable:
        raise
    except (NacosError, httpx.HTTPError, TimeoutError):
        raise PublishUnavailable("Could not verify publishing on the saved Nacos Console URL.") from None


async def test_console(endpoint: str, username: str, password_env: str) -> dict:
    async with _console(endpoint, username, password_env) as client:
        await _namespaces(client)
        try:
            await _require_publish_deployment(client, {
                "namespaceId": "public", "groupName": "DEFAULT_GROUP", "dataId": "duckdb-mcp-connection-test",
            })
        except PublishUnavailable as exc:
            return {"ok": True, "publish_available": False, "message": f"Nacos account verified. {exc}"}
    return {"ok": True, "publish_available": True, "message": "Nacos account verified. Merged mode confirmed."}


async def _config_data(client: httpx.AsyncClient, target: dict[str, str]) -> dict:
    response = await client.get(_CONFIG_ROUTE, params=target)
    if response.status_code == 404 and (_response_object(response) or {}).get("code") == 20004:
        raise ConfigMissing()
    data = _data(response, "The Nacos config is unavailable.")
    if data is None:
        raise ConfigMissing()
    return data


def _config_publish_problem(data: dict, data_id: str) -> str | None:
    if data_id.startswith("cipher-") or data.get("encryptedDataKey") not in (None, ""):
        return "Publishing requires an unencrypted Nacos config."
    # Stock Nacos replaces unrecognized types with its text default.
    if data.get("type") not in _CONFIG_TYPES:
        return "Publishing cannot preserve this Nacos config's type."
    return None


async def read_config(
    endpoint: str, username: str, password_env: str, namespace_id: str, group: str, data_id: str,
    *, for_publish: bool = False,
) -> ConfigRecord:
    async with _console(endpoint, username, password_env) as client:
        if namespace_id not in await _namespaces(client):
            raise NacosError("The selected namespace is unavailable on the Nacos server.", 404)
        target = {"namespaceId": namespace_id, "groupName": group, "dataId": data_id}
        if for_publish:
            await _require_publish_deployment(client, target)
        return _config_record(await _config_data(client, target), namespace_id, group, data_id)


def _config_record(data, namespace_id: str, group: str, data_id: str) -> ConfigRecord:
    if not isinstance(data, dict):
        raise NacosError("Nacos returned an invalid config record.", 502)
    returned_namespace = data.get("namespaceId")
    if returned_namespace == "":
        returned_namespace = "public"
    if (
        returned_namespace != namespace_id
        or data.get("groupName") != group
        or data.get("dataId") != data_id
    ):
        raise NacosError("Nacos returned a config for a different target.", 502)
    content = data.get("content")
    record_id = data.get("id")
    digest = data.get("md5")
    if (
        not isinstance(content, str)
        or not (type(record_id) is int or isinstance(record_id, str) and record_id)
        or not isinstance(digest, str)
        or not _CONTENT_DIGEST.fullmatch(digest)
    ):
        raise NacosError("Nacos returned a config without its content, record ID, or digest.", 502)
    try:
        content.encode("utf-8")
    except UnicodeEncodeError:
        raise NacosError("Nacos returned invalid config text.", 502) from None
    return ConfigRecord(content, str(record_id), digest, _config_publish_problem(data, data_id))


def _publish_response(response: httpx.Response) -> tuple[Outcome, str | None]:
    body = _response_object(response)
    code = body.get("code") if body is not None else None
    if type(code) is not int:
        code = None
    if response.status_code == 200 and code == 0 and body.get("data") is True:
        return "SUCCEEDED", None
    if response.status_code == 500 and code == 20005:
        return "NOT_APPLIED", "BASELINE_MISMATCH"
    if response.status_code in (401, 403) or (response.status_code == 400 and code in (10000, 20002, 20003)):
        return "NOT_APPLIED", "PUBLISH_REJECTED"
    return "UNKNOWN", "PUBLISH_UNCONFIRMED"


async def publish_config(
    username: str, password_env: str, baseline: Baseline, replacement: str,
) -> tuple[Outcome, str | None]:
    """Verify the running deployment, reread the exact target, and attempt one CAS publish."""
    target = {"namespaceId": baseline.namespace_id, "groupName": baseline.group, "dataId": baseline.data_id}
    attempted = False
    try:
        async with _console(baseline.endpoint, username, password_env) as client:
            await _require_publish_deployment(client, target)
            data = await _config_data(client, target)
            record = _config_record(data, baseline.namespace_id, baseline.group, baseline.data_id)
            if (record.record_id, record.content_digest) != (baseline.record_id, baseline.content_digest):
                return "NOT_APPLIED", "BASELINE_MISMATCH"
            if record.publish_problem is not None:
                return "NOT_APPLIED", "PUBLISH_UNAVAILABLE"

            form = {**target, "content": replacement}
            for field in ("type", "appName", "desc", "configTags"):
                value = data.get(field)
                if value is not None:
                    if not isinstance(value, str):
                        return "NOT_APPLIED", "READ_FAILED"
                    value.encode("utf-8")
                    form[field] = value
            request = client.build_request("POST", _CONFIG_ROUTE, data=form, headers={"casMd5": baseline.content_digest})
            attempted = True
            try:
                response = await client.send(request)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                return "NOT_APPLIED", "PUBLISH_NOT_SENT"
            return _publish_response(response)
    except ConfigMissing:
        return "NOT_APPLIED", "CONFIG_MISSING"
    except PublishUnavailable:
        return "NOT_APPLIED", "PUBLISH_UNAVAILABLE"
    except (NacosError, UnicodeError, httpx.TransportError):
        if attempted:
            return "UNKNOWN", "PUBLISH_UNCONFIRMED"
        return "NOT_APPLIED", "READ_FAILED"

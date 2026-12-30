"""Nacos v3 Console reads and the verified Admin HTTP CAS operation."""

from __future__ import annotations

import asyncio
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from .baseline import Baseline

_CONTENT_DIGEST = re.compile(r"[0-9a-fA-F]{32}")
_PUBLISH_STATE = {
    "version": "3.0.3", "startup_mode": "standalone", "datasource_platform": "",
    "auth_enabled": "true", "auth_system_type": "nacos",
}
_CONFIG_TYPES = ("properties", "xml", "json", "text", "html", "yaml", "toml", "unset")


class NacosError(Exception):
    """A safe message for the browser and MCP clients."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class ConfigMissing(NacosError):
    """Nacos confirmed that the exact config is absent."""

    def __init__(self):
        super().__init__("The Nacos config is unavailable.", 404)


@dataclass(frozen=True)
class ConfigRecord:
    content: str
    record_id: str
    content_digest: str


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


async def read_config(
    endpoint: str, username: str, password_env: str, namespace_id: str, group: str, data_id: str
) -> ConfigRecord:
    async with _console(endpoint, username, password_env) as client:
        if namespace_id not in await _namespaces(client):
            raise NacosError("The selected namespace is unavailable on the Nacos server.", 404)
        response = await client.get(
            "v3/console/cs/config",
            params={"namespaceId": namespace_id, "groupName": group, "dataId": data_id},
        )
        if response.status_code == 404:
            raise ConfigMissing()
        data = _data(response, "The Nacos config is unavailable.")
        if data is None:
            raise ConfigMissing()
        return _config_record(data, namespace_id, group, data_id)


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
    return ConfigRecord(content, str(record_id), digest)


def _publish_response(response: httpx.Response) -> tuple[str, str | None]:
    body = _response_object(response)
    code = body.get("code") if body is not None else None
    if type(code) is not int:
        code = None
    if response.status_code == 200 and code == 0 and body.get("data") is True:
        return "PUBLISHED", None
    if response.status_code == 500 and code == 20005:
        return "STALE", "BASELINE_MISMATCH"
    if response.status_code in (401, 403) or (response.status_code == 400 and code in (10000, 20002, 20003)):
        return "FAILED", "PUBLISH_REJECTED"
    return "OUTCOME_UNKNOWN", "PUBLISH_UNCONFIRMED"


async def publish_config(
    admin_endpoint: str, username: str, password_env: str, baseline: Baseline, replacement: str,
) -> tuple[str, str | None]:
    """Verify the running deployment, reread the exact target, and attempt one CAS publish."""
    target = {"namespaceId": baseline.namespace_id, "groupName": baseline.group, "dataId": baseline.data_id}
    attempted = False
    try:
        # The default HTTPX transport makes one request per send. The timeout
        # covers the verification, authentication, exact read, and mutation.
        async with asyncio.timeout(15), httpx.AsyncClient(
            base_url=admin_endpoint, trust_env=False, follow_redirects=False,
        ) as client:
            client.headers["Authorization"] = f"Bearer {await _login(client, username, password_env)}"
            state = _data(await client.get("v3/admin/core/state"), "Could not verify the Nacos deployment.")
            if not isinstance(state, dict) or any(state.get(key) != value for key, value in _PUBLISH_STATE.items()):
                return "FAILED", "PUBLISH_UNAVAILABLE"

            route = "v3/admin/cs/config"
            response = await client.get(route, params=target)
            if response.status_code == 404:
                code = (_response_object(response) or {}).get("code")
                if type(code) is int and code == 20004:
                    return "STALE", "CONFIG_MISSING"
            data = _data(response, "Could not read the Nacos config.")
            record = _config_record(data, baseline.namespace_id, baseline.group, baseline.data_id)
            if (record.record_id, record.content_digest) != (baseline.record_id, baseline.content_digest):
                return "STALE", "BASELINE_MISMATCH"
            if baseline.data_id.startswith("cipher-") or data.get("encryptedDataKey") not in (None, ""):
                return "FAILED", "PUBLISH_UNAVAILABLE"
            # Stock Nacos replaces unrecognized types with its text default.
            if data.get("type") not in _CONFIG_TYPES:
                return "FAILED", "PUBLISH_UNAVAILABLE"

            form = {**target, "content": replacement}
            for field in ("type", "appName", "desc", "configTags"):
                value = data.get(field)
                if value is not None:
                    if not isinstance(value, str):
                        return "FAILED", "READ_FAILED"
                    value.encode("utf-8")
                    form[field] = value
            request = client.build_request("POST", route, data=form, headers={"casMd5": baseline.content_digest})
            attempted = True
            return _publish_response(await client.send(request))
    except (NacosError, httpx.HTTPError, TimeoutError, UnicodeError):
        if attempted:
            return "OUTCOME_UNKNOWN", "PUBLISH_UNCONFIRMED"
        return "FAILED", "READ_FAILED"

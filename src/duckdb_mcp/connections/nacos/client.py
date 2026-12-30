"""Read-only client for the Nacos v3 Console API."""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx

_CONTENT_DIGEST = re.compile(r"[0-9a-fA-F]{32}")


class NacosError(Exception):
    """A safe message for the browser and MCP clients."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class ConfigMissing(NacosError):
    """The Console confirmed that the exact config is absent."""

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
    try:
        body = response.json()
    except ValueError:
        raise NacosError("Nacos returned an invalid Console response.", 502) from None
    if not isinstance(body, dict):
        raise NacosError("Nacos returned an invalid Console response.", 502)
    return body


def _data(response: httpx.Response, error_message: str):
    body = _json(response)
    if body.get("code") != 0 or "data" not in body:
        raise NacosError(error_message, 502)
    return body["data"]


@asynccontextmanager
async def _console(endpoint: str, username: str, password_env: str):
    password = os.environ.get(password_env)
    if not password:
        raise NacosError("The Nacos password environment variable is missing or empty in the service.")
    try:
        async with asyncio.timeout(15), httpx.AsyncClient(
            base_url=endpoint,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            login = _json(await client.post(
                "v3/auth/user/login", data={"username": username, "password": password}
            ))
            credentials = login.get("data", login)
            token = credentials.get("accessToken") if isinstance(credentials, dict) else None
            if not isinstance(token, str) or not token or any(
                not 32 < ord(character) < 127 for character in token
            ):
                raise NacosError("Nacos login did not return an access token.", 502)
            client.headers["accessToken"] = token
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

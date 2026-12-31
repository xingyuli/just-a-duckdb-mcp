"""Nacos connection settings and namespace selection."""

import re
from typing import Literal

from pydantic import BaseModel

from duckdb_mcp import catalog

from . import client

_ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class NamespaceDiscoveryRequest(BaseModel):
    endpoint: str
    username: str
    password_env: str


class CreateNacosConnectionRequest(NamespaceDiscoveryRequest):
    connection_type: Literal["nacos"]
    name: str
    namespace_ids: list[str]
    readonly: bool = False
    prod: bool = False


class UpdateNacosConnectionRequest(BaseModel):
    connection_type: Literal["nacos"]
    endpoint: str | None = None
    username: str | None = None
    password_env: str | None = None
    name: str | None = None
    namespace_ids: list[str] | None = None
    readonly: bool | None = None
    prod: bool | None = None


def _settings(endpoint: str, username: str, password_env: str) -> dict[str, str]:
    username = username.strip()
    password_env = password_env.strip()
    if not username:
        raise client.NacosError("A Nacos username is required.")
    if not _ENVIRONMENT_NAME.fullmatch(password_env):
        raise client.NacosError("Enter the environment variable name for the Nacos password.")
    return {
        "endpoint": client.normalized_endpoint(endpoint),
        "username": username,
        "password_env": password_env,
    }


async def discover_namespaces(request: NamespaceDiscoveryRequest) -> list[dict]:
    namespaces = await client.list_namespaces(**_settings(**request.model_dump()))
    return [
        {"namespace_id": namespace_id, "namespace_name": namespace_name}
        for namespace_id, namespace_name in namespaces.items()
    ]


async def test_connection(request: NamespaceDiscoveryRequest) -> dict:
    return await client.test_console(**_settings(**request.model_dump()))


def describe_resources(connection: dict) -> dict:
    return {
        "allowed_namespaces": [
            {"namespace_id": row["namespace_id"], "namespace_name": row["namespace_name"]}
            for row in connection["allowed_namespaces"]
        ],
    }


def browser_connection(connection: dict) -> dict:
    return {
        **{key: connection[key] for key in (
            "id", "name", "connection_type", "endpoint", "username", "password_env",
            "readonly", "prod", "created_at",
        )},
        **describe_resources(connection),
    }


async def save_connection(
    request: CreateNacosConnectionRequest | UpdateNacosConnectionRequest,
    previous: dict | None = None,
) -> dict:
    fields = request.model_dump(exclude_none=True, exclude={"connection_type", "namespace_ids"})
    values = {**(previous or {}), **fields}
    name = values["name"]
    if not catalog.is_plain_identifier(name) or name == catalog.CATALOG_DB_NAME:
        raise client.NacosError(
            "Connection name must be a plain identifier and cannot be duckdb_mcp."
        )
    settings = _settings(values["endpoint"], values["username"], values["password_env"])
    saved_namespaces = {
        row["namespace_id"]: row["namespace_name"]
        for row in values.get("allowed_namespaces", [])
    }
    same_endpoint = previous is not None and previous["endpoint"] == settings["endpoint"]

    namespace_ids = request.namespace_ids
    if namespace_ids is None:
        if saved_namespaces and not same_endpoint:
            raise client.NacosError("Choose the allowed namespaces for the new Nacos endpoint.")
        namespaces = saved_namespaces
    else:
        if len(set(namespace_ids)) != len(namespace_ids):
            raise client.NacosError("A namespace can be selected only once.")
        available = await client.list_namespaces(**settings) if namespace_ids else {}
        known = {**(saved_namespaces if same_endpoint else {}), **available}
        if any(namespace_id not in known for namespace_id in namespace_ids):
            raise client.NacosError("One or more selected namespaces are unavailable on this Nacos endpoint.")
        namespaces = {namespace_id: known[namespace_id] for namespace_id in namespace_ids}

    saved = catalog.save_nacos_connection(
        name, **settings, readonly=values["readonly"], prod=values["prod"],
        namespaces=namespaces, previous=previous,
    )
    return browser_connection(saved)

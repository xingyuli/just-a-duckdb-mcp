"""Nacos connection settings and namespace selection."""

import re
import uuid
from typing import Literal

from pydantic import BaseModel

from duckdb_mcp import catalog
from duckdb_mcp.catalog.connections import ConnectionStore

from . import client, proposals

_ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_SETTINGS_FIELDS = ("endpoint", "endpoint_revision", "allowed_namespaces")
_SETTINGS_SQL = """
    SELECT e.endpoint, e.endpoint_revision,
           ARRAY(SELECT struct_pack(
                      namespace_id := n.namespace_id,
                      namespace_name := n.namespace_name,
                      selection_id := n.selection_id
                  ) FROM duckdb_mcp.nacos_namespace_selections n
                  WHERE n.connection_id = e.connection_id ORDER BY n.namespace_id)
    FROM duckdb_mcp.nacos_connections e
    WHERE e.connection_id = ?
"""


def ensure_settings_tables(db) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS duckdb_mcp.nacos_connections (
            connection_id TEXT PRIMARY KEY,
            endpoint TEXT NOT NULL,
            endpoint_revision TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS duckdb_mcp.nacos_namespace_selections (
            connection_id TEXT NOT NULL,
            namespace_id TEXT NOT NULL,
            namespace_name TEXT NOT NULL,
            selection_id TEXT NOT NULL,
            PRIMARY KEY (connection_id, namespace_id)
        )
    """)


class NamespaceDiscoveryRequest(BaseModel):
    endpoint: str
    username: str
    password_env: str


class DraftNacosConnectionRequest(NamespaceDiscoveryRequest):
    connection_type: Literal["nacos"]


class CreateNacosConnectionRequest(DraftNacosConnectionRequest):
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
    namespaces = await client.list_namespaces(**_settings(request.endpoint, request.username, request.password_env))
    return [
        {"namespace_id": namespace_id, "namespace_name": namespace_name}
        for namespace_id, namespace_name in namespaces.items()
    ]


async def test_connection(request: NamespaceDiscoveryRequest) -> dict:
    return await client.test_console(**_settings(request.endpoint, request.username, request.password_env))


def _read_settings(db, connection_id: str) -> dict | None:
    row = db.execute(_SETTINGS_SQL, [connection_id]).fetchone()
    return dict(zip(_SETTINGS_FIELDS, row)) if row is not None else None


def _public_namespaces(settings: dict) -> list[dict]:
    return [
        {"namespace_id": row["namespace_id"], "namespace_name": row["namespace_name"]}
        for row in settings["allowed_namespaces"]
    ]


def describe_resources(saved: dict) -> dict:
    return {"allowed_namespaces": _public_namespaces(saved)}


def browser_view(saved: dict) -> dict:
    return {**saved, "allowed_namespaces": _public_namespaces(saved)}


async def prepare_settings(
    request: CreateNacosConnectionRequest | UpdateNacosConnectionRequest, previous: dict | None,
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

    return {
        "name": name, **settings, "readonly": values["readonly"], "prod": values["prod"],
        "namespaces": namespaces,
    }


def _write_settings(db, connection_id: str, fields: dict, previous: dict | None) -> list[dict] | None:
    endpoint = fields["endpoint"]
    same_endpoint = previous is not None and previous["endpoint"] == endpoint
    same_binding = same_endpoint and all(previous[key] == fields[key] for key in ("username", "password_env"))
    revision = previous["endpoint_revision"] if same_binding else str(uuid.uuid4())
    selection_ids = {
        row["namespace_id"]: row["selection_id"] for row in previous["allowed_namespaces"]
    } if same_endpoint else {}

    if previous is not None:
        db.execute(
            "DELETE FROM duckdb_mcp.nacos_namespace_selections WHERE connection_id = ?",
            [connection_id],
        )
    db.execute(
        "INSERT INTO duckdb_mcp.nacos_connections (connection_id, endpoint, endpoint_revision) "
        "VALUES (?, ?, ?) ON CONFLICT (connection_id) DO UPDATE "
        "SET endpoint = EXCLUDED.endpoint, endpoint_revision = EXCLUDED.endpoint_revision",
        [connection_id, endpoint, revision],
    )
    if fields["namespaces"]:
        db.executemany(
            "INSERT INTO duckdb_mcp.nacos_namespace_selections "
            "(connection_id, namespace_id, namespace_name, selection_id) VALUES (?, ?, ?, ?)",
            [
                (
                    connection_id, namespace_id, namespace_name,
                    selection_ids[namespace_id] if namespace_id in selection_ids else str(uuid.uuid4()),
                )
                for namespace_id, namespace_name in fields["namespaces"].items()
            ],
        )
    if previous is not None:
        return proposals.invalidate_waiting(db, connection_id, all_namespaces=fields["readonly"] or not same_binding)
    return None


def _delete_settings(db, connection_id: str) -> list[dict]:
    db.execute("DELETE FROM duckdb_mcp.nacos_connections WHERE connection_id = ?", [connection_id])
    db.execute("DELETE FROM duckdb_mcp.nacos_namespace_selections WHERE connection_id = ?", [connection_id])
    return proposals.invalidate_waiting(db, connection_id, all_namespaces=True)


connection_store = ConnectionStore("nacos", _read_settings, _write_settings, _delete_settings)

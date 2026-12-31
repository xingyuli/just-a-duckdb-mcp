"""Nacos connection settings and namespace selection."""

import re
import uuid
from typing import Literal

import duckdb
from pydantic import BaseModel

from duckdb_mcp import catalog
from duckdb_mcp.catalog import nacos_proposals

from . import client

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


def migrate_legacy_settings(db) -> None:
    db.execute("DROP TABLE IF EXISTS duckdb_mcp.nacos_connections")
    ensure_settings_tables(db)
    endpoint, revision = (
        column if catalog._column_exists("legacy_connections", column, db=db) else "NULL"
        for column in ("endpoint", "endpoint_revision")
    )
    db.execute(
        "INSERT INTO duckdb_mcp.nacos_connections (connection_id, endpoint, endpoint_revision) "
        f"SELECT id, {endpoint}, {revision} FROM duckdb_mcp.legacy_connections "
        "WHERE connection_type = 'nacos'"
    )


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


def _read_settings(db, connection_id: str) -> dict | None:
    row = db.execute(_SETTINGS_SQL, [connection_id]).fetchone()
    return dict(zip(_SETTINGS_FIELDS, row)) if row is not None else None


def _read_saved(db, connection_id: str) -> dict | None:
    connection = catalog.get_connection_by_id(connection_id, db=db)
    if connection is None or connection["connection_type"] != "nacos":
        return None
    settings = _read_settings(db, connection_id)
    return {**connection, **settings} if settings is not None else None


def get_saved_connection(connection_id: str) -> dict | None:
    return catalog.transaction(lambda db: _read_saved(db, connection_id))


def _public_namespaces(settings: dict) -> list[dict]:
    return [
        {"namespace_id": row["namespace_id"], "namespace_name": row["namespace_name"]}
        for row in settings["allowed_namespaces"]
    ]


def describe_resources(db, connection: dict) -> dict | None:
    settings = _read_settings(db, connection["id"])
    return {"allowed_namespaces": _public_namespaces(settings)} if settings is not None else None


def _browser(saved: dict) -> dict:
    return {**saved, "allowed_namespaces": _public_namespaces(saved)}


def browser_connection(db, connection: dict) -> dict | None:
    settings = _read_settings(db, connection["id"])
    return _browser({**connection, **settings}) if settings is not None else None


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

    saved = save_settings(
        name, **settings, readonly=values["readonly"], prod=values["prod"],
        namespaces=namespaces, previous=previous,
    )
    return _browser(saved)


def save_settings(
    name: str, endpoint: str, username: str, password_env: str, readonly: bool,
    prod: bool, namespaces: dict[str, str], *, previous: dict | None = None,
) -> dict:
    """Save the shared fields, endpoint binding, and namespace selections together."""
    connection_id = previous["id"] if previous else str(uuid.uuid4())

    def write(db):
        current = _read_saved(db, connection_id)
        if current != previous:
            raise catalog.CatalogError("The connection changed. Reload it and try again.", 409)

        same_endpoint = current is not None and current["endpoint"] == endpoint
        same_credentials = current is not None and (
            current["username"], current["password_env"]
        ) == (username, password_env)
        same_binding = same_endpoint and same_credentials
        revision = current["endpoint_revision"] if same_binding else str(uuid.uuid4())
        selection_ids = {
            row["namespace_id"]: row["selection_id"] for row in current["allowed_namespaces"]
        } if same_endpoint else {}

        identity = {
            "name": name,
            "username": username,
            "password_env": password_env,
            "readonly": readonly,
            "prod": prod,
        }
        if current is None:
            catalog.insert_connection(db, connection_id, "nacos", identity)
        else:
            catalog.update_connection(db, connection_id, identity)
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
        if namespaces:
            db.executemany(
                "INSERT INTO duckdb_mcp.nacos_namespace_selections "
                "(connection_id, namespace_id, namespace_name, selection_id) VALUES (?, ?, ?, ?)",
                [
                    (
                        connection_id, namespace_id, namespace_name,
                        selection_ids[namespace_id] if namespace_id in selection_ids else str(uuid.uuid4()),
                    )
                    for namespace_id, namespace_name in namespaces.items()
                ],
            )
        if current is not None:
            nacos_proposals.invalidate_waiting(db, connection_id, all_namespaces=readonly or not same_binding)
        saved = _read_saved(db, connection_id)
        assert saved is not None
        return saved

    try:
        return catalog.transaction(write)
    except duckdb.ConstraintException:
        raise catalog.CatalogError("A connection with this name already exists.") from None


def delete_connection(connection_id: str) -> bool:
    def delete(db):
        if not catalog.delete_connection(db, connection_id, "nacos"):
            return False
        db.execute("DELETE FROM duckdb_mcp.nacos_connections WHERE connection_id = ?", [connection_id])
        db.execute(
            "DELETE FROM duckdb_mcp.nacos_namespace_selections WHERE connection_id = ?",
            [connection_id],
        )
        nacos_proposals.invalidate_waiting(db, connection_id, all_namespaces=True)
        return True

    return catalog.transaction(delete)

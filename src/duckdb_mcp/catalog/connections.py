"""Shared persistence for catalog connections and their type-specific settings."""

import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

import duckdb

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals


@dataclass(frozen=True)
class ConnectionStore:
    """Run parent and extension operations together under the catalog lock.

    Extension writes and deletes can return the proposal rows they invalidated.
    """

    connection_type: str
    read_settings: Callable[[duckdb.DuckDBPyConnection, str], dict | None]
    write_settings: Callable[[duckdb.DuckDBPyConnection, str, dict, dict | None], list[dict] | None]
    delete_settings: Callable[[duckdb.DuckDBPyConnection, str], list[dict] | None]

    def load(self, db, parent: dict) -> dict | None:
        """Load the extension for an existing parent in the same snapshot."""
        if parent["connection_type"] != self.connection_type:
            return None
        settings = self.read_settings(db, parent["id"])
        return {**settings, **parent} if settings is not None else None

    def get(self, connection_id: str, *, db=None) -> dict | None:
        if db is None:
            return catalog.transaction(lambda db: self.get(connection_id, db=db))
        parent = catalog.get_connection_by_id(connection_id, db=db)
        return self.load(db, parent) if parent is not None else None

    def create(self, fields: dict) -> dict:
        connection_id = str(uuid.uuid4())

        def write(db):
            try:
                catalog.insert_connection(db, connection_id, self.connection_type, fields)
            except duckdb.ConstraintException:
                raise self._name_taken(fields["name"]) from None
            self.write_settings(db, connection_id, fields, None)
            return self._require_saved(db, connection_id)

        return catalog.transaction(write)

    def update(self, connection_id: str, fields: dict, *, expected: dict) -> dict:
        """Apply prepared fields only if the saved settings still match the draft's base."""
        def write(db):
            current = self.get(connection_id, db=db)
            if current != expected:
                raise catalog.CatalogError("The connection changed. Reload it and try again.", 409)
            if not fields:
                return current, None
            try:
                catalog.update_connection(db, connection_id, fields)
            except duckdb.ConstraintException:
                raise self._name_taken(fields["name"]) from None
            invalidated = self.write_settings(db, connection_id, fields, current)
            return self._require_saved(db, connection_id), invalidated

        saved, invalidated = catalog.transaction(write)
        proposals.notify_invalidated(invalidated)
        return saved

    def delete(self, connection_id: str) -> bool:
        def write(db):
            if not catalog.delete_connection(db, connection_id, self.connection_type):
                return False, None
            return True, self.delete_settings(db, connection_id)

        deleted, invalidated = catalog.transaction(write)
        proposals.notify_invalidated(invalidated)
        return deleted

    def _require_saved(self, db, connection_id: str) -> dict:
        saved = self.get(connection_id, db=db)
        if saved is None:
            raise RuntimeError("The connection extension did not save its settings.")
        return saved

    @staticmethod
    def _name_taken(name: str) -> catalog.CatalogError:
        return catalog.CatalogError(f"A connection named '{name}' already exists.")


def list_saved(db, stores: Mapping[str, ConnectionStore]) -> Iterator[dict]:
    """Read saved connections and their registered extensions in catalog order."""
    for parent in catalog.list_connections(db=db):
        store = stores.get(parent["connection_type"])
        if store is not None:
            saved = store.load(db, parent)
            if saved is not None:
                yield saved

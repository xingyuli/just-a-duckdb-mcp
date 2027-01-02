"""Durable SQL and connection links for database proposals."""

import uuid

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals

from .settings import connection_store

CONNECTION_TYPE = "database"
WAIT_SECONDS = proposals.DEFAULT_WAIT_SECONDS


def ensure_tables(db) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS duckdb_mcp.database_scripts (
            proposal_id TEXT PRIMARY KEY,
            sql TEXT NOT NULL,
            executed_sql TEXT
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS duckdb_mcp.database_script_connections (
            proposal_id TEXT NOT NULL,
            connection_id TEXT NOT NULL,
            PRIMARY KEY (proposal_id, connection_id)
        )
    """)


def create(
    connection_ids: list[str], sql: str, prod_involved: bool, token_id: str | None = None, *,
    proposal_id: str | None = None,
) -> dict:
    """Store the proposal, SQL and connection IDs in a single transaction."""
    proposal_id = proposal_id or str(uuid.uuid4())

    def insert(db):
        if token_id is not None and not catalog.token_is_active(db, token_id):
            raise catalog.CatalogError("Invalid or revoked token", 403)
        return proposal_store.create(
            db, proposal_id, token_id or "", prod_involved, WAIT_SECONDS,
            {"sql": sql, "connection_ids": connection_ids},
        )

    return catalog.transaction(insert)


def execution_payload(db, script: dict) -> dict:
    """Pin the current connection settings in the same transaction as the claim."""
    connections = {
        connection_id: connection_store.get(connection_id, db=db)
        for connection_id in script["connection_ids"]
    }
    return {**script, "connections": connections}


def _write_payload(db, proposal_id: str, payload: dict) -> None:
    db.execute("INSERT INTO duckdb_mcp.database_scripts (proposal_id, sql) VALUES (?, ?)", [
        proposal_id, payload["sql"],
    ])
    links = [(proposal_id, connection_id) for connection_id in dict.fromkeys(payload["connection_ids"])]
    if links:
        db.executemany("""
            INSERT INTO duckdb_mcp.database_script_connections (proposal_id, connection_id)
            VALUES (?, ?)
        """, links)


def _read_payloads(db, proposal_ids: list[str]) -> dict[str, dict]:
    # The links are inserted in submission order and are immutable.
    rows = db.execute("""
        SELECT s.proposal_id, s.sql, s.executed_sql,
               COALESCE(list(l.connection_id ORDER BY l.rowid)
                        FILTER (WHERE l.connection_id IS NOT NULL), []),
               COALESCE(list(COALESCE(c.name, l.connection_id) ORDER BY l.rowid)
                        FILTER (WHERE l.connection_id IS NOT NULL), [])
        FROM duckdb_mcp.database_scripts s
        LEFT JOIN duckdb_mcp.database_script_connections l ON l.proposal_id = s.proposal_id
        LEFT JOIN duckdb_mcp.connections c ON c.id = l.connection_id
        WHERE s.proposal_id IN (SELECT unnest(?::TEXT[]))
        GROUP BY s.proposal_id, s.sql, s.executed_sql
    """, [proposal_ids]).fetchall()
    return {
        proposal_id: {
            "sql": sql, "executed_sql": executed_sql, "connection_ids": connection_ids,
            "connection_names": connection_names,
        }
        for proposal_id, sql, executed_sql, connection_ids, connection_names in rows
    }


def _finish_payload(db, proposal_id: str, outcome: proposals.Outcome) -> None:
    if outcome == "SUCCEEDED":
        db.execute("UPDATE duckdb_mcp.database_scripts SET executed_sql = sql WHERE proposal_id = ?", [proposal_id])


proposal_store = proposals.ProposalStore(
    connection_type=CONNECTION_TYPE,
    read_payloads=_read_payloads,
    write_payload=_write_payload,
    finish_payload=_finish_payload,
)

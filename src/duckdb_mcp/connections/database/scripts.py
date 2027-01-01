"""Durable SQL and connection links for database proposals."""

import json
import uuid

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals

CONNECTION_TYPE = "database"
WAIT_SECONDS = 900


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


def copy_legacy(db) -> None:
    """Refresh the staged script rows from the legacy table before serving them."""
    if not catalog._table_exists(db, "scripts"):
        return
    token_id = (
        "COALESCE(token_id, '')" if catalog._column_exists("scripts", "token_id", db=db) else "''"
    )
    db.execute("""
        DELETE FROM duckdb_mcp.proposals
        WHERE connection_type = 'database' AND id IN (SELECT id FROM duckdb_mcp.scripts)
    """)
    db.execute(f"""
        INSERT INTO duckdb_mcp.proposals (
            id, connection_type, token_id, prod_involved, state, reason,
            created_at, deadline_at, completed_at
        )
        SELECT id, 'database', {token_id}, prod_involved, state, reason,
               created_at, created_at + INTERVAL {WAIT_SECONDS} SECOND, NULL
        FROM duckdb_mcp.scripts
    """)
    db.execute("""
        INSERT OR REPLACE INTO duckdb_mcp.database_scripts (proposal_id, sql, executed_sql)
        SELECT id, sql, executed_sql FROM duckdb_mcp.scripts
    """)
    db.execute("""
        DELETE FROM duckdb_mcp.database_script_connections
        WHERE proposal_id IN (SELECT id FROM duckdb_mcp.scripts)
    """)
    rows = db.execute("SELECT id, connection_ids FROM duckdb_mcp.scripts").fetchall()
    _store_links(db, [
        (proposal_id, connection_id)
        for proposal_id, raw in rows
        for connection_id in _legacy_connection_ids(raw)
    ])


def _legacy_connection_ids(raw: str | None) -> list[str]:
    try:
        ids = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(ids, list):
        return []
    return list(dict.fromkeys(value for value in ids if isinstance(value, str)))


def _store_links(db, links: list[tuple[str, str]]) -> None:
    if links:
        db.executemany("""
            INSERT INTO duckdb_mcp.database_script_connections (proposal_id, connection_id)
            VALUES (?, ?)
        """, links)


def create(
    connection_ids: list[str], sql: str, prod_involved: bool, token_id: str | None = None, *,
    proposal_id: str | None = None,
) -> dict:
    """Store the proposal, SQL and connection IDs in a single transaction."""
    proposal_id = proposal_id or str(uuid.uuid4())

    def insert(db):
        if token_id is not None and db.execute("""
            SELECT 1 FROM duckdb_mcp.tokens WHERE id = ? AND revoked_at IS NULL
        """, [token_id]).fetchone() is None:
            raise catalog.CatalogError("Invalid or revoked token", 403)
        proposal = proposals.create(
            db, proposal_id, CONNECTION_TYPE, token_id or "", prod_involved, WAIT_SECONDS,
        )
        db.execute("""
            INSERT INTO duckdb_mcp.database_scripts (proposal_id, sql) VALUES (?, ?)
        """, [proposal_id, sql])
        links = [(proposal_id, connection_id) for connection_id in dict.fromkeys(connection_ids)]
        _store_links(db, links)
        return proposal

    return catalog.transaction(insert)


def _details(db, rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    # The links are inserted in submission order and are immutable.
    payloads = db.execute("""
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
    """, [[row["id"] for row in rows]]).fetchall()
    by_id = {
        proposal_id: {
            "sql": sql, "executed_sql": executed_sql, "connection_ids": connection_ids,
            "connection_names": connection_names,
        }
        for proposal_id, sql, executed_sql, connection_ids, connection_names in payloads
    }
    return [
        {
            **{key: row[key] for key in (
                "id", "state", "reason", "prod_involved", "created_at", "deadline_at", "completed_at",
            )},
            **by_id[row["id"]],
        }
        for row in rows
    ]


def summaries(db, rows: list[dict]) -> list[dict]:
    return [{"kind": CONNECTION_TYPE, **script} for script in _details(db, rows)]


def list_all() -> list[dict]:
    def read(db):
        rows = _details(db, proposals.list_all(db, [CONNECTION_TYPE]))
        keys = (
            "id", "connection_ids", "sql", "state", "reason", "executed_sql", "prod_involved", "created_at",
        )
        return [{key: row[key] for key in keys} for row in rows]

    return catalog.transaction(read)


def get(proposal_id: str) -> dict | None:
    def read(db):
        proposal = proposals.get(db, proposal_id, CONNECTION_TYPE)
        if proposal is not None:
            return _details(db, [proposal])[0] | {"token_id": proposal["token_id"] or None}
        return None

    return catalog.transaction(read)


def decide(
    proposal_id: str, state: str, reason: str | None = None,
) -> tuple[dict | None, bool]:
    """Decide a waiting script, or claim it for execution exactly once."""
    def change(db):
        changed = proposals.transition_waiting(
            db, CONNECTION_TYPE, state, reason, proposal_ids=[proposal_id],
            completing=state != "EXECUTING",
        )
        proposal = changed[0] if changed else proposals.get(db, proposal_id, CONNECTION_TYPE)
        if proposal is None:
            return None, False
        return _details(db, [proposal])[0], bool(changed)

    return catalog.transaction(change)


def finish_execution(proposal_id: str, state: str, reason: str | None = None) -> None:
    def change(db):
        if proposals.finish_claimed(
            db, CONNECTION_TYPE, "EXECUTING", state, reason, proposal_id=proposal_id,
        ) and state == "APPROVED":
            db.execute("""
                UPDATE duckdb_mcp.database_scripts SET executed_sql = sql WHERE proposal_id = ?
            """, [proposal_id])

    catalog.transaction(change)


def recover(db, *, after_upgrade: bool) -> None:
    """Expire abandoned reviews and record an interrupted execution."""
    proposals.transition_waiting(
        db, CONNECTION_TYPE, "EXPIRED", "RESTART", only_due=after_upgrade,
    )
    proposals.finish_claimed(
        db, CONNECTION_TYPE, "EXECUTING", "FAILED",
        "The service restarted while running the script. The SQL outcome is unknown.",
    )

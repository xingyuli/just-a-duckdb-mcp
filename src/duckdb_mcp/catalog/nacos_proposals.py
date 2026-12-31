"""Durable Nacos approval metadata and conditional state transitions."""

from dataclasses import dataclass

from duckdb_mcp import catalog
from duckdb_mcp.catalog import module_rows

_COLUMNS = (
    "id", "connection_id", "connection_name", "namespace_id", "namespace_name",
    "group", "data_id", "token_id", "prod_involved", "state", "reason",
    "created_at", "deadline_at", "completed_at",
)
_SELECT = ", ".join('"group"' if key == "group" else key for key in _COLUMNS)
_TABLE = "duckdb_mcp.nacos_proposals"
# Both waiting transitions use this assignment so a passed deadline expires before any other outcome.
_DEADLINE_ASSIGNMENT = (
    "state = CASE WHEN deadline_at <= now() THEN 'EXPIRED' ELSE ? END, "
    "reason = CASE WHEN deadline_at <= now() THEN 'DEADLINE' ELSE ? END"
)


@dataclass(frozen=True)
class ClaimedCredentials:
    username: str
    password_env: str


def initialize() -> None:
    """Recover reviews and unresolved publish claims left by the previous process."""
    with catalog._lock:
        db = catalog.get_connection()
        db.execute(f"""
            CREATE TABLE IF NOT EXISTS {_TABLE} (
                id TEXT PRIMARY KEY,
                connection_id TEXT NOT NULL,
                connection_name TEXT NOT NULL,
                namespace_id TEXT NOT NULL,
                namespace_name TEXT NOT NULL,
                "group" TEXT NOT NULL,
                data_id TEXT NOT NULL,
                token_id TEXT NOT NULL,
                prod_involved BOOLEAN NOT NULL,
                state TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',
                reason TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT now(),
                deadline_at TIMESTAMP NOT NULL,
                completed_at TIMESTAMP
            )
        """)
        db.execute(f"""
            UPDATE {_TABLE}
            SET state = CASE WHEN state = 'PUBLISHING' THEN 'OUTCOME_UNKNOWN' ELSE 'EXPIRED' END,
                reason = 'RESTART', completed_at = now()
            WHERE state IN ('WAIT_FOR_APPROVAL', 'PUBLISHING')
        """)


def open_review(
    proposal_id: str, *, connection_id: str, endpoint_revision: str, namespace_id: str,
    selection_id: str, group: str, data_id: str, token_id: str, wait_seconds: float,
) -> str | None:
    """Record the review if the token and writable target still match."""
    with catalog._lock:
        db = catalog.get_connection()
        if db.execute(
            "SELECT 1 FROM duckdb_mcp.tokens WHERE id = ? AND revoked_at IS NULL",
            [token_id],
        ).fetchone() is None:
            return "TOKEN_REVOKED"

        row = db.execute(f"""
            INSERT INTO {_TABLE} (
                id, connection_id, connection_name, namespace_id, namespace_name,
                "group", data_id, token_id, prod_involved, deadline_at
            )
            SELECT ?, c.id, c.name, n.namespace_id, n.namespace_name, ?, ?, ?, c.prod,
                   now() + INTERVAL 1 SECOND * ?
            FROM {module_rows.MODULE_CONNECTIONS} c
            JOIN duckdb_mcp.nacos_connections e ON e.connection_id = c.id
            JOIN duckdb_mcp.nacos_namespace_selections n ON n.connection_id = c.id
            WHERE c.id = ? AND c.connection_type = 'nacos' AND e.endpoint_revision = ?
              AND NOT c.readonly AND n.namespace_id = ? AND n.selection_id = ?
            RETURNING id
        """, [
            proposal_id, group, data_id, token_id, wait_seconds,
            connection_id, endpoint_revision, namespace_id, selection_id,
        ]).fetchone()
        return None if row is not None else "TARGET_CHANGED"


def get(proposal_id: str) -> dict | None:
    with catalog._lock:
        row = catalog.get_connection().execute(
            f"SELECT {_SELECT} FROM {_TABLE} WHERE id = ?", [proposal_id],
        ).fetchone()
    return dict(zip(_COLUMNS, row)) if row is not None else None


def list_all() -> list[dict]:
    with catalog._lock:
        rows = catalog.get_connection().execute(
            f"SELECT {_SELECT} FROM {_TABLE} ORDER BY created_at DESC",
        ).fetchall()
    return [dict(zip(_COLUMNS, row)) for row in rows]


def finish_waiting(proposal_id: str, state: str, reason: str | None = None) -> dict | None:
    """Commit one transition from WAIT_FOR_APPROVAL, giving the deadline priority."""
    with catalog._lock:
        row = catalog.get_connection().execute(f"""
            UPDATE {_TABLE}
            SET {_DEADLINE_ASSIGNMENT},
                completed_at = now()
            WHERE id = ? AND state = 'WAIT_FOR_APPROVAL'
            RETURNING {_SELECT}
        """, [state, reason, proposal_id]).fetchone()
    return dict(zip(_COLUMNS, row)) if row is not None else None


def invalidate_waiting(db, connection_id: str, *, all_namespaces: bool) -> None:
    """Fail waiting proposals whose binding changed in the settings transaction."""
    if not catalog._table_exists(db, "nacos_proposals"):
        return
    db.execute(f"""
        UPDATE {_TABLE} AS p
        SET state = 'FAILED', reason = 'TARGET_CHANGED', completed_at = now()
        WHERE p.connection_id = ? AND p.state = 'WAIT_FOR_APPROVAL'
          AND p.deadline_at > now() AND (? OR NOT EXISTS (
              SELECT 1 FROM duckdb_mcp.nacos_namespace_selections n
              WHERE n.connection_id = p.connection_id AND n.namespace_id = p.namespace_id
          ))
    """, [connection_id, all_namespaces])


def claim(
    proposal_id: str, *, endpoint: str | None, endpoint_revision: str | None,
    selection_id: str | None,
) -> tuple[dict | None, ClaimedCredentials | None]:
    """Check and claim approval under one catalog lock, returning pinned credentials if won."""
    with catalog._lock:
        db = catalog.get_connection()
        row = db.execute(f"""
            SELECT {_SELECT}, EXISTS (
                SELECT 1 FROM duckdb_mcp.tokens WHERE id = p.token_id AND revoked_at IS NULL
            )
            FROM {_TABLE} p WHERE p.id = ?
        """, [proposal_id]).fetchone()
        if row is None:
            return None, None
        proposal = dict(zip(_COLUMNS, row))
        if proposal["state"] != "WAIT_FOR_APPROVAL":
            return proposal, None

        valid_token = row[-1]
        credentials = db.execute(f"""
            SELECT c.username, c.password_env FROM {module_rows.MODULE_CONNECTIONS} c
            JOIN duckdb_mcp.nacos_connections e ON e.connection_id = c.id
            JOIN duckdb_mcp.nacos_namespace_selections n ON n.connection_id = c.id
            WHERE c.id = ? AND c.connection_type = 'nacos' AND NOT c.readonly
              AND e.endpoint = ? AND e.endpoint_revision = ?
              AND n.namespace_id = ? AND n.selection_id = ?
        """, [
            proposal["connection_id"], endpoint, endpoint_revision, proposal["namespace_id"], selection_id,
        ]).fetchone()

        if not valid_token:
            state, reason = "EXPIRED", "TOKEN_REVOKED"
        elif endpoint_revision is None:
            state, reason = "FAILED", "REVIEW_UNAVAILABLE"
        elif credentials is None:
            state, reason = "FAILED", "TARGET_CHANGED"
        else:
            state, reason = "PUBLISHING", None

        row = db.execute(f"""
            UPDATE {_TABLE}
            SET {_DEADLINE_ASSIGNMENT},
                completed_at = CASE WHEN deadline_at <= now() OR ? THEN now() END
            WHERE id = ? RETURNING {_SELECT}
        """, [state, reason, state != "PUBLISHING", proposal_id]).fetchone()
        proposal = dict(zip(_COLUMNS, row))
        return proposal, ClaimedCredentials(*credentials) if proposal["state"] == "PUBLISHING" else None


def finish_publishing(proposal_id: str, state: str, reason: str | None) -> dict | None:
    """Persist the result of a claimed publish before its waiter is signaled."""
    with catalog._lock:
        row = catalog.get_connection().execute(f"""
            UPDATE {_TABLE} SET state = ?, reason = ?, completed_at = now()
            WHERE id = ? AND state = 'PUBLISHING'
            RETURNING {_SELECT}
        """, [state, reason, proposal_id]).fetchone()
    return dict(zip(_COLUMNS, row)) if row is not None else None


def completed_ids(proposal_ids: list[str]) -> list[str]:
    with catalog._lock:
        rows = catalog.get_connection().execute(f"""
            SELECT id FROM {_TABLE} WHERE id IN (SELECT unnest(?::TEXT[]))
            AND state NOT IN ('WAIT_FOR_APPROVAL', 'PUBLISHING')
        """, [proposal_ids]).fetchall()
    return [row[0] for row in rows]

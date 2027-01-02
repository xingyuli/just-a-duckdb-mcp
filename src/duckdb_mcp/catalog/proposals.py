"""Shared proposal metadata and deadline-aware state changes."""

from duckdb_mcp import catalog

_COLUMNS = (
    "id", "connection_type", "token_id", "prod_involved", "state", "reason",
    "created_at", "deadline_at", "completed_at",
)
_SELECT = ", ".join(_COLUMNS)


def ensure_table(db) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS duckdb_mcp.proposals (
            id TEXT PRIMARY KEY,
            connection_type TEXT NOT NULL,
            token_id TEXT NOT NULL,
            prod_involved BOOLEAN NOT NULL,
            state TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',
            reason TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            deadline_at TIMESTAMP NOT NULL,
            completed_at TIMESTAMP
        )
    """)


def create(
    db, proposal_id: str, connection_type: str, token_id: str, prod_involved: bool, wait_seconds: float,
) -> dict:
    row = db.execute(f"""
        INSERT INTO duckdb_mcp.proposals (id, connection_type, token_id, prod_involved, deadline_at)
        VALUES (?, ?, ?, ?, now() + INTERVAL 1 SECOND * ?)
        RETURNING {_SELECT}
    """, [proposal_id, connection_type, token_id, prod_involved, wait_seconds]).fetchone()
    return dict(zip(_COLUMNS, row))


def get(db, proposal_id: str, connection_type: str | None = None) -> dict | None:
    row = db.execute(f"""
        SELECT {_SELECT} FROM duckdb_mcp.proposals
        WHERE id = ? AND (?::TEXT IS NULL OR connection_type = ?)
    """, [proposal_id, connection_type, connection_type]).fetchone()
    return dict(zip(_COLUMNS, row)) if row is not None else None


def list_all(db, connection_types: list[str]) -> list[dict]:
    rows = db.execute(f"""
        SELECT {_SELECT} FROM duckdb_mcp.proposals
        WHERE connection_type IN (SELECT unnest(?::TEXT[]))
        ORDER BY created_at DESC
    """, [connection_types]).fetchall()
    return [dict(zip(_COLUMNS, row)) for row in rows]


def transition_waiting(
    db, connection_type: str | None, state: str, reason: str | None = None, *,
    proposal_ids: list[str] | None = None, token_id: str | None = None,
    completing: bool = True, only_due: bool = False,
) -> list[dict]:
    """Change only waiting rows, with the persisted deadline taking precedence."""
    rows = db.execute(f"""
        UPDATE duckdb_mcp.proposals
        SET state = CASE WHEN deadline_at <= now() THEN 'EXPIRED' ELSE ? END,
            reason = CASE WHEN deadline_at <= now() THEN 'DEADLINE' ELSE ? END,
            completed_at = CASE WHEN deadline_at <= now() OR ? THEN now() ELSE NULL END
        WHERE (?::TEXT IS NULL OR connection_type = ?) AND state = 'WAIT_FOR_APPROVAL'
          AND (?::TEXT[] IS NULL OR id IN (SELECT unnest(?::TEXT[])))
          AND (?::TEXT IS NULL OR token_id = ?)
          AND (NOT ? OR deadline_at <= now())
        RETURNING {_SELECT}
    """, [state, reason, completing, connection_type, connection_type,
          proposal_ids, proposal_ids, token_id, token_id, only_due]).fetchall()
    return [dict(zip(_COLUMNS, row)) for row in rows]


def expire_due() -> tuple[list[tuple[str, str]], float | None]:
    """Expire overdue reviews and return their types and IDs and the next delay."""
    def expire(db):
        expired = transition_waiting(db, None, "EXPIRED", "DEADLINE", only_due=True)
        seconds, = db.execute("""
            SELECT epoch(MIN(deadline_at)::TIMESTAMPTZ - now())
            FROM duckdb_mcp.proposals
            WHERE state = 'WAIT_FOR_APPROVAL'
        """).fetchone()
        return [(proposal["connection_type"], proposal["id"]) for proposal in expired], seconds

    return catalog.transaction(expire)


def finish_claimed(
    db, connection_type: str, claimed_state: str, state: str, reason: str | None, *,
    proposal_id: str | None = None,
) -> bool:
    """Complete a claim without reopening it or reapplying the approval deadline."""
    rows = db.execute("""
        UPDATE duckdb_mcp.proposals
        SET state = ?, reason = ?, completed_at = now()
        WHERE connection_type = ? AND state = ? AND (?::TEXT IS NULL OR id = ?)
        RETURNING id
    """, [state, reason, connection_type, claimed_state, proposal_id, proposal_id]).fetchall()
    return bool(rows)


def completed_ids(connection_type: str, ids: list[str]) -> list[str]:
    def read(db):
        rows = db.execute("""
            SELECT id FROM duckdb_mcp.proposals
            WHERE connection_type = ? AND completed_at IS NOT NULL
              AND id IN (SELECT unnest(?::TEXT[]))
        """, [connection_type, ids]).fetchall()
        return [row[0] for row in rows]

    return catalog.transaction(read)

"""Shared proposal metadata and deadline-aware state changes."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock

from duckdb import DuckDBPyConnection

from duckdb_mcp import catalog

_COLUMNS = (
    "id", "connection_type", "token_id", "prod_involved", "state", "reason",
    "created_at", "deadline_at", "completed_at",
)
_SELECT = ", ".join(_COLUMNS)
DEFAULT_WAIT_SECONDS = 900
_invalidation_listeners: set[Callable[[str, str], None]] = set()
_invalidation_lock = Lock()


@contextmanager
def watch_invalidations(schedule_wakeup: Callable[[str, str], None]) -> Iterator[None]:
    """Register a thread-safe scheduler for committed review invalidations."""
    with _invalidation_lock:
        _invalidation_listeners.add(schedule_wakeup)
    try:
        yield
    finally:
        with _invalidation_lock:
            _invalidation_listeners.remove(schedule_wakeup)


def notify_invalidated(rows: list[dict] | None) -> None:
    """Schedule waiter wakeups after a token or connection change commits."""
    if rows:
        with _invalidation_lock:
            for row in rows:
                for schedule_wakeup in _invalidation_listeners:
                    schedule_wakeup(row["connection_type"], row["id"])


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


@dataclass(frozen=True)
class ProposalStore:
    """Persist shared proposal metadata and invoke the registered payload operations."""

    connection_type: str
    claim_state: str
    restart_state: str
    restart_reason: str
    read_payloads: Callable[[DuckDBPyConnection, list[str]], dict[str, dict]] | None = None
    write_payload: Callable[[DuckDBPyConnection, str, dict], None] | None = None
    finish_payload: Callable[[DuckDBPyConnection, str, str], None] | None = None
    include_token_in_summary: bool = False

    def create(
        self, db, proposal_id: str, token_id: str, prod_involved: bool, wait_seconds: float, payload: dict,
    ) -> dict:
        """Insert metadata and payload inside the submission transaction."""
        row = create(db, proposal_id, self.connection_type, token_id, prod_involved, wait_seconds)
        if self.write_payload is not None:
            self.write_payload(db, proposal_id, payload)
        return row

    def details(self, db, parents: list[dict]) -> list[dict]:
        if not parents:
            return []
        payloads = (
            self.read_payloads(db, [parent["id"] for parent in parents])
            if self.read_payloads is not None else {}
        )
        return [
            {
                **(payloads[parent["id"]] if self.read_payloads is not None else {}),
                **{key: value for key, value in parent.items() if key != "connection_type"},
                "token_id": parent["token_id"] or None,
            }
            for parent in parents
        ]

    def get(self, proposal_id: str) -> dict | None:
        def read(db):
            parent = get(db, proposal_id, self.connection_type)
            return self.details(db, [parent])[0] if parent is not None else None

        return catalog.transaction(read)

    def list_details(self) -> list[dict]:
        return catalog.transaction(lambda db: self.details(db, list_all(db, [self.connection_type])))

    def summaries(self, db, parents: list[dict]) -> list[dict]:
        summaries = self.details(db, parents)
        for summary in summaries:
            if not self.include_token_in_summary:
                del summary["token_id"]
            summary["kind"] = self.connection_type
        return summaries

    def transition(self, db, proposal_id: str, state: str, reason: str | None = None) -> dict | None:
        changed = transition_waiting(
            db, self.connection_type, state, reason, proposal_ids=[proposal_id],
            completing=state != self.claim_state,
        )
        return changed[0] if changed else None

    def decide(
        self, proposal_id: str, state: str, reason: str | None = None, *, include_payload: bool = False,
    ) -> tuple[dict | None, bool]:
        def write(db):
            changed = self.transition(db, proposal_id, state, reason)
            parent = changed if changed is not None else get(db, proposal_id, self.connection_type)
            if include_payload and parent is not None:
                parent = self.details(db, [parent])[0]
            return parent, changed is not None

        return catalog.transaction(write)

    def complete(self, proposal_id: str, state: str, reason: str | None = None) -> dict | None:
        def write(db):
            changed = finish_claimed(db, self.connection_type, self.claim_state, state, reason, proposal_id=proposal_id)
            if changed and self.finish_payload is not None:
                self.finish_payload(db, proposal_id, state)
            return get(db, proposal_id, self.connection_type)

        return catalog.transaction(write)

    def recover(self, db) -> None:
        transition_waiting(db, self.connection_type, "EXPIRED", "RESTART")
        finish_claimed(db, self.connection_type, self.claim_state, self.restart_state, self.restart_reason)


def list_summaries(db, stores: Mapping[str, ProposalStore]) -> list[dict]:
    by_type = {connection_type: [] for connection_type in stores}
    for parent in list_all(db, list(stores)):
        by_type[parent["connection_type"]].append(parent)
    entries = [
        entry for connection_type, store in stores.items()
        for entry in store.summaries(db, by_type[connection_type])
    ]
    return sorted(entries, key=lambda entry: entry["created_at"], reverse=True)

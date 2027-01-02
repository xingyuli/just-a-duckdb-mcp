"""Shared proposal metadata and deadline-aware state changes."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from typing import Literal

from duckdb import DuckDBPyConnection

from duckdb_mcp import catalog

_COLUMNS = (
    "id", "connection_type", "token_id", "prod_involved", "status", "outcome", "reason", "detail",
    "created_at", "deadline_at", "completed_at",
)
_SELECT = ", ".join(_COLUMNS)
DEFAULT_WAIT_SECONDS = 900
Outcome = Literal["SUCCEEDED", "NOT_APPLIED", "FAILED", "UNKNOWN"]
WaitingTransition = Literal["RUNNING", "FINISHED"]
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
            status TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',
            outcome TEXT,
            reason TEXT,
            detail TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            deadline_at TIMESTAMP NOT NULL,
            completed_at TIMESTAMP
        )
    """)

    if catalog._column_exists("proposals", "state", db=db):
        _upgrade_status(db)


def _upgrade_status(db) -> None:
    db.execute("ALTER TABLE duckdb_mcp.proposals RENAME COLUMN state TO status")
    db.execute("ALTER TABLE duckdb_mcp.proposals ADD COLUMN outcome TEXT")
    db.execute("ALTER TABLE duckdb_mcp.proposals ADD COLUMN detail TEXT")
    db.execute("""
        UPDATE duckdb_mcp.proposals
        SET status = CASE
                WHEN status = 'WAIT_FOR_APPROVAL' THEN status
                WHEN status IN ('EXECUTING', 'PUBLISHING') THEN 'RUNNING'
                ELSE 'FINISHED'
            END,
            outcome = CASE
                WHEN status IN ('WAIT_FOR_APPROVAL', 'EXECUTING', 'PUBLISHING') THEN NULL
                WHEN status IN ('APPROVED', 'PUBLISHED') THEN 'SUCCEEDED'
                WHEN status = 'OUTCOME_UNKNOWN' OR (
                    connection_type = 'database' AND status = 'FAILED'
                    AND reason = 'The service restarted while running the script. The SQL outcome is unknown.'
                ) THEN 'UNKNOWN'
                WHEN status IN ('EXPIRED', 'IGNORED', 'REJECTED', 'STALE') OR (
                    connection_type = 'nacos' AND status = 'FAILED'
                    AND reason IN ('TARGET_CHANGED', 'READ_ONLY', 'REVIEW_UNAVAILABLE', 'READ_FAILED',
                                   'PUBLISH_UNAVAILABLE', 'PUBLISH_NOT_SENT', 'PUBLISH_REJECTED')
                ) THEN 'NOT_APPLIED'
                ELSE 'FAILED'
            END,
            reason = CASE
                WHEN status IN ('REJECTED', 'IGNORED') THEN status
                WHEN connection_type = 'database' AND status = 'FAILED' THEN
                    CASE WHEN reason = 'The service restarted while running the script. The SQL outcome is unknown.'
                        THEN 'RESTART' ELSE 'SQL_FAILED' END
                WHEN status = 'EXPIRED' THEN COALESCE(reason, 'EXPIRED')
                ELSE reason
            END,
            detail = CASE WHEN connection_type = 'database' AND status IN ('REJECTED', 'FAILED') THEN reason END
    """)


def result(proposal: dict) -> dict:
    response = {"proposal_id": proposal["id"], "status": proposal["status"]}
    for key in ("outcome", "reason", "detail"):
        if proposal[key] is not None:
            response[key] = proposal[key]
    return response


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
    db, connection_type: str | None, status: WaitingTransition, reason: str | None = None, *,
    proposal_ids: list[str] | None = None, token_id: str | None = None,
    detail: str | None = None, only_due: bool = False,
) -> list[dict]:
    """Change only waiting rows, with the persisted deadline taking precedence."""
    finishing = status == "FINISHED"
    rows = db.execute(f"""
        UPDATE duckdb_mcp.proposals
        SET status = CASE WHEN deadline_at <= now() THEN 'FINISHED' ELSE ? END,
            outcome = CASE WHEN deadline_at <= now() OR ? THEN 'NOT_APPLIED' ELSE NULL END,
            reason = CASE WHEN deadline_at <= now() THEN 'DEADLINE' ELSE ? END,
            detail = CASE WHEN deadline_at <= now() THEN NULL ELSE ? END,
            completed_at = CASE WHEN deadline_at <= now() OR ? THEN now() ELSE NULL END
        WHERE (?::TEXT IS NULL OR connection_type = ?) AND status = 'WAIT_FOR_APPROVAL'
          AND (?::TEXT[] IS NULL OR id IN (SELECT unnest(?::TEXT[])))
          AND (?::TEXT IS NULL OR token_id = ?)
          AND (NOT ? OR deadline_at <= now())
        RETURNING {_SELECT}
    """, [status, finishing, reason, detail, finishing, connection_type, connection_type,
          proposal_ids, proposal_ids, token_id, token_id, only_due]).fetchall()
    return [dict(zip(_COLUMNS, row)) for row in rows]


def expire_due() -> tuple[list[tuple[str, str]], float | None]:
    """Expire overdue reviews and return their types and IDs and the next delay."""
    def expire(db):
        expired = transition_waiting(db, None, "FINISHED", "DEADLINE", only_due=True)
        seconds, = db.execute("""
            SELECT epoch(MIN(deadline_at)::TIMESTAMPTZ - now())
            FROM duckdb_mcp.proposals
            WHERE status = 'WAIT_FOR_APPROVAL'
        """).fetchone()
        return [(proposal["connection_type"], proposal["id"]) for proposal in expired], seconds

    return catalog.transaction(expire)


def finish_claimed(
    db, connection_type: str | None, outcome: Outcome, reason: str | None, *,
    proposal_id: str | None = None, detail: str | None = None,
) -> bool:
    """Finish a claim independently of its review deadline."""
    rows = db.execute("""
        UPDATE duckdb_mcp.proposals
        SET status = 'FINISHED', outcome = ?, reason = ?, detail = ?, completed_at = now()
        WHERE (?::TEXT IS NULL OR connection_type = ?) AND status = 'RUNNING' AND (?::TEXT IS NULL OR id = ?)
        RETURNING id
    """, [outcome, reason, detail, connection_type, connection_type, proposal_id, proposal_id]).fetchall()
    return bool(rows)


def recover(db) -> None:
    transition_waiting(db, None, "FINISHED", "RESTART")
    finish_claimed(db, None, "UNKNOWN", "RESTART")


@dataclass(frozen=True)
class ProposalStore:
    """Persist shared proposal metadata and invoke the registered payload operations."""

    connection_type: str
    read_payloads: Callable[[DuckDBPyConnection, list[str]], dict[str, dict]] | None = None
    write_payload: Callable[[DuckDBPyConnection, str, dict], None] | None = None
    finish_payload: Callable[[DuckDBPyConnection, str, Outcome], None] | None = None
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

    def transition(
        self, db, proposal_id: str, status: WaitingTransition, reason: str | None = None, *,
        detail: str | None = None,
    ) -> dict | None:
        changed = transition_waiting(
            db, self.connection_type, status, reason, proposal_ids=[proposal_id], detail=detail,
        )
        return changed[0] if changed else None

    def decide(
        self, proposal_id: str, status: WaitingTransition, reason: str | None = None, *,
        load_claim: Callable[[DuckDBPyConnection, dict], dict] | None = None, detail: str | None = None,
    ) -> tuple[dict | None, bool]:
        def write(db):
            parent = get(db, proposal_id, self.connection_type)
            if parent is None:
                return None, False
            token = parent["token_id"]
            if status == "RUNNING" and token and not catalog.token_is_active(db, token):
                changed = self.transition(db, proposal_id, "FINISHED", "TOKEN_REVOKED")
            else:
                changed = self.transition(db, proposal_id, status, reason, detail=detail)
            saved = changed if changed is not None else parent
            if load_claim is not None and changed is not None and saved["status"] == "RUNNING":
                saved = load_claim(db, self.details(db, [saved])[0])
            return saved, changed is not None

        return catalog.transaction(write)

    def complete(
        self, proposal_id: str, outcome: Outcome, reason: str | None = None, *, detail: str | None = None,
    ) -> dict | None:
        def write(db):
            changed = finish_claimed(db, self.connection_type, outcome, reason, proposal_id=proposal_id, detail=detail)
            if changed and self.finish_payload is not None:
                self.finish_payload(db, proposal_id, outcome)
            return get(db, proposal_id, self.connection_type)

        return catalog.transaction(write)


def list_summaries(db, stores: Mapping[str, ProposalStore]) -> list[dict]:
    by_type = {connection_type: [] for connection_type in stores}
    for parent in list_all(db, list(stores)):
        by_type[parent["connection_type"]].append(parent)
    entries = [
        entry for connection_type, store in stores.items()
        for entry in store.summaries(db, by_type[connection_type])
    ]
    return sorted(entries, key=lambda entry: entry["created_at"], reverse=True)

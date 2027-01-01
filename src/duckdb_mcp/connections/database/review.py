"""Wait for a database script decision and deliver its execution result."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals

from . import scripts
from .sql import execute_approved_script

_logger = logging.getLogger(__name__)


@dataclass
class PendingScript:
    event: asyncio.Event = field(default_factory=asyncio.Event)
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.get_running_loop)
    result: dict = field(default_factory=dict)
    completion_error: str | None = None


def _outcome(script: dict, result: dict) -> dict:
    state = script["state"]
    if state == "APPROVED" and result.get("rows") is not None:
        return {"state": state, "rows": result["rows"], "truncated": result.get("truncated", False)}
    if state == "REJECTED":
        return {"state": state, "reason": script["reason"]}
    if state == "FAILED":
        return {"state": state, "error": script["reason"]}
    return {"state": state}


class DatabaseApprovals:
    def __init__(self, execute_approved: Callable[[dict], dict] = execute_approved_script) -> None:
        self._execute_approved = execute_approved
        self._pending: dict[str, PendingScript] = {}
        self._deadlines_changed: asyncio.Event | None = None

    @asynccontextmanager
    async def watch_deadlines(self) -> AsyncIterator[None]:
        """Run one deadline worker for the lifetime of the application."""
        changed = asyncio.Event()
        self._deadlines_changed = changed
        async with asyncio.TaskGroup() as tasks:
            worker = tasks.create_task(self._expire_waiting_scripts(changed))
            try:
                yield
            finally:
                self._deadlines_changed = None
                worker.cancel()

    async def _expire_waiting_scripts(self, changed: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        while True:
            changed.clear()
            scan_started = loop.time()
            try:
                expired, delay = proposals.expire_due(scripts.CONNECTION_TYPE)
            except Exception:
                _logger.exception("Could not expire overdue database reviews")
                wake_at = loop.time() + 1
            else:
                for proposal_id in expired:
                    self._wake(proposal_id)
                wake_at = None if delay is None else scan_started + delay

            try:
                async with asyncio.timeout_at(wake_at):
                    await changed.wait()
            except TimeoutError:
                pass

    async def submit(
        self, connection_ids: list[str], sql: str, prod_involved: bool, token_id: str,
    ) -> dict:
        proposal_id = str(uuid.uuid4())
        pending = PendingScript()
        # Register before the row can be seen by a review or token revocation.
        self._pending[proposal_id] = pending
        try:
            try:
                scripts.create(connection_ids, sql, prod_involved, token_id, proposal_id=proposal_id)
            except catalog.CatalogError:
                return {"state": "EXPIRED"}

            if self._deadlines_changed is not None:
                self._deadlines_changed.set()
            await pending.event.wait()
            if pending.completion_error is not None:
                return {"state": "FAILED", "error": pending.completion_error}
            script = scripts.get(proposal_id)
            if script is None:
                return {"state": "FAILED", "error": "Script not found"}
            return _outcome(script, pending.result)
        except BaseException:
            scripts.decide(proposal_id, "EXPIRED", "CALL_CANCELLED")
            raise
        finally:
            self._pending.pop(proposal_id, None)

    def has_waiter(self, proposal_id: str) -> bool:
        return proposal_id in self._pending

    def approve(self, proposal_id: str) -> tuple[dict | None, bool]:
        script, changed = scripts.decide(proposal_id, "EXECUTING")
        if not changed:
            return script, False
        if script["state"] == "EXPIRED":
            self._wake(proposal_id)
            return _outcome(script, {}) | {"reason": script["reason"]}, True

        try:
            result = self._execute_approved(script)
            state, reason = "APPROVED", None
        except Exception as exc:
            result = {}
            state, reason = "FAILED", str(exc)

        pending = self._pending.get(proposal_id)
        if pending is not None:
            pending.result = result

        try:
            scripts.finish_execution(proposal_id, state, reason)
        except Exception:
            _logger.exception("Could not save the outcome of database script %s", proposal_id)
            error = "Could not save the script outcome. The SQL may have run."
            if pending is not None:
                pending.completion_error = error
            return {"state": "FAILED", "error": error}, True
        finally:
            self._wake(proposal_id)
        return _outcome({"state": state, "reason": reason}, result), True

    def decline(self, proposal_id: str, state: str, reason: str | None = None) -> tuple[dict | None, bool]:
        script, changed = scripts.decide(proposal_id, state, reason)
        if changed:
            self._wake(proposal_id)
            result = _outcome(script, {})
            if script["state"] == "EXPIRED":
                result["reason"] = script["reason"]
            return result, True
        return script, False

    def wake_completed(self) -> None:
        if self._pending:
            for proposal_id in proposals.completed_ids(scripts.CONNECTION_TYPE, list(self._pending)):
                self._wake(proposal_id)

    def _wake(self, proposal_id: str) -> None:
        pending = self._pending.get(proposal_id)
        if pending is not None:
            pending.loop.call_soon_threadsafe(pending.event.set)

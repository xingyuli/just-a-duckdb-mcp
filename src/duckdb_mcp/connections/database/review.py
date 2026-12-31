"""Wait for a database script decision and deliver its execution result."""

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from duckdb_mcp import catalog
from duckdb_mcp.catalog import proposals

from . import scripts
from .sql import execute_approved_script

_logger = logging.getLogger(__name__)


@dataclass
class PendingScript:
    event: threading.Event = field(default_factory=threading.Event)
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

            loop = asyncio.get_running_loop()
            if not await loop.run_in_executor(None, pending.event.wait, scripts.WAIT_SECONDS):
                script, _ = scripts.decide(proposal_id, "EXPIRED", "DEADLINE")
                if script is not None and script["state"] == "EXECUTING":
                    # A timely approval has claimed the script. The deadline no
                    # longer applies while its statements are running.
                    await loop.run_in_executor(None, pending.event.wait)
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
            pending.event.set()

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
            pending.event.set()

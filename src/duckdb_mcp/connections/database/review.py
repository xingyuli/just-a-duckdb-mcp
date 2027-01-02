"""Wait for a database script decision and deliver its execution result."""

import asyncio
import uuid
from collections.abc import Callable
from functools import partial

from duckdb_mcp import catalog
from duckdb_mcp.approval_execution import ApprovalExecution, ApprovalWaiter, ExecutionResult
from duckdb_mcp.catalog.proposals import result as proposal_result

from . import scripts
from .sql import ScriptNotApplied, ScriptOutcomeUnknown, execute_approved_script


class DatabaseApprovals:
    connection_type = scripts.CONNECTION_TYPE

    def __init__(
        self, execute_approved: Callable[[dict], dict] = execute_approved_script, *,
        deadline_changed: Callable[[], None] | None = None,
    ) -> None:
        self._execute_approved = execute_approved
        self._deadline_changed = deadline_changed
        self._pending: dict[str, ApprovalWaiter] = {}
        self._execution = ApprovalExecution(scripts.proposal_store, self.wake_waiter)
        self._execution_lock = asyncio.Lock()

    async def submit(
        self, connection_ids: list[str], sql: str, prod_involved: bool, token_id: str,
    ) -> dict:
        proposal_id = str(uuid.uuid4())
        pending = ApprovalWaiter()
        self._pending[proposal_id] = pending
        try:
            try:
                scripts.create(connection_ids, sql, prod_involved, token_id, proposal_id=proposal_id)
            except catalog.CatalogError:
                return {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "TOKEN_REVOKED"}

            if self._deadline_changed is not None:
                self._deadline_changed()
            try:
                await pending.event.wait()
            except asyncio.CancelledError:
                self.decline(proposal_id, "CALL_CANCELLED")
                raise
            if pending.error is not None:
                raise pending.error
            script = scripts.proposal_store.get(proposal_id)
            if script is None:
                raise RuntimeError("Approved script not found")
            return {**proposal_result(script), **pending.result}
        finally:
            self._pending.pop(proposal_id, None)

    def has_waiter(self, proposal_id: str) -> bool:
        return proposal_id in self._pending

    def approve(self, proposal_id: str) -> dict | None:
        script, changed = scripts.proposal_store.decide(proposal_id, "RUNNING", load_claim=scripts.execution_payload)
        if changed:
            if script["status"] == "RUNNING":
                self._execution.start(proposal_id, partial(self._run, script), self._pending.get(proposal_id))
            else:
                self.wake_waiter(proposal_id)
        return script

    async def _run(self, script: dict) -> ExecutionResult:
        async with self._execution_lock:
            try:
                result = await asyncio.to_thread(self._execute_approved, script)
            except ScriptNotApplied as exc:
                return ExecutionResult("NOT_APPLIED", "SQL_NOT_STARTED", str(exc))
            except ScriptOutcomeUnknown as exc:
                return ExecutionResult("UNKNOWN", "SQL_UNCONFIRMED", str(exc))
            except Exception as exc:
                return ExecutionResult("FAILED", "SQL_FAILED", str(exc))
        return ExecutionResult("SUCCEEDED", result=result)

    def decline(self, proposal_id: str, reason: str, detail: str | None = None) -> tuple[dict | None, bool]:
        script, changed = scripts.proposal_store.decide(proposal_id, "FINISHED", reason, detail=detail)
        if changed:
            self.wake_waiter(proposal_id)
        return script, changed

    def wake_waiter(self, proposal_id: str) -> None:
        pending = self._pending.get(proposal_id)
        if pending is not None:
            pending.loop.call_soon_threadsafe(pending.event.set)

    async def drain(self) -> None:
        await self._execution.drain()

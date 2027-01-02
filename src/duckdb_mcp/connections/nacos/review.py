"""In-process review content and waiters for Nacos proposals."""

import asyncio
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import unified_diff
from functools import partial

from duckdb_mcp.approval_execution import ApprovalExecution, ApprovalWaiter, ExecutionResult
from duckdb_mcp.catalog import proposals as shared_proposals

from . import client, proposals
from .baseline import Baseline

WAIT_SECONDS = shared_proposals.DEFAULT_WAIT_SECONDS
_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$")


@dataclass
class PendingReview(ApprovalWaiter):
    baseline: Baseline = field(repr=False)
    before: str = field(repr=False)
    after: str = field(repr=False)

    def diff(self) -> list[str]:
        return list(unified_diff(_LINE.findall(self.before), _LINE.findall(self.after)))[2:]


class NacosApprovals:
    """Share review content between MCP and the browser on the application event loop."""

    connection_type = proposals.CONNECTION_TYPE

    def __init__(self, *, deadline_changed: Callable[[], None] | None = None) -> None:
        self._deadline_changed = deadline_changed
        self._pending: dict[str, PendingReview] = {}
        self._execution = ApprovalExecution(proposals.proposal_store, self.wake_waiter)

    def open(
        self, baseline: Baseline, before: str, after: str, token_id: str
    ) -> tuple[str | None, str | None]:
        proposal_id = str(uuid.uuid4())
        self._pending[proposal_id] = PendingReview(baseline, before, after)
        opened = False
        try:
            reason = proposals.open_review(proposal_id, baseline, token_id=token_id, wait_seconds=WAIT_SECONDS)
            opened = reason is None
            if opened and self._deadline_changed is not None:
                self._deadline_changed()
            return (proposal_id if opened else None), reason
        finally:
            if not opened:
                self._pending.pop(proposal_id)

    async def wait(self, proposal_id: str) -> dict:
        pending = self._pending[proposal_id]
        try:
            await pending.event.wait()
        except asyncio.CancelledError:
            self.finish(proposal_id, "CALL_CANCELLED")
            raise

        if pending.error is not None:
            raise pending.error
        return shared_proposals.result(proposals.proposal_store.get(proposal_id))

    def detail(self, proposal: dict) -> dict:
        pending = self._pending.get(proposal["id"])
        if proposal["status"] == "WAIT_FOR_APPROVAL":
            proposal["publish_available"] = pending is not None
            if pending is not None:
                proposal["diff"] = pending.diff()
        return proposal

    def approve(self, proposal_id: str) -> dict | None:
        pending = self._pending.get(proposal_id)
        baseline = pending.baseline if pending is not None else None
        proposal, credentials = proposals.claim(proposal_id, baseline)
        if credentials is not None:
            assert pending is not None
            self._execution.start(proposal_id, partial(self._publish, credentials, pending), pending)
        elif proposal is not None and proposal["status"] == "FINISHED":
            self.wake_waiter(proposal_id)
        return proposal

    async def _publish(
        self, credentials: proposals.ClaimedCredentials, pending: PendingReview,
    ) -> ExecutionResult:
        outcome, reason = await client.publish_config(
            credentials.username, credentials.password_env, pending.baseline, pending.after,
        )
        return ExecutionResult(outcome, reason)

    async def drain(self) -> None:
        await self._execution.drain()

    def finish(self, proposal_id: str, reason: str) -> tuple[dict | None, bool]:
        proposal, changed = proposals.proposal_store.decide(proposal_id, "FINISHED", reason)
        if changed:
            self.wake_waiter(proposal_id)
        return proposal, changed

    def wake_waiter(self, proposal_id: str) -> None:
        pending = self._pending.pop(proposal_id, None)
        if pending is not None:
            pending.event.set()

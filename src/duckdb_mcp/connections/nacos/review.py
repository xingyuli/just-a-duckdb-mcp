"""In-process review content and waiters for Nacos proposals."""

import asyncio
import re
import uuid
from dataclasses import dataclass, field
from difflib import unified_diff

from duckdb_mcp.catalog import nacos_proposals

from .baseline import Baseline

WAIT_SECONDS = 900
_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$")


@dataclass
class PendingReview:
    baseline: Baseline = field(repr=False)
    before: str = field(repr=False)
    after: str = field(repr=False)
    event: asyncio.Event = field(default_factory=asyncio.Event)

    def diff(self) -> list[str]:
        return list(unified_diff(_LINE.findall(self.before), _LINE.findall(self.after)))[2:]


def outcome(proposal: dict) -> dict:
    result = {"proposal_id": proposal["id"], "state": proposal["state"]}
    if proposal["reason"] is not None:
        result["reason"] = proposal["reason"]
    return result


class NacosApprovals:
    """Share review content between MCP and the browser on the application event loop."""

    def __init__(self):
        self._pending: dict[str, PendingReview] = {}

    def open(
        self, baseline: Baseline, before: str, after: str, token_id: str
    ) -> tuple[str | None, str | None]:
        proposal_id = str(uuid.uuid4())
        self._pending[proposal_id] = PendingReview(baseline, before, after)
        opened = False
        try:
            reason = nacos_proposals.open_review(
                proposal_id, connection_id=baseline.connection_id,
                endpoint_revision=baseline.endpoint_revision, namespace_id=baseline.namespace_id,
                selection_id=baseline.selection_id, group=baseline.group, data_id=baseline.data_id,
                token_id=token_id, wait_seconds=WAIT_SECONDS,
            )
            opened = reason is None
            return (proposal_id if opened else None), reason
        finally:
            if not opened:
                self._pending.pop(proposal_id)

    async def wait(self, proposal_id: str) -> dict:
        event = self._pending[proposal_id].event
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                await event.wait()
        except TimeoutError:
            self.finish(proposal_id, "EXPIRED", "DEADLINE")
        finally:
            if proposal_id in self._pending:
                self.finish(proposal_id, "EXPIRED", "CALL_CANCELLED")

        proposal = nacos_proposals.get(proposal_id)
        return outcome(proposal)

    def detail(self, proposal_id: str) -> dict | None:
        proposal = nacos_proposals.get(proposal_id)
        pending = self._pending.get(proposal_id)
        if proposal is not None and proposal["state"] == "WAIT_FOR_APPROVAL" and pending:
            proposal["diff"] = pending.diff()
        return proposal

    def finish(
        self, proposal_id: str, state: str, reason: str | None = None
    ) -> dict | None:
        proposal = nacos_proposals.finish_waiting(proposal_id, state, reason)
        if proposal is not None:
            self._wake(proposal_id)
        return proposal

    def wake_completed(self) -> None:
        """Release reviews completed by a connection edit or token revocation."""
        if self._pending:
            for proposal_id in nacos_proposals.completed_ids(list(self._pending)):
                self._wake(proposal_id)

    def _wake(self, proposal_id: str) -> None:
        pending = self._pending.pop(proposal_id, None)
        if pending is not None:
            pending.event.set()

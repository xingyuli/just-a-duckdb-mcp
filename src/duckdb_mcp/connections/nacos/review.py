"""In-process review content and waiters for Nacos proposals."""

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass, field
from difflib import unified_diff

from duckdb_mcp.catalog import proposals as shared_proposals

from . import client, proposals
from .baseline import Baseline

WAIT_SECONDS = 900
_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$")
_logger = logging.getLogger(__name__)


@dataclass
class PendingReview:
    baseline: Baseline = field(repr=False)
    before: str = field(repr=False)
    after: str = field(repr=False)
    event: asyncio.Event = field(default_factory=asyncio.Event)
    unrecorded_outcome: dict | None = field(default=None, init=False)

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
        self._publishing: dict[str, asyncio.Task] = {}

    def open(
        self, baseline: Baseline, before: str, after: str, token_id: str
    ) -> tuple[str | None, str | None]:
        proposal_id = str(uuid.uuid4())
        self._pending[proposal_id] = PendingReview(baseline, before, after)
        opened = False
        try:
            reason = proposals.open_review(
                proposal_id, connection_id=baseline.connection_id, endpoint=baseline.endpoint,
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
        pending = self._pending[proposal_id]
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                await pending.event.wait()
        except TimeoutError:
            if self.finish(proposal_id, "EXPIRED", "DEADLINE") is None:
                proposal = proposals.get(proposal_id)
                if proposal["state"] == "PUBLISHING":
                    await pending.event.wait()
                else:
                    self._wake(proposal_id)
        finally:
            if proposal_id in self._pending:
                self.finish(proposal_id, "EXPIRED", "CALL_CANCELLED")

        proposal = pending.unrecorded_outcome or proposals.get(proposal_id)
        return outcome(proposal)

    def detail(self, proposal_id: str) -> dict | None:
        proposal = proposals.get(proposal_id)
        pending = self._pending.get(proposal_id)
        if proposal is not None and proposal["state"] == "WAIT_FOR_APPROVAL":
            proposal["publish_available"] = pending is not None
            if pending is not None:
                proposal["diff"] = pending.diff()
        return proposal

    async def approve(self, proposal_id: str) -> dict | None:
        pending = self._pending.get(proposal_id)
        baseline = pending.baseline if pending is not None else None
        proposal, credentials = proposals.claim(
            proposal_id,
            endpoint=baseline.endpoint if baseline is not None else None,
            endpoint_revision=baseline.endpoint_revision if baseline is not None else None,
            selection_id=baseline.selection_id if baseline is not None else None,
        )
        if proposal is None or proposal["state"] != "PUBLISHING":
            self._wake(proposal_id)
        if credentials is None:
            return proposal

        assert pending is not None
        task = asyncio.create_task(self._publish(proposal_id, credentials, pending))
        self._publishing[proposal_id] = task
        return await asyncio.shield(task)

    async def _publish(
        self, proposal_id: str, credentials: proposals.ClaimedCredentials, pending: PendingReview,
    ) -> dict | None:
        try:
            try:
                state, reason = await client.publish_config(
                    credentials.username, credentials.password_env,
                    pending.baseline, pending.after,
                )
            except asyncio.CancelledError:
                self._record_publish(proposal_id, pending, "OUTCOME_UNKNOWN", "RESTART")
                raise
            except Exception:
                _logger.error("Could not confirm the publish for Nacos proposal %s", proposal_id)
                state, reason = "OUTCOME_UNKNOWN", "PUBLISH_UNCONFIRMED"
            return self._record_publish(proposal_id, pending, state, reason)
        finally:
            self._wake(proposal_id)
            self._publishing.pop(proposal_id)

    def _record_publish(
        self, proposal_id: str, pending: PendingReview, state: str, reason: str | None,
    ) -> dict | None:
        try:
            return proposals.finish_publishing(proposal_id, state, reason)
        except Exception:
            _logger.error("Could not save the outcome of Nacos proposal %s", proposal_id)
            pending.unrecorded_outcome = {
                "id": proposal_id, "state": "OUTCOME_UNKNOWN", "reason": "PUBLISH_UNCONFIRMED",
            }
            return pending.unrecorded_outcome

    async def drain(self) -> None:
        """Allow bounded publish attempts to finish during application shutdown."""
        await asyncio.gather(*self._publishing.values(), return_exceptions=True)

    def finish(
        self, proposal_id: str, state: str, reason: str | None = None
    ) -> dict | None:
        proposal = proposals.finish_waiting(proposal_id, state, reason)
        if proposal is not None:
            self._wake(proposal_id)
        return proposal

    def wake_completed(self) -> None:
        """Release reviews completed by a connection edit or token revocation."""
        if self._pending:
            for proposal_id in shared_proposals.completed_ids(proposals.CONNECTION_TYPE, list(self._pending)):
                self._wake(proposal_id)

    def _wake(self, proposal_id: str) -> None:
        pending = self._pending.pop(proposal_id, None)
        if pending is not None:
            pending.event.set()

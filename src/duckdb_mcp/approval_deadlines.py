"""Run one deadline worker for the service's shared approval queue."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager

from duckdb_mcp.catalog import proposals

_logger = logging.getLogger(__name__)


class ApprovalDeadlines:
    def __init__(self) -> None:
        self._changed: asyncio.Event | None = None

    def notify(self) -> None:
        """Recheck the next deadline after a new proposal commits."""
        if self._changed is not None:
            self._changed.set()

    @asynccontextmanager
    async def watch(self, wake_by_type: Mapping[str, Callable[[str], None]]) -> AsyncIterator[None]:
        changed = asyncio.Event()
        self._changed = changed
        async with asyncio.TaskGroup() as tasks:
            worker = tasks.create_task(self._expire_waiting(changed, wake_by_type))
            try:
                yield
            finally:
                self._changed = None
                worker.cancel()

    async def _expire_waiting(
        self, changed: asyncio.Event, wake_by_type: Mapping[str, Callable[[str], None]],
    ) -> None:
        loop = asyncio.get_running_loop()
        while True:
            changed.clear()
            scan_started = loop.time()
            try:
                expired, delay = proposals.expire_due()
            except Exception:
                _logger.exception("Could not expire overdue approvals")
                wake_at = loop.time() + 1
            else:
                for connection_type, proposal_id in expired:
                    wake_waiter = wake_by_type.get(connection_type)
                    if wake_waiter is not None:
                        wake_waiter(proposal_id)
                wake_at = None if delay is None else scan_started + delay

            try:
                async with asyncio.timeout_at(wake_at):
                    await changed.wait()
            except TimeoutError:
                pass

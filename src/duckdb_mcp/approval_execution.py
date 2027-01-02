"""Own approved attempts and persist their outcomes before releasing callers."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from duckdb_mcp.catalog.proposals import Outcome, ProposalStore

_logger = logging.getLogger(__name__)


class OutcomeStorageError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Could not save the proposal outcome. Check upstream to verify what changed.")


@dataclass
class ApprovalWaiter:
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.get_running_loop, init=False)
    event: asyncio.Event = field(default_factory=asyncio.Event, init=False)
    result: dict = field(default_factory=dict, init=False)
    error: OutcomeStorageError | None = field(default=None, init=False)


@dataclass(frozen=True)
class ExecutionResult:
    outcome: Outcome
    reason: str | None = None
    detail: str | None = None
    result: dict = field(default_factory=dict)


class ApprovalExecution:
    def __init__(self, store: ProposalStore, wake_waiter: Callable[[str], None]) -> None:
        self._store = store
        self._wake_waiter = wake_waiter
        self._tasks: set[asyncio.Task] = set()

    def start(
        self, proposal_id: str, execute: Callable[[], Awaitable[ExecutionResult]],
        waiter: ApprovalWaiter | None,
    ) -> None:
        task = asyncio.create_task(self._run(proposal_id, execute, waiter))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _run(
        self, proposal_id: str, execute: Callable[[], Awaitable[ExecutionResult]],
        waiter: ApprovalWaiter | None,
    ) -> None:
        try:
            try:
                result = await execute()
            except Exception:
                _logger.error("Could not confirm execution of proposal %s", proposal_id)
                result = ExecutionResult("UNKNOWN", "EXECUTION_UNCONFIRMED")

            try:
                self._save(proposal_id, result)
            except Exception:
                await asyncio.sleep(0.1)
                self._save(proposal_id, result)

            if waiter is not None:
                waiter.result = result.result
        except asyncio.CancelledError:
            if waiter is not None:
                waiter.error = OutcomeStorageError()
            raise
        except Exception:
            _logger.error("Could not save the outcome of proposal %s", proposal_id)
            if waiter is not None:
                waiter.error = OutcomeStorageError()
        finally:
            self._wake_waiter(proposal_id)

    def _save(self, proposal_id: str, result: ExecutionResult) -> None:
        saved = self._store.complete(proposal_id, result.outcome, result.reason, detail=result.detail)
        if saved is None or saved["status"] != "FINISHED":
            raise OutcomeStorageError()

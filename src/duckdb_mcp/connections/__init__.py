"""Registration for the app's in-process connection packages."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from duckdb import DuckDBPyConnection
from pydantic import BaseModel

from duckdb_mcp.catalog.connections import ConnectionStore
from duckdb_mcp.catalog.proposals import ProposalStore

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

ApprovalAction = Literal["approve", "reject", "ignore"]


class ConnectionOperationError(Exception):
    """A connection operation failed with a message safe to return to the browser."""

    def __init__(self, detail: str, status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


@dataclass(frozen=True)
class DraftOperation:
    request: type[BaseModel]
    run: Callable[..., Awaitable[dict | list[dict]]]


@dataclass(frozen=True)
class ConnectionModule:
    """Bind one type's catalog, browser, MCP, and approval lifecycle handlers.

    Catalog hooks run inside the shared startup transaction. The browser request
    models use the module's connection type to distinguish its payloads.
    """

    connection_store: ConnectionStore
    proposal_store: ProposalStore
    ensure_tables: Callable[[DuckDBPyConnection], None]
    create_request: type[BaseModel]
    update_request: type[BaseModel]
    prepare_settings: Callable[[BaseModel, dict | None], Awaitable[dict]]
    approval_detail: Callable[[dict], dict]
    decide_approval: Callable[[str, ApprovalAction, str | None], Awaitable[dict]]
    describe_resources: Callable[[dict], dict]
    register_tools: Callable[[MCPServer], None]
    wake_completed: Callable[[], None]
    wake_waiter: Callable[[str], None]
    browser_view: Callable[[dict], dict] | None = None
    test_draft: DraftOperation | None = None
    discover_draft_resources: DraftOperation | None = None
    drain: Callable[[], Awaitable[None]] | None = None

    def __post_init__(self) -> None:
        if self.proposal_store.connection_type != self.connection_type:
            raise ValueError("The connection and proposal stores must belong to the same connection type.")

    @property
    def connection_type(self) -> str:
        return self.connection_store.connection_type

    def browser_connection(self, saved: dict) -> dict:
        return self.browser_view(saved) if self.browser_view is not None else saved


def built_in_modules(deadline_changed: Callable[[], None] | None = None) -> tuple[ConnectionModule, ...]:
    from . import database, nacos

    return (database.register(deadline_changed), nacos.register(deadline_changed))

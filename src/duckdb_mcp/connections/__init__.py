"""Registration for the app's in-process connection packages."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from duckdb import DuckDBPyConnection
from pydantic import BaseModel

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

ConnectionProjection = Callable[[DuckDBPyConnection, dict], dict | None]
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

    connection_type: str
    ensure_tables: Callable[[DuckDBPyConnection], None]
    recover_approvals: Callable[[DuckDBPyConnection], None]
    create_request: type[BaseModel]
    update_request: type[BaseModel]
    create_connection: Callable[..., Awaitable[dict]]
    update_connection: Callable[..., Awaitable[dict | None]]
    delete_connection: Callable[[str], bool]
    browser_connection: ConnectionProjection
    summarize_approvals: Callable[[DuckDBPyConnection, list[dict]], list[dict]]
    approval_detail: Callable[[str], dict | None]
    decide_approval: Callable[[str, ApprovalAction, str | None], Awaitable[dict]]
    describe_resources: ConnectionProjection
    register_tools: Callable[[MCPServer], None]
    wake_completed: Callable[[], None]
    wake_waiter: Callable[[str], None]
    test_draft: DraftOperation | None = None
    discover_draft_resources: DraftOperation | None = None
    drain: Callable[[], Awaitable[None]] | None = None


def built_in_modules(deadline_changed: Callable[[], None] | None = None) -> tuple[ConnectionModule, ...]:
    from . import database, nacos

    return (database.register(deadline_changed), nacos.register(deadline_changed))

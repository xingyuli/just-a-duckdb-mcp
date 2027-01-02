"""Database connection package for the MySQL backend."""

from collections.abc import Callable
from functools import partial

from .. import ConnectionModule, DraftOperation
from . import api, scripts, settings
from .review import DatabaseApprovals


def _ensure_tables(db) -> None:
    settings.ensure_settings_table(db)
    scripts.ensure_tables(db)


def register(
    deadline_changed: Callable[[], None] | None = None, *, approvals: DatabaseApprovals | None = None,
) -> ConnectionModule:
    if approvals is None:
        approvals = DatabaseApprovals(deadline_changed=deadline_changed)

    def register_tools(server) -> None:
        from . import mcp_tools

        mcp_tools.register_tools(server, approvals)

    return ConnectionModule(
        connection_type=scripts.CONNECTION_TYPE,
        ensure_tables=_ensure_tables,
        recover_approvals=scripts.recover,
        create_request=settings.CreateConnectionRequest,
        update_request=settings.UpdateConnectionRequest,
        create_connection=api.create_connection,
        update_connection=api.update_connection,
        delete_connection=settings.delete_connection,
        browser_connection=settings.browser_connection,
        summarize_approvals=scripts.summaries,
        approval_detail=partial(api.approval_detail, approvals=approvals),
        decide_approval=partial(api.decide_approval, approvals=approvals),
        describe_resources=settings.describe_resources,
        register_tools=register_tools,
        wake_completed=approvals.wake_completed,
        wake_waiter=approvals.wake_waiter,
        test_draft=DraftOperation(settings.CreateConnectionRequest, api.test_connection),
    )

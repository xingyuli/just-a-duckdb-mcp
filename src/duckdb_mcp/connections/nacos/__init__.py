"""Nacos connection package."""

from collections.abc import Callable
from functools import partial

from .. import ConnectionModule, DraftOperation
from . import api, proposals, settings
from .review import NacosApprovals


def _ensure_tables(db) -> None:
    settings.ensure_settings_tables(db)
    proposals.ensure_tables(db)


def register(deadline_changed: Callable[[], None] | None = None) -> ConnectionModule:
    approvals = NacosApprovals(deadline_changed=deadline_changed)

    def register_tools(server) -> None:
        from . import mcp_tools
        from .baseline import BaselineCodec

        mcp_tools.register_tools(server, BaselineCodec(), approvals)

    return ConnectionModule(
        connection_type=proposals.CONNECTION_TYPE,
        ensure_tables=_ensure_tables,
        recover_approvals=proposals.recover,
        create_request=settings.CreateNacosConnectionRequest,
        update_request=settings.UpdateNacosConnectionRequest,
        create_connection=api.create_connection,
        update_connection=api.update_connection,
        delete_connection=settings.delete_connection,
        browser_connection=settings.browser_connection,
        summarize_approvals=proposals.summaries,
        approval_detail=partial(api.approval_detail, approvals=approvals),
        decide_approval=partial(api.decide_approval, approvals=approvals),
        describe_resources=settings.describe_resources,
        register_tools=register_tools,
        wake_completed=approvals.wake_completed,
        wake_waiter=approvals.wake_waiter,
        test_draft=DraftOperation(settings.DraftNacosConnectionRequest, settings.test_connection),
        discover_draft_resources=DraftOperation(settings.DraftNacosConnectionRequest, settings.discover_namespaces),
        drain=approvals.drain,
    )

"""Read and propose changes to existing configs on saved Nacos connections."""

from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from duckdb_mcp import catalog
from duckdb_mcp.approval_execution import OutcomeStorageError
from duckdb_mcp.tools import require_token

from . import client, settings
from .baseline import Baseline, BaselineCodec
from .review import NacosApprovals

NacosConnectionID = Annotated[
    str,
    Field(min_length=1, description="One saved Nacos connection ID from list_connections."),
]


class NacosReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    namespace_id: str = Field(
        min_length=1,
        description="The exact allowed namespace ID from list_connections. Specify public explicitly.",
    )
    group: str = Field(
        min_length=1,
        description="The exact Nacos group name. Specify DEFAULT_GROUP explicitly.",
    )
    data_id: str = Field(min_length=1, description="The exact Nacos config data ID.")


class NacosChangeRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"additionalProperties": False})

    baseline: str = Field(description="The opaque baseline returned by nacos_read_config.")
    content: str = Field(description="The complete replacement content, including formatting.")

    @model_validator(mode="before")
    @classmethod
    def check_request(cls, value):
        if isinstance(value, dict):
            if value.keys() - cls.model_fields.keys():
                raise ValueError("Only baseline and content are accepted.")
            # Advertise the required baseline while reporting omission as STALE.
            if value.get("baseline") is None:
                return {**value, "baseline": ""}
        return value

    @field_validator("content")
    @classmethod
    def check_text(cls, content: str) -> str:
        try:
            content.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("The replacement must be valid UTF-8 text.") from None
        return content


def _selection_id(connection: dict, namespace_id: str) -> str | None:
    for selection in connection["allowed_namespaces"]:
        if selection["namespace_id"] == namespace_id:
            return selection["selection_id"]
    return None


def _matches_binding(connection: dict | None, baseline: Baseline) -> bool:
    return (
        connection is not None
        and connection["endpoint"] == baseline.endpoint
        and connection["endpoint_revision"] == baseline.endpoint_revision
        and _selection_id(connection, baseline.namespace_id) == baseline.selection_id
    )


async def read_config(
    connection_id: str, request: NacosReadRequest, baselines: BaselineCodec
) -> dict:
    connection = settings.connection_store.get(connection_id)
    if connection is None:
        if _is_other_connection_type(connection_id):
            raise client.NacosError("The connection is not a Nacos connection.")
        raise client.NacosError("Connection not found.", 404)
    if not connection["endpoint"]:
        raise client.NacosError("The Nacos endpoint is unavailable.", 404)
    selection_id = _selection_id(connection, request.namespace_id)
    if selection_id is None:
        raise client.NacosError("The namespace is outside the connection's allowed selection.")
    record = await client.read_config(
        connection["endpoint"], connection["username"], connection["password_env"],
        request.namespace_id, request.group, request.data_id,
    )

    baseline = Baseline(
        connection_id=connection_id,
        endpoint=connection["endpoint"],
        endpoint_revision=connection["endpoint_revision"],
        selection_id=selection_id,
        namespace_id=request.namespace_id,
        group=request.group,
        data_id=request.data_id,
        record_id=record.record_id,
        content_digest=record.content_digest,
    )
    if not _matches_binding(settings.connection_store.get(connection_id), baseline):
        raise client.NacosError("The Nacos connection or namespace selection changed during the read.")
    return {"content": record.content, "baseline": baselines.issue(baseline)}


def _is_other_connection_type(connection_id: str) -> bool:
    connection = catalog.get_connection_by_id(connection_id)
    return connection is not None and connection["connection_type"] != "nacos"


async def _open_proposal(
    connection_id: str, request: NacosChangeRequest, ctx: Context,
    baselines: BaselineCodec, approvals: NacosApprovals,
) -> str | dict:
    try:
        require_token(ctx)
    except ValueError:
        raise ToolError("Invalid or revoked token") from None

    stale = {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "BASELINE_MISMATCH"}
    if not request.baseline.isascii():
        return stale
    try:
        baseline = baselines.resolve(request.baseline)
    except client.NacosError:
        return stale
    connection = settings.connection_store.get(connection_id)
    if connection is None and _is_other_connection_type(connection_id):
        raise ToolError("The connection is not a Nacos connection.")
    if baseline.connection_id != connection_id or not _matches_binding(connection, baseline):
        return stale
    if connection["readonly"]:
        return {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "READ_ONLY"}

    record = None
    read_failure = {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "READ_FAILED"}
    try:
        record = await client.read_config(
            connection["endpoint"], connection["username"], connection["password_env"],
            baseline.namespace_id, baseline.group, baseline.data_id,
            for_publish=True,
        )
    except client.ConfigMissing:
        read_failure = {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "CONFIG_MISSING"}
    except client.PublishUnavailable as exc:
        read_failure = {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "PUBLISH_UNAVAILABLE", "message": str(exc)}
    except client.NacosError:
        pass

    try:
        token_id = require_token(ctx)
    except ValueError:
        return {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "TOKEN_REVOKED"}
    current = settings.connection_store.get(connection_id)
    if not _matches_binding(current, baseline):
        return stale
    if current["readonly"]:
        return {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "TARGET_CHANGED"}
    if record is None:
        return read_failure
    if (record.record_id, record.content_digest) != (baseline.record_id, baseline.content_digest):
        return stale
    if record.publish_problem is not None:
        return {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": "PUBLISH_UNAVAILABLE", "message": record.publish_problem}

    proposal_id, reason = approvals.open(baseline, record.content, request.content, token_id)
    if proposal_id is None:
        return {"status": "FINISHED", "outcome": "NOT_APPLIED", "reason": reason}
    return proposal_id


def register_tools(server: MCPServer, baselines: BaselineCodec, approvals: NacosApprovals) -> None:
    @server.tool(structured_output=True)
    async def nacos_read_config(
        connection_id: NacosConnectionID, request: NacosReadRequest, ctx: Context
    ) -> dict:
        """Read one existing Nacos config immediately and return its complete content and opaque baseline."""
        require_token(ctx)
        try:
            return await read_config(connection_id, request, baselines)
        except client.NacosError as exc:
            raise ToolError(str(exc)) from None

    @server.tool(structured_output=True)
    async def nacos_propose_config_change(
        connection_id: NacosConnectionID, request: NacosChangeRequest, ctx: Context,
    ) -> dict:
        """Propose the complete replacement of one existing Nacos config and wait for the recorded approval and publish outcome."""
        try:
            started = await _open_proposal(connection_id, request, ctx, baselines, approvals)
            if isinstance(started, dict):
                return started
            return await approvals.wait(started)
        except OutcomeStorageError as exc:
            raise ToolError(str(exc)) from None
        except ToolError:
            raise
        except Exception:
            raise ToolError("Could not process the Nacos change proposal.") from None

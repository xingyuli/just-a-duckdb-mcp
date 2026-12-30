"""Nacos connection package and its registered MCP read operation."""

from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from duckdb_mcp import catalog
from duckdb_mcp.tools import require_token

from . import client
from .baseline import Baseline, BaselineCodec
from .settings import describe_resources as describe_resources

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


def _selection_id(connection: dict, namespace_id: str) -> str | None:
    for selection in connection["allowed_namespaces"]:
        if selection["namespace_id"] == namespace_id:
            return selection["selection_id"]
    return None


async def read_config(
    connection_id: str, request: NacosReadRequest, baselines: BaselineCodec
) -> dict:
    connection = catalog.get_connection_by_id(connection_id)
    if connection is None:
        raise client.NacosError("Connection not found.", 404)
    if catalog.connection_type(connection) != "nacos":
        raise client.NacosError("The connection is not a Nacos connection.")
    if not connection["endpoint"]:
        raise client.NacosError("The Nacos endpoint is unavailable.", 404)
    selection_id = _selection_id(connection, request.namespace_id)
    if selection_id is None:
        raise client.NacosError("The namespace is outside the connection's allowed selection.")
    record = await client.read_config(
        connection["endpoint"], connection["username"], connection["password_env"],
        request.namespace_id, request.group, request.data_id,
    )

    current = catalog.get_connection_by_id(connection_id)
    if (
        current is None
        or catalog.connection_type(current) != "nacos"
        or current["endpoint"] != connection["endpoint"]
        or current["endpoint_revision"] != connection["endpoint_revision"]
        or _selection_id(current, request.namespace_id) != selection_id
    ):
        raise client.NacosError("The Nacos connection or namespace selection changed during the read.")

    baseline = baselines.issue(Baseline(
        connection_id=connection_id,
        endpoint=connection["endpoint"],
        endpoint_revision=connection["endpoint_revision"],
        selection_id=selection_id,
        namespace_id=request.namespace_id,
        group=request.group,
        data_id=request.data_id,
        record_id=record.record_id,
        content_digest=record.content_digest,
    ))
    return {"content": record.content, "baseline": baseline}


def register_tools(server: MCPServer, baselines: BaselineCodec) -> None:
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

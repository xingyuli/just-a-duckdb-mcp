# MCP uses Streamable HTTP sessions and SSE

The mounted MCP SDK uses its stateful Streamable HTTP defaults. A client initializes at `/mcp`, reuses the returned `Mcp-Session-Id`, and receives tool-call results as JSON-RPC messages in server-sent events. The client keeps the `database_propose_change` call open while a person reviews the script.

The SDK session manages transport. SQL helpers open and close their own in-memory DuckDB for each run, and approval state lives in the catalog and the process's wait registry. This replaces the original stateless JSON response design.

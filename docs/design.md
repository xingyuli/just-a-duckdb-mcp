# DuckDB MCP design

[The README](../README.md) covers setup and the live read and write workflows. The [glossary](../GLOSSARY.md) defines the names used here.

This page describes the running implementation. See [accepted feature requests](specs/README.md) for the initial agreements behind new features and integrations.

## Modules and interfaces

| Code | Responsibility |
| --- | --- |
| [`app.py`](../src/duckdb_mcp/app.py) | Opens the catalog and creates the in-memory browser sessions and approval registries. Serves the Vite build, the JSON routes under `/api`, and the MCP SDK's Streamable HTTP app on `/mcp` in a single process. |
| [`catalog`](../src/duckdb_mcp/catalog/__init__.py) | Owns the long-lived DuckDB connection to the catalog file. Stores saved connections, projects, token hashes and metadata, and script records. |
| [`run`](../src/duckdb_mcp/run/__init__.py) | Opens a fresh in-memory DuckDB for each run. It reads connection passwords from the service environment, attaches the allowed MySQL databases using temporary secrets, runs the SQL, and closes DuckDB. |
| [`tools`](../src/duckdb_mcp/tools/__init__.py) | MCP adapter for `list_connections`, `query`, and `execute`. It validates the bearer header on each tool call. It checks SQL and connection IDs and dispatches a read or stores a write script for approval. |
| [`api`](../src/duckdb_mcp/api/__init__.py) | JSON adapter for the browser. It checks the login cookie, manages connections and tokens, and handles script decisions. The approve route reloads the saved connections by ID before running the stored SQL. |
| [`frontend`](../frontend/src/App.vue) | Vue Router and Naive UI render Connections, Tokens, Scripts, and Routes after sign-in. The frontend loads state from `/api` and uses the same origin as the service in the production build. |

The MCP SDK establishes a transport session and sends tool results using server-sent events. Each SQL run gets its own short-lived DuckDB. See [FastAPI host](adr/0013-fastapi-hosts-the-api-and-mounts-mcp.md) and [MCP transport](adr/0016-stateless-mcp-posts.md).

The browser's httpOnly cookie identifies an in-memory login session. MCP tool calls use a bearer token created in **Tokens**. The catalog stores its hash, and revoking a token expires its pending scripts. See [browser and MCP routes](adr/0022-cookie-routes-for-the-pages.md) and [login sessions](adr/0024-ui-cookie-is-an-in-memory-id.md).

## Write script lifecycle

```mermaid
stateDiagram-v2
    [*] --> WAIT_FOR_APPROVAL: execute accepts script
    WAIT_FOR_APPROVAL --> APPROVED: approve and SQL succeeds
    WAIT_FOR_APPROVAL --> FAILED: approve and execution fails
    WAIT_FOR_APPROVAL --> REJECTED: reject with reason
    WAIT_FOR_APPROVAL --> IGNORED: ignore with call open
    WAIT_FOR_APPROVAL --> EXPIRED: timeout, call ends, token revoked, or restart
```

`execute` records the submitted SQL, connection IDs, token ID, and whether any selected connection was marked production. The call waits up to 900 seconds on a per-script `threading.Event`. The Web UI can accept a decision while the call waits. The catalog keeps the outcome, and the in-memory result registry hands the last statement's rows back to the waiting tool call when available. See [catalog locking](adr/0015-catalog-lock-and-approval-event.md) and the [wait registry](adr/0020-wait-registry-is-created-in-app.md).

On the Scripts page, **Review** opens the pending script's full, wrapped SQL in a scrollable dialog. The dialog shows the state and the production flag recorded at submission. **Approve and run**, **Reject**, and **Ignore** call the existing decision routes. Completed scripts open in **View details**, which shows the recorded SQL, outcome, and reason when present. See [ScriptsView.vue](../frontend/src/views/ScriptsView.vue).

The approve route runs the submitted statements in order using the current saved connection settings. The service adds no transaction wrapper, so a failure can leave earlier statements applied. Confirm successful writes by reading the affected rows through a separate `query`. See [approved script execution](adr/0008-approved-script-runs-as-written.md).

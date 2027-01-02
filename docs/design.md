# DuckDB MCP design

[The README](../README.md) covers setup and the live read and write workflows. The [glossary](../GLOSSARY.md) defines the names used here.

This page describes the running implementation. See [accepted feature requests](specs/README.md) for the initial agreements behind new features and integrations.

## Modules and interfaces

| Code | Responsibility |
| --- | --- |
| [`app.py`](../src/duckdb_mcp/app.py) | Opens the catalog and creates the in-memory browser sessions and approval registries. Serves the Vite build, the JSON routes under `/api`, and the MCP SDK's Streamable HTTP app on `/mcp` in a single process. |
| [`catalog`](../src/duckdb_mcp/catalog/__init__.py) | Owns the long-lived DuckDB connection, shared connection and proposal metadata, projects, and tokens. |
| [`connections.database`](../src/duckdb_mcp/connections/database/__init__.py) | Owns MySQL connection settings, script SQL, and the connections named by each script. Registers `database_read`, `database_propose_change`, and its operations for the shared browser API. Reads and approved scripts run through short-lived DuckDB connections. |
| [`connections.nacos`](../src/duckdb_mcp/connections/nacos/__init__.py) | Owns Nacos connection settings, namespace selections, and approval targets. Defines `nacos_read_config` and `nacos_propose_config_change`, issues baselines for exact reads, and publishes approved changes. |
| [`tools`](../src/duckdb_mcp/tools/__init__.py) | Shared MCP adapter for bearer authentication and tool discovery. It lists saved connections with the public resource scope supplied by each registered connection package. |
| [`api`](../src/duckdb_mcp/api/__init__.py) | JSON adapter for the browser. It checks the login cookie, owns the shared Connections and Approvals routes, and dispatches type-specific operations through registration. |
| [`frontend`](../frontend/src/App.vue) | Vue Router and Naive UI render Connections, Projects, Tokens, Approvals, and Routes after sign-in. Approvals is `/approvals`. The frontend loads state from `/api` and uses the same origin as the service in the production build. |

This package table supersedes the run module in [ADR 0010](adr/0010-run-module-and-catalog-module.md) and the four-package tool split in [ADR 0012](adr/0012-four-packages.md). `connections.database` owns the short-lived DuckDB, temporary secrets, MySQL attachments, SQL execution, capped results, and the write-script approval wait. It registers `database_read` and `database_propose_change`. Those tools replace `query` and `execute`, which are no longer registered. The shared tools adapter keeps bearer checks and connection discovery.

The MCP SDK establishes a transport session and sends tool results using server-sent events. Each SQL run gets its own short-lived DuckDB. See [FastAPI host](adr/0013-fastapi-hosts-the-api-and-mounts-mcp.md) and [MCP transport](adr/0016-stateless-mcp-posts.md).

The browser's httpOnly cookie identifies an in-memory login session. MCP tool calls use a bearer token created in **Tokens**. The catalog stores its hash, and revoking a token expires its waiting proposals. See [browser and MCP routes](adr/0022-cookie-routes-for-the-pages.md) and [login sessions](adr/0024-ui-cookie-is-an-in-memory-id.md).

## Saved connections

The catalog stores each connection's ID, name, connection type, username, credential environment variable, flags, and creation time in `connections`. The database module stores the engine, host, port, allowed databases, and default schema in `database_connections`. The Nacos module stores the Console endpoint and endpoint revision in `nacos_connections` and the selections in `nacos_namespace_selections`. See [connection type modules](adr/0030-connection-type-modules.md).

The catalog connection store checks the saved type, reads and combines the parent and extension, and owns the create, update, and delete transactions. Each type registers its settings reader, writer, and cleanup. The browser prepares and validates the type-specific draft before saving, and the catalog compares the saved snapshot before applying an edit. The browser and MCP each render their own view of the loaded connection.

Startup creates the shared tables for a new catalog and uses each registered module to set up its extension tables and recover approvals. Catalogs with the older layout require the [one-time upgrade](adr/0030-connection-type-modules.md#catalog-cutover) before startup.

## Nacos connection reads

The Nacos package uses one configured Console URL and resolves a password environment variable in the service process. The browser discovers namespaces from the draft settings. Saving resolves selected IDs to current names and retains the saved label for any previously selected ID that has disappeared from the same endpoint. The picker marks those rows unavailable. The integration uses the v3 namespace list and config detail routes. [Nacos Console API](https://nacos.io/en/docs/v3.0/manual/admin/console-api/)

A saved endpoint or credential setting change makes a new endpoint revision. A selection keeps its identity through a name refresh and gets a new identity if removed and added again. The Nacos package checks the target's selection before contacting the server and checks the endpoint revision and selection again after the read.

The exact read returns the complete Nacos content and an authenticated, encrypted baseline with the target, endpoint, endpoint revision, selection identity, and Nacos record ID and digest. The service generates the key at startup, so a client reads again after a restart. The service keeps neither per-read baseline state nor config content in the catalog.

## Write script lifecycle

```mermaid
stateDiagram-v2
    [*] --> WAIT_FOR_APPROVAL: database_propose_change accepts script
    WAIT_FOR_APPROVAL --> EXECUTING: approve before the deadline
    EXECUTING --> APPROVED: SQL succeeds
    EXECUTING --> FAILED: SQL fails or startup finds an unfinished execution
    WAIT_FOR_APPROVAL --> REJECTED: reject with reason
    WAIT_FOR_APPROVAL --> IGNORED: ignore with call open
    WAIT_FOR_APPROVAL --> EXPIRED: timeout, call ends, token revoked, or restart
```

`database_propose_change` stores the SQL and connection IDs in the database extension and stores the token, production flag, deadline, and outcome in the shared proposal. The call awaits an asynchronous event. A timely approval claims the script and returns the execution result to the waiting call when it finishes. See [catalog locking](adr/0015-catalog-lock-and-approval-event.md) and [connection modules](adr/0030-connection-type-modules.md).

Ignore requires an open MCP call. Startup expires abandoned reviews and records a failure when the process stopped during execution. An interrupted script's SQL outcome may be unknown.

## Approvals

**Approvals** at `/approvals` lists pending and completed database scripts and Nacos proposals. **Review** opens a waiting script's submitted SQL, or a waiting Nacos proposal's target and content diff. The dialog shows the state and the production flag recorded at submission. Both types use the same detail endpoint and post actions to `/api/approvals/{id}/decision`. The API selects the handler using the proposal's stored connection type. Completed rows open in **View details**. See [ApprovalsView.vue](../frontend/src/views/ApprovalsView.vue).

The catalog proposal store combines shared metadata with the registered payload, commits decisions and outcomes, and recovers waiting and claimed proposals at startup. Each connection type supplies its payload operations and the outcome to record for an interrupted claim. The type still checks its execution requirements and performs the approved operation after the catalog commits its claim.

One [background task](../src/duckdb_mcp/approval_deadlines.py) waits for the next stored deadline or a new submission. The catalog expires all due waiting proposals in one transaction. The worker then asks each proposal's connection module to signal its waiter. A browser decision on a still-waiting proposal at or after its deadline records `EXPIRED` with reason `DEADLINE`. Revoking a token expires its waiting proposals and wakes their calls. See [the wait registries](adr/0020-wait-registry-is-created-in-app.md).

Database approval runs the submitted statements in order using the current saved connection settings. The service adds no transaction wrapper, so a failure can leave earlier statements applied. Confirm successful writes by reading the affected rows through a separate `database_read`. See [approved script execution](adr/0008-approved-script-runs-as-written.md).

Nacos change proposals store the target and display labels in `nacos_proposal_targets`, with the token, production flag, timestamps, and outcome in `proposals`. The original and replacement config content are held in process memory for review and publishing. On restart, waiting reviews expire and unresolved publish claims become `OUTCOME_UNKNOWN`. Both stay in Approvals under their original IDs.

Nacos approval claims the proposal under the catalog lock. After the lock is released, the publish rechecks that the saved Console can publish, rereads the exact target, and sends at most one compare-and-swap request when the record ID and digest still match. The service records the outcome before waking the MCP caller. If the catalog write fails after a claim, the caller receives an unconfirmed outcome and startup recovers the durable claim. See [Nacos config approvals](specs/0001-nacos-config-approvals.md#approval-lifecycle).

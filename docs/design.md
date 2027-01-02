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

Startup creates the shared tables, runs each registered module’s extension setup, and recovers approvals. Catalogs using the shared proposals table with type-specific states migrate automatically. Catalogs that precede the shared tables require the [one-time upgrade](adr/0030-connection-type-modules.md#catalog-cutover) before startup.

## Nacos connection reads

The Nacos package uses one configured Console URL and resolves a password environment variable in the service process. The browser discovers namespaces from the draft settings. Saving resolves selected IDs to current names and retains the saved label for any previously selected ID that has disappeared from the same endpoint. The picker marks those rows unavailable. The integration uses the v3 namespace list and config detail routes. [Nacos Console API](https://nacos.io/en/docs/v3.0/manual/admin/console-api/)

A saved endpoint or credential setting change makes a new endpoint revision. A selection keeps its identity through a name refresh and gets a new identity if removed and added again. The Nacos package checks the target's selection before contacting the server and checks the endpoint revision and selection again after the read.

The exact read returns the complete Nacos content and an authenticated, encrypted baseline with the target, endpoint, endpoint revision, selection identity, and Nacos record ID and digest. The service generates the key at startup, so a client reads again after a restart. The service keeps neither per-read baseline state nor config content in the catalog.

## Approvals

**Approvals** at `/approvals` lists MySQL write scripts and Nacos change proposals. **Review** shows the submitted SQL or the exact Nacos content diff, with the production flag recorded at submission. Both types use the same detail endpoint and post actions to `/api/approvals/{id}/decision`. The API selects the handler using the stored connection type.

The [shared proposal lifecycle](adr/0031-shared-proposal-lifecycle.md) defines `WAIT_FOR_APPROVAL`, `RUNNING`, and `FINISHED`. The catalog commits the claim before the browser receives HTTP 202. The browser refreshes the queue during execution and shows the recorded outcome when it becomes available. The service owns the attempt, and the original MCP call waits for its recorded result.

One [background task](../src/duckdb_mcp/approval_deadlines.py) expires due waiting proposals in one transaction and signals their MCP waiters. Browser decisions and token revocation respect the same deadline. On startup, the catalog finishes abandoned reviews as `NOT_APPLIED` and unfinished claims as `UNKNOWN`. Both stay in Approvals under their original IDs.

## Approved effects

The database module stores the SQL and connection IDs in its extension, and pins the current connection settings when it claims an approval. The service runs that SQL off the application event loop. Statements run in order under [the approved script rules](adr/0008-approved-script-runs-as-written.md). Confirm successful writes with a separate `database_read`. A later SQL failure can leave earlier statements applied.

The Nacos module stores target metadata in its extension and holds both config bodies in memory for review and publishing. After claim, it checks publish compatibility, rereads the exact target, and sends one compare-and-swap request when the record ID and digest match. See the [Nacos publishing contract](specs/0001-nacos-config-approvals.md#nacos-publishing-contract).

# Each connection type is an in-process module

A connection type is a module under `duckdb_mcp.connections`. Database and Nacos ship in this process. They are not separate deployments. The app registers each built-in module explicitly. A new type adds a module and one registration. It does not add columns to the shared tables, and it does not edit another connection module.

This narrows [ADR 0010](0010-run-module-and-catalog-module.md) and [ADR 0012](0012-four-packages.md). The catalog module owns the catalog file, the catalog lock, tokens, projects, and the parent rows below. Type-specific settings, proposal payloads, MCP tools, and approval effects live in the connection module. The [implementation design](../design.md) describes the current layout.

## Parent tables

`connections.connection_type` stores the package type, `database` or `nacos`. A database connection's engine is `mysql` today and lives on the database extension. `password_env` is nullable because a later type can authenticate without a password environment variable. Database and Nacos saves still require one.

```sql
CREATE TABLE duckdb_mcp.connections (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    connection_type TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    password_env TEXT,
    readonly BOOLEAN NOT NULL DEFAULT false,
    prod BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE duckdb_mcp.proposals (
    id TEXT PRIMARY KEY,
    connection_type TEXT NOT NULL,
    token_id TEXT NOT NULL,
    prod_involved BOOLEAN NOT NULL,
    state TEXT NOT NULL DEFAULT 'WAIT_FOR_APPROVAL',
    reason TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT now(),
    deadline_at TIMESTAMP NOT NULL,
    completed_at TIMESTAMP
);
```

State stays free text. A script can still be `APPROVED`. A Nacos change proposal can still be `PUBLISHING` or `PUBLISHED`. The parent has no connection ID and no request body. A write script names one or more connections. A Nacos change proposal names one target. Those links belong to the extension. Nacos config content stays in process memory. Script SQL stays in the database extension, which is the history the catalog already keeps.

The catalog applies one deadline assignment to every waiting proposal: a passed `deadline_at` stores `EXPIRED` and `DEADLINE` before any other outcome. Approve refuses a waiting script after that deadline while its MCP call is still waiting. Token revocation expires every waiting proposal for that token. Renaming a token rewrites `proposals.token_id` in every state so completed history stays on the renamed token.

## Catalog cutover

The one-time upgrade moved connection settings and proposals into the shared rows and their extensions. It preserved connection, namespace selection, and proposal IDs. Old `mysql` connections became `database` connections with `engine = 'mysql'`. The upgrade removed the old `scripts` and `nacos_proposals` tables and the type-specific columns on `connections`.

If an older backup still uses the previous layout, make a copy and open it once using commit `1546800`. Then use the upgraded copy with the current version.

## Extensions owned by the modules

`connections.database` owns the MySQL settings, the script SQL, and the connections named by a script.

```sql
CREATE TABLE duckdb_mcp.database_connections (
    connection_id TEXT PRIMARY KEY,
    engine TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL,
    allowed_databases TEXT NOT NULL,
    default_schema TEXT NOT NULL
);

CREATE TABLE duckdb_mcp.database_scripts (
    proposal_id TEXT PRIMARY KEY,
    sql TEXT NOT NULL,
    executed_sql TEXT
);

CREATE TABLE duckdb_mcp.database_script_connections (
    proposal_id TEXT NOT NULL,
    connection_id TEXT NOT NULL,
    PRIMARY KEY (proposal_id, connection_id)
);
```

`connections.nacos` owns the Console endpoint, the namespace selections, and the durable Nacos target. `nacos_namespace_selections` keeps its current key.

```sql
CREATE TABLE duckdb_mcp.nacos_connections (
    connection_id TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL,
    endpoint_revision TEXT NOT NULL
);

CREATE TABLE duckdb_mcp.nacos_proposal_targets (
    proposal_id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL,
    connection_name TEXT NOT NULL,
    namespace_id TEXT NOT NULL,
    namespace_name TEXT NOT NULL,
    "group" TEXT NOT NULL,
    data_id TEXT NOT NULL
);
```

A module calls the catalog through a transaction helper that holds the catalog lock. It does not take the lock itself. The module registers its MCP tools, its resource description, and its browser operations. The host owns the shared Connections and Approvals routes. It resolves the registered type from the draft settings for connection tests and resource discovery, and from the saved catalog row for edits, deletes, proposal detail, and decisions. For both types, decisions use `POST /api/approvals/{id}/decision` with an action. The module supplies the proposal details, available actions, and decision behavior. Adding a connection type leaves the HTTP route table unchanged.

## Kubernetes is a seam check

A Kubernetes module is not part of this release. It is the check that a third type fits these tables. It would be `connections.kubernetes`, registered beside the other two modules. Reads and writes would be limited to namespaces selected for that connection. Its tools would follow the existing names, `kubernetes_read` and `kubernetes_propose_change`.

Its settings would use a `kubernetes_connections` extension for the API server and any credential the shared `password_env` does not hold. Selected namespaces would use their own selection table. A proposed write would use a `kubernetes_proposal_targets` extension for the namespace, verb, and resource. The manifest would stay out of `proposals`, just as Nacos content stays out of the parent row. Adding that module would append one registration in the app. It would not add a column to `connections` or `proposals`, and it would not change the database or Nacos modules.

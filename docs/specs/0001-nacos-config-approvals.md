# 0001 Nacos config approvals

**Status** — Accepted on 2026-12-29. Finalized on 2026-12-30.

**Tracking issue** — [#16 Nacos config approvals](https://github.com/xingyuli/just-a-duckdb-mcp/issues/16).

This records the initial accepted feature request. See the [request workflow](README.md) and the [current implementation design](../design.md).

An agent can propose replacing the content of one existing Nacos configuration. A person reviews the exact change in the same Web UI queue as MySQL write scripts. Approval attempts to publish the submitted content only while the original config record still exists and its current content matches the reviewed baseline. The first release covers content replacement on the normal publish path.

`just-a-duckdb-mcp` owns the exact read used for drafting, proposal submission, human review, and publishing. The sibling `just-a-nacos-mcp` remains a read-only service for browsing and search. Publishing depends on an update-only compare-and-swap (CAS) operation in Nacos itself. General and project tokens share the same saved connection access. The project records caller attribution. See [token and project semantics](../adr/0025-a-project-is-one-directory.md).

## Connections and allowed namespaces

The connection types are `database` and `nacos`. A database connection has an engine, initially `mysql`, and exposes its allowed databases. A Nacos connection identifies a server and exposes its allowed namespaces. All saved connections have a catalog ID and a display name. Each connection type has its own MCP tools with schemas defined for its operations. Connection discovery uses the shared catalog.

A Nacos connection stores its endpoint, a reference to credentials available to the service, and the existing `readonly` and `prod` flags. The **Allowed namespaces** picker queries the configured Nacos server with those credentials. It shows the namespace name and ID in separate columns and lets the user select multiple rows. It offers the namespaces returned by that server. The legacy namespace lookup already returns both fields. See [legacy `list_namespaces`](https://github.com/xingyuli/just-a-nacos-mcp/blob/c69f35e0a6d0fc11c48b0fad6da1a041952bb20d/nacos_mcp_server.py#L163-L176).

The catalog stores a selected namespace as a row keyed by `(connection_id, namespace_id)`, with its display name as an attribute. A namespace ID is scoped to its connection. Refreshing the picker can update a renamed namespace by ID. An absent namespace is shown as unavailable, with its saved name and ID for reference. The picker saves the selected rows. Reads, proposal submission, and approval all require the target namespace to be allowed. The proposal and approval paths also enforce `readonly`.

The target of a Nacos config is the connection ID, namespace ID, group, and data ID. The exact read requires all four. In particular, `public` and `DEFAULT_GROUP` are explicit values when selected. Nacos record identity and the content digest are separate from the target and are returned as part of its baseline.

## Connection packages

Each connection type has a Python subpackage in the `duckdb_mcp` distribution. It owns its connection settings, MCP tool definitions and schemas, resource checks, and backend operations.

| Package | Responsibilities |
| --- | --- |
| `duckdb_mcp.connections.database` | Allowed databases, SQL validation, DuckDB attachments, database reads, and execution of approved write scripts. Owns the SQL-specific code currently in `run`. |
| `duckdb_mcp.connections.nacos` | Namespace discovery, exact config reads, baseline handling, proposal validation, and the update-only Nacos publish client. |

The app registers each built-in package explicitly. A package supplies its typed tool definitions and the handler for executing an approved change of its type. The shared MCP adapter handles authentication, tool discovery, and dispatch. The shared catalog and approval flow handle connection identity, proposal state, the review deadline, and delivery of the result. A future connection type adds a package and registers its own tools and handlers. The existing package layout is documented in [ADR 0012](../adr/0012-four-packages.md).

## MCP contract

All tools require a valid MCP bearer token. `list_connections` takes no arguments and returns saved IDs, names, connection types, resource scopes, and the `readonly` and `prod` flags without credentials. The agent uses the returned type to choose an operation.

Type-specific names start with `<connection_type>_`, followed by a verb and a resource when it clarifies the operation. Reads use `read`, and operations that wait for approval use `propose`. Future types can add operations with their own names and schemas. Where it fits the operation, use `request` for the type-specific payload and `connection_id` or `connection_ids` according to its cardinality.

| Tool | Target | `request` fields |
| --- | --- | --- |
| `database_read` | `connection_ids` with one or more database connections | `sql` |
| `database_propose_change` | `connection_ids` with one or more database connections | `sql` |
| `nacos_read_config` | `connection_id` for one Nacos connection | `namespace_id`, `group`, `data_id` |
| `nacos_propose_config_change` | `connection_id` for one Nacos connection | `baseline`, `content` |

Expose each tool's description and its own `inputSchema` through `tools/list`. Document required fields and their meaning in the schema so an agent can construct a call from tool discovery. The descriptions explain whether the tool returns immediately or waits for review, and the Nacos proposal schema explains that `baseline` comes from an exact read and `content` is the complete replacement. The server checks that the supplied connection IDs match the tool's connection type. See [MCP tool discovery](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#listing-tools).

The first release advertises the same registered tools to every valid token. A future release can associate allowed tool names with a token and use the token validated on each request to filter `tools/list`. Apply the same rule to `tools/call` and check compatibility names against their canonical tool's permission. This is a future tool-level policy. Connection scopes and project attribution follow the rules above. See [authorization-dependent tool discovery in the MCP draft](https://modelcontextprotocol.io/specification/draft/server/tools#capabilities).

The following are illustrative MCP `tools/call` parameters and structured results for the proposed interface.

### List connections

```json
{"name":"list_connections","arguments":{}}
```

```json
[
  {
    "id": "mysql-ops",
    "name": "ops_mysql",
    "connection_type": "database",
    "engine": "mysql",
    "allowed_databases": ["billing", "crm"],
    "readonly": false,
    "prod": false
  },
  {
    "id": "nacos-prod-01",
    "name": "nacos_prod",
    "connection_type": "nacos",
    "allowed_namespaces": [
      {
        "namespace_id": "7b35acf5-e316-4ab3-83ca-93fd0d0d033d",
        "namespace_name": "lineakey-dev"
      }
    ],
    "readonly": false,
    "prod": true
  }
]
```

### MySQL read and proposal

The connection ID selects the attachment. The saved name qualifies the table. `database_read` runs one read statement immediately and returns the existing SQL read result with `rows`, `truncated`, and `sql`. `database_propose_change` submits the SQL as a write script and waits for a review decision and execution result.

```json
{
  "name": "database_read",
  "arguments": {
    "connection_ids": ["mysql-ops"],
    "request": {
      "sql": "SELECT id, status FROM ops_mysql.billing.invoices WHERE id = 1042"
    }
  }
}
```

```json
{
  "name": "database_propose_change",
  "arguments": {
    "connection_ids": ["mysql-ops"],
    "request": {
      "sql": "UPDATE ops_mysql.billing.invoices SET status = 'ready' WHERE id = 1042 AND status = 'draft'"
    }
  }
}
```

### Nacos read and proposal

`nacos_read_config` returns the complete existing content and an opaque baseline. The baseline is issued by the approval service and binds the target, the saved endpoint, the namespace selection, the Nacos record ID, and the content digest supplied by Nacos. The agent passes the baseline back to `nacos_propose_config_change` with the complete proposed replacement. `connection_id` in the proposal must match the baseline's connection. The service resolves the namespace, group, and data ID from the baseline.

```json
{
  "name": "nacos_read_config",
  "arguments": {
    "connection_id": "nacos-prod-01",
    "request": {
      "namespace_id": "7b35acf5-e316-4ab3-83ca-93fd0d0d033d",
      "group": "DEFAULT_GROUP",
      "data_id": "application.yaml"
    }
  }
}
```

```json
{"content":"timeout_seconds: 30\nretries: 3\n","baseline":"base_01"}
```

```json
{
  "name": "nacos_propose_config_change",
  "arguments": {
    "connection_id": "nacos-prod-01",
    "request": {
      "baseline": "base_01",
      "content": "timeout_seconds: 45\nretries: 3\n"
    }
  }
}
```

At submission, the service validates the connection and baseline and loads the exact original config for review. If the record is already missing or its ID or digest differs, the tool returns `STALE` immediately. Otherwise, it captures the before and after content for review and opens a proposal. The approval publishes the exact submitted content, including its formatting. The browser diff is a view of those two values.

### Companion skills

`setup-duckdb-mcp` covers starting the service and points to the README for configuring the Web UI and MCP client. `use-duckdb-mcp` guides the agent through connection discovery, tool selection by type, and submission for human review. It explains how to handle an approval outcome and verify the result. Individual tool signatures and field descriptions live in the schemas advertised by `tools/list`. See [setup skill](https://github.com/xingyuli/skills/blob/main/skills/personal/setup-duckdb-mcp/SKILL.md) and [use skill](https://github.com/xingyuli/skills/blob/main/skills/personal/use-duckdb-mcp/SKILL.md).

## Review and history

One **Approvals** queue lists pending and completed database scripts and Nacos proposals. Rows identify the type and target and display the production flag when applicable. Database details display the submitted SQL. Nacos details display the saved connection, namespace name and ID, group, data ID, submitting token, and exact content diff. The person can approve, reject, or ignore a waiting proposal. The MCP caller submits and waits. Browser decisions use the existing signed-in Web UI session. See [browser and MCP authentication](../adr/0022-cookie-routes-for-the-pages.md).

Keep the original and replacement Nacos content in process memory for pending review and an in-flight publish. A terminal transition drops both bodies and the generated diff. The durable Nacos record contains the proposal ID, target and display labels, submitting token, production flag, timestamps, outcome, and a reason code when applicable. Completed Nacos details render this metadata. Only the pending detail response includes the diff. Configuration contents and upstream request or response bodies stay out of the catalog, approval list, and service logs. MySQL history continues to show the SQL recorded for its scripts.

## Approval lifecycle

The MCP call waits up to 15 minutes for approval to begin. A deadline, observed MCP cancellation, token revocation, or service restart expires a proposal that is still waiting. A browser can claim a proposal only before its deadline and while the submitting token is valid. Once a publish has been claimed, it can finish and record its result even if the MCP call ends. A restart that finds a durable claim without a recorded result marks the outcome unknown.

Approval atomically moves a single `WAIT_FOR_APPROVAL` record to `PUBLISHING`. The same catalog operation verifies the deadline, submitting token, connection binding, and allowed namespace. A saved endpoint replacement, namespace removal, or change to read-only invalidates a pending proposal. Namespace and connection display names are labels. The service binds the approval to the endpoint and namespace selection that were reviewed and uses that endpoint for the claimed publish. The catalog lock is released before network I/O. Only the first claim sends a publish request. A second approval reports publishing in progress or the recorded result.

```mermaid
stateDiagram-v2
    [*] --> WAIT_FOR_APPROVAL: accepted proposal
    WAIT_FOR_APPROVAL --> PUBLISHING: claim approval
    WAIT_FOR_APPROVAL --> REJECTED: reject
    WAIT_FOR_APPROVAL --> IGNORED: ignore
    WAIT_FOR_APPROVAL --> EXPIRED: wait ends
    WAIT_FOR_APPROVAL --> FAILED: target invalidated
    PUBLISHING --> PUBLISHED: Nacos confirms update
    PUBLISHING --> STALE: Nacos rejects baseline
    PUBLISHING --> FAILED: confirmed publish failure
    PUBLISHING --> OUTCOME_UNKNOWN: result unconfirmed
```

Register the waiter and the review content before exposing the proposal in the queue. The service persists the outcome before waking the original MCP call, following the existing separation of the catalog and approval wait. The Nacos publish attempt has a bounded network timeout. See [catalog locking](../adr/0015-catalog-lock-and-approval-event.md) and [the wait registry](../adr/0020-wait-registry-is-created-in-app.md).

| Result | What the agent does |
| --- | --- |
| `PUBLISHED` | Reports the confirmed publish. The agent can read the config independently to verify its current contents. |
| `STALE` with `BASELINE_MISMATCH` | Reads the exact target again, reapplies the intended edit to the latest content, and submits a new proposal with the new baseline. |
| `STALE` with `CONFIG_MISSING` | Stops the replacement workflow because the config is absent. |
| `FAILED` with `TARGET_CHANGED` | Resolves the current connection and allowed namespace before starting a fresh read and proposal. |
| `OUTCOME_UNKNOWN` | Reads the current config and checks Nacos history before deciding how to proceed. The read establishes the current value. History may identify the writer. |
| `REJECTED`, `IGNORED`, `EXPIRED`, or another `FAILED` reason | Reports the recorded outcome. A subsequent submission receives its own approval. |

For example, if the `30 → 45` proposal is waiting and another writer publishes `timeout_seconds: 60` with `retries: 4`, approval of the old proposal returns a stale result. The agent reads the new content and, if the timeout should still be `45`, proposes `timeout_seconds: 45` with `retries: 4` using the new baseline.

```json
{"proposal_id":"p_101","state":"STALE","reason":"BASELINE_MISMATCH"}
```

## Nacos server contract

The server change adds an authenticated, content-only operation. The proposed route is `PUT /nacos/v3/admin/cs/config/content`. It requires the existing namespace write permission and takes `namespaceId`, `groupName`, `dataId`, `expectedId`, `expectedMd5`, and `content`. The service fills the identity and baseline fields from its proposal. Publishing is enabled only after a positive, read-only capability check on the configured server. The proposed capability route is `GET /nacos/v3/admin/cs/config/content/capabilities`, returning `updateOnlyCas: 1` for this contract. A deployment that lacks the operation is read-only from this integration's perspective. Its ordinary publish route can create a missing record, including when a CAS digest is supplied. See [Nacos 3.0.3 storage](https://github.com/alibaba/nacos/blob/3.0.3/config/src/main/java/com/alibaba/nacos/config/server/service/repository/extrnal/ExternalConfigInfoPersistServiceImpl.java#L195-L205) and [Nacos 3.3.1 storage](https://github.com/alibaba/nacos/blob/3.3.1/config/src/main/java/com/alibaba/nacos/config/server/service/repository/extrnal/ExternalConfigInfoPersistServiceImpl.java#L254-L267).

Inside Nacos, identify and compare the row and update it in one storage transaction. The guarded `UPDATE` requires the namespace, group, data ID, expected record ID, and expected stored content digest to match. The failure reason comes from that transaction's view of the target. A missing row returns `409 CONFIG_MISSING`. A different record ID or stored digest returns `409 BASELINE_MISMATCH`. A successful update returns `200` with the record ID and new digest. Reuse Nacos's existing content validation and encryption. Write update history with the successful storage change and notify clients after commit. The content-only operation updates the content and its associated storage metadata. The existing config metadata supplies its type, description, tags, and application name.

Compare the record ID and content digest that Nacos supplied on the exact read. A config that goes `30 → 60 → 30` on the same record passes the comparison because its current content matches the reviewed baseline. Deleting and recreating the config changes the record ID, so even identical content produces `BASELINE_MISMATCH`. The service maps only the two explicit baseline conflict reasons to `STALE`.

Implement and verify the guarded write on the Nacos storage backends that the integration supports. The external mapper already compares the digest and reports the affected row count. The embedded path batches its SQL and rolls back a required update on zero affected rows. Check the distributed apply hooks so a rejected write does not produce a success notification. See [external CAS write](https://github.com/alibaba/nacos/blob/3.3.1/config/src/main/java/com/alibaba/nacos/config/server/service/repository/extrnal/ExternalConfigInfoPersistServiceImpl.java#L735-L837), [embedded CAS write](https://github.com/alibaba/nacos/blob/3.3.1/config/src/main/java/com/alibaba/nacos/config/server/service/repository/embedded/EmbeddedConfigInfoPersistServiceImpl.java#L641-L745), and [distributed apply hooks](https://github.com/alibaba/nacos/blob/3.3.1/core/src/main/java/com/alibaba/nacos/core/persistence/DistributedDatabaseOperateImpl.java#L577-L604).

## Compatibility and implementation order

1. Add the update-only operation and capability check in Nacos. Verify the storage behavior against the version and backends used by the deployment before enabling publishing.
2. Add typed connection loading and namespace selection to the catalog and Web UI. Map existing MySQL connections to `database` with engine `mysql` at the MCP boundary and retain their IDs, names, allowed databases, and default schemas.
3. Create and register the database and Nacos packages. Move the existing SQL paths into the database package and publish both packages' individual MCP tool schemas. Keep the legacy `query` and `execute` names and argument shapes as compatibility entry points during migration.
4. Add the shared queue and Nacos proposal details, guarded approval claim, and terminal outcomes. The MySQL path continues to execute the submitted SQL as written and return its existing result states. See [SQL execution semantics](../adr/0008-approved-script-runs-as-written.md).
5. Update the README examples and the companion skills for the released tools. Keep the common workflow in `use-duckdb-mcp` and the argument definitions in the advertised schemas. Verify the following cases in a disposable Nacos namespace and with the existing MySQL tests.

| Case | Expected result |
| --- | --- |
| Same record and content at approval | One update, one Nacos history entry, and a `PUBLISHED` result. |
| Another writer changes the content before approval | `STALE`; the other writer's content is preserved. |
| Original content is restored on the same record | Approval can publish the proposal. |
| The config is deleted before approval or races with the update | If deletion wins, approval returns `STALE`; the key stays absent. |
| The same key is recreated with identical content | `STALE`; the replacement record is preserved. |
| The connection is repointed or the namespace removed | A waiting proposal is invalidated before any publish attempt; a namespace display-name refresh preserves the selection. |
| Two browser approvals race | Exactly one sends a publish request. |
| The call ends before approval starts | The proposal becomes `EXPIRED`. |
| Nacos may have committed before the HTTP response is lost | `OUTCOME_UNKNOWN`; the proposal has one publish attempt. |
| The server lacks the new operation | The connection can still read allowed configs; publishing is unavailable. |
| The proposal reaches any terminal state | History contains metadata and the outcome, and the Nacos bodies and diff are gone. |
| An agent calls `tools/list` | Both packages expose their tools' required fields and operation descriptions. Valid general and project tokens see the same tool set. A call with a connection of the wrong type is rejected. |
| A saved MySQL client uses the old or new MCP entry points | Reads, SQL validation, approvals, and script history retain the current behavior. |

At acceptance, the endpoint paths, capability response, process-local content storage, and compatibility aliases were proposed implementation choices. The deployed Nacos version and storage backend still needed verification before implementation targets could be pinned.

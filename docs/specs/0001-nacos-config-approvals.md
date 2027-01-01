# 0001 Nacos config approvals

**Status** — Accepted on 2026-12-29. Split into tickets on 2026-12-30. Revised for merged Console publishing on 2026-12-31. Revised for connection-type catalog modules on 2026-12-31. First release in progress.

**Tracking issue** — [#16 Nacos config approvals](https://github.com/xingyuli/just-a-duckdb-mcp/issues/16).

This records the requirements for the first release. See the [request workflow](README.md) and the [current implementation design](../design.md). The implementation design describes the tables in the running code. [ADR 0030](../adr/0030-connection-type-modules.md) is the accepted catalog shape for the migration that follows this revision.

An agent can propose replacing the content of one existing Nacos configuration. A person reviews the exact change in the same Web UI queue as MySQL write scripts. Approval rereads the config and, if the record ID and content digest still match the reviewed baseline, sends one stock Nacos compare-and-swap (CAS) publish. The read and publish are separate operations. Stock Nacos can recreate a config deleted after the final read or update a replacement record with the same digest.

`just-a-duckdb-mcp` owns the exact read used for drafting, proposal submission, human review, and publishing. The sibling `just-a-nacos-mcp` remains a read-only service for browsing and search. Publishing uses a verified stock Nacos build, storage backend, and CAS transport. General and project tokens share the same saved connection access. The project records caller attribution. See [token and project semantics](../adr/0025-a-project-is-one-directory.md).

## Connections and allowed namespaces

The connection types are `database` and `nacos`. A database connection has an engine, initially `mysql`, and exposes its allowed databases. A Nacos connection identifies a server and exposes its allowed namespaces. All saved connections have a catalog ID and a display name. Each connection type has its own MCP tools with schemas defined for its operations. Connection discovery uses the shared catalog.

A Nacos connection stores one **Nacos Console endpoint**, a reference to credentials available to the service, and the existing `readonly` and `prod` flags. The first release supports Nacos in merged mode, where the Console and server run in the same process. Use the saved Console URL for namespace discovery, reads, and publishing. A compatible saved connection can publish with `readonly` off and namespace write permission. The same connection ID and namespace selections carry forward. Retire `NACOS_PUBLISH_DEPLOYMENTS`. Publishing uses the saved connection without a separate endpoint or service restart. [Nacos connection guide](../nacos.md#merged-and-independent-console-deployments)

The **Allowed namespaces** picker queries the Console namespace-list API at the URL entered in the form using the connection credentials. It shows the namespace name and ID in separate columns and lets the user select multiple rows from the results. [Nacos Console API](https://nacos.io/en/docs/v3.0/manual/admin/console-api/)

The catalog stores a selected namespace as a row keyed by `(connection_id, namespace_id)`, with its display name as an attribute. A namespace ID is scoped to its connection. Refreshing the picker can update a renamed namespace by ID. An absent namespace is shown as unavailable, with its saved name and ID for reference. The picker saves the selected rows. Reads, proposal submission, and approval all require the target namespace to be allowed. The proposal and approval paths also enforce `readonly`.

The target of a Nacos config is the connection ID, namespace ID, group, and data ID. The exact read requires all four. In particular, `public` and `DEFAULT_GROUP` are explicit values when selected. Nacos record identity and the content digest are separate from the target and are returned as part of its baseline.

## Connection modules

Each connection type is one module in this process, a Python subpackage of `duckdb_mcp.connections`. The modules are not separate deployments. The app registers each built-in module explicitly. A module owns its settings, extension tables, MCP tools, resource checks, backend operations, and the handler for an approved change of its type. The shared catalog owns connection identity, proposal state, the review deadline, and delivery of the result. The shared MCP adapter handles authentication, tool discovery, and dispatch.

| Module | Responsibilities |
| --- | --- |
| `duckdb_mcp.connections.database` | Database connection settings, allowed databases, SQL validation, DuckDB attachments, database reads, script history, and execution of approved write scripts. |
| `duckdb_mcp.connections.nacos` | Nacos connection settings, namespace selections, exact config reads, baseline handling, proposal targets, and stock Nacos CAS publishing. |

`connections` stores the fields every connection has: id, name, connection type, username, credential environment variable, `readonly`, `prod`, and `created_at`. The connection type on that row is the package type, `database` or `nacos`. The database module stores the engine, host, port, allowed databases, and default schema. The Nacos module stores the Console endpoint, endpoint revision, and namespace selections. A write script and a Nacos change proposal share one `proposals` row for state, token, production flag, deadline, and completion time. The database module stores the SQL and the named connections. The Nacos module stores the target labels. Nacos config content stays out of the catalog. [Connection-type modules](../adr/0030-connection-type-modules.md)

A write script has the same durable deadline as a Nacos change proposal. Approval after `deadline_at` expires the script while the MCP call is still waiting. The call still waits up to 15 minutes.

A future connection type adds a module and a registration. Kubernetes reads and writes inside selected namespaces are the seam check for that shape. They are not part of this release. The check is recorded in [ADR 0030](../adr/0030-connection-type-modules.md).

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

`nacos_read_config` returns the complete existing content and an opaque baseline. The baseline is issued by the approval service and binds the target, the saved Console endpoint, the namespace selection, the Nacos record ID, and the content digest supplied by Nacos. The agent passes the baseline back to `nacos_propose_config_change` with the complete proposed replacement. `connection_id` in the proposal must match the baseline's connection. The service resolves the namespace, group, and data ID from the baseline.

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

At submission, the service validates the connection and baseline, checks whether the Console endpoint supports publishing, and loads the exact original config for review. If the endpoint fails the publish compatibility check, return `FAILED` with `PUBLISH_UNAVAILABLE` and an actionable explanation before opening a review. If the record is already missing or its ID or digest differs, the tool returns `STALE` immediately. An eligible proposal captures the before and after content for review. If approval proceeds to publishing, Nacos receives the exact submitted content, including its formatting. The browser diff is a view of those two values.

### Companion skills

`setup-duckdb-mcp` covers starting the service and points to the README for configuring the Web UI and MCP client. `use-duckdb-mcp` guides the agent through connection discovery, tool selection by type, and submission for human review. It explains how to handle an approval outcome and verify the result. Individual tool signatures and field descriptions live in the schemas advertised by `tools/list`. See [setup skill](https://github.com/xingyuli/skills/blob/main/skills/personal/setup-duckdb-mcp/SKILL.md) and [use skill](https://github.com/xingyuli/skills/blob/main/skills/personal/use-duckdb-mcp/SKILL.md).

## Review and history

One **Approvals** queue lists pending and completed database scripts and Nacos proposals. Rows identify the type and target and display the production flag when applicable. Database details display the submitted SQL. Nacos details display the saved connection, namespace name and ID, group, data ID, submitting token, and exact content diff. The person can approve, reject, or ignore a waiting proposal. The MCP caller submits and waits. Browser decisions use the existing signed-in Web UI session. See [browser and MCP authentication](../adr/0022-cookie-routes-for-the-pages.md).

Before approval, the Nacos proposal explains that publishing can recreate a config deleted after the final read or update a replacement record with the same digest.

Keep the original and replacement Nacos content in process memory for pending review and an in-flight publish. A terminal transition drops both bodies and the generated diff. The shared proposal row stores the proposal ID, submitting token, production flag, timestamps, outcome, and a reason code when applicable. The Nacos module stores the target and display labels on its extension. Completed Nacos details render this metadata. Only the pending detail response includes the diff. Configuration contents and upstream request or response bodies stay out of the catalog, approval list, and service logs. MySQL history continues to show the SQL stored by the database module.

## Approval lifecycle

The MCP call waits up to 15 minutes for approval to begin. A deadline, observed MCP cancellation, token revocation, or service restart expires a proposal that is still waiting. A browser can claim a proposal only before its deadline and while the submitting token is valid. Once a publish has been claimed, it can finish and record its result even if the MCP call ends. A restart that finds a durable claim without a recorded result marks the outcome unknown.

Approval atomically moves a single `WAIT_FOR_APPROVAL` record to `PUBLISHING`. The same catalog operation verifies the deadline, submitting token, connection binding, and allowed namespace. Changing the saved Console endpoint, removing the namespace, or setting the connection to read-only invalidates a pending proposal. The service binds the approval to the endpoint and namespace selection that were reviewed. Namespace and connection display names are labels. The service releases the catalog lock before checking publish compatibility again, making the final read, and publishing. Only the first claim checks the upstream config and can send a publish request. A second approval reports publishing in progress or the recorded result.

Immediately before publishing, read the exact config on the pinned connection. Compare the Nacos record ID and stored digest with the reviewed baseline. A missing config yields `STALE` with `CONFIG_MISSING`. A different ID or digest yields `STALE` with `BASELINE_MISMATCH`. An invalid or unavailable read yields `FAILED`. These outcomes send zero publish requests.

If the final read matches, send one authenticated stock CAS publish for the pinned namespace, group, and data ID with the reviewed digest and the complete submitted replacement. A confirmed publish yields `PUBLISHED`. An explicit CAS conflict from the verified transport yields `STALE` with `BASELINE_MISMATCH`. A confirmed rejection without an identified CAS conflict yields `FAILED`. A result that remains uncertain after possible dispatch yields `OUTCOME_UNKNOWN`. The service sends at most one mutation and uses CAS for that attempt.

```mermaid
stateDiagram-v2
    [*] --> WAIT_FOR_APPROVAL: accepted proposal
    WAIT_FOR_APPROVAL --> PUBLISHING: claim approval
    WAIT_FOR_APPROVAL --> REJECTED: reject
    WAIT_FOR_APPROVAL --> IGNORED: ignore
    WAIT_FOR_APPROVAL --> EXPIRED: wait ends
    WAIT_FOR_APPROVAL --> FAILED: target invalidated
    PUBLISHING --> PUBLISHED: Nacos confirms publish
    PUBLISHING --> STALE: final read mismatch or CAS conflict
    PUBLISHING --> FAILED: final read failed or publish rejected
    PUBLISHING --> OUTCOME_UNKNOWN: result unconfirmed
```

Register the waiter and the review content before exposing the proposal in the queue. The service persists the outcome before waking the original MCP call, following the existing separation of the catalog and approval wait. The Nacos publish attempt has a bounded network timeout. See [catalog locking](../adr/0015-catalog-lock-and-approval-event.md) and [the wait registry](../adr/0020-wait-registry-is-created-in-app.md).

If saving the outcome fails, the service retries the catalog write once. If the retry fails, the browser approval returns HTTP 503 and the MCP call returns a tool error. The durable claim stays in `PUBLISHING` for startup recovery and prevents a second publish.

| Result | What the agent does |
| --- | --- |
| `PUBLISHED` | Reports that Nacos confirmed the publish. The agent can independently read the config to verify its current record ID and content. |
| `STALE` with `BASELINE_MISMATCH` | Reads the exact target again, reapplies the intended edit to the latest content, and submits a new proposal with the new baseline. |
| `STALE` with `CONFIG_MISSING` | Stops the replacement workflow because the final read found no config. |
| `FAILED` with `TARGET_CHANGED` | Resolves the current connection and allowed namespace before starting a fresh read and proposal. |
| `OUTCOME_UNKNOWN` | Reads the current config and checks Nacos history before deciding how to proceed. The read establishes the current value. History may identify the writer. |
| `REJECTED`, `IGNORED`, `EXPIRED`, or another `FAILED` reason | Reports the recorded outcome. A subsequent submission receives its own approval. |

For example, if the `30 → 45` proposal is waiting and the final read finds another writer's `timeout_seconds: 60` with `retries: 4`, approval returns a stale result. The agent reads the new content and, if the timeout should still be `45`, proposes `timeout_seconds: 45` with `retries: 4` using the new baseline.

```json
{"proposal_id":"p_101","state":"STALE","reason":"BASELINE_MISMATCH"}
```

## Nacos publishing contract

Use an official Nacos release and its existing authenticated CAS publish operation with namespace write permission. Nacos compares the stored digest when updating an existing config and can insert a config if it finds no record at the target. DuckDB MCP compares the record ID in the final read. If a config is deleted after that read, Nacos can recreate it. If another writer recreates it with the same digest after that read, Nacos can update the replacement. Nacos can also reject the publish, depending on when the competing operation takes effect. [Nacos 3.0.3 external storage](https://github.com/alibaba/nacos/blob/3.0.3/config/src/main/java/com/alibaba/nacos/config/server/service/repository/extrnal/ExternalConfigInfoPersistServiceImpl.java#L195-L205) · [Nacos 3.0.3 embedded storage](https://github.com/alibaba/nacos/blob/3.0.3/config/src/main/java/com/alibaba/nacos/config/server/service/repository/embedded/EmbeddedConfigInfoPersistServiceImpl.java#L243-L252)

Use the config type, application name, description, and tags from the final read to preserve those fields through the verified CAS transport. Nacos handles its usual validation, encryption, history, and notifications. A config that goes `30 → 60 → 30` on the same record passes the final read because its record ID and digest match the reviewed baseline.

Use the stock v3 Console HTTP CAS path for ordinary unencrypted configs on merged, standalone Nacos 3.0.3 with built-in Console authentication. The verified storage backends are MySQL and embedded Derby. On the saved Console URL, use `GET /v3/console/cs/config` for the initial, review, and final reads, and send one form `POST` to the same route with the reviewed digest in the `casMd5` header. Map the explicit CAS conflict (HTTP 500 with Nacos code `20005`) to `STALE` with `BASELINE_MISMATCH`. The merged Console passes the digest to the Nacos config service. The independently deployed Console in Nacos 3.0.3 drops it when forwarding the publish. [Nacos 3.0.3 Console controller](https://github.com/alibaba/nacos/blob/3.0.3/console/src/main/java/com/alibaba/nacos/console/controller/v3/config/ConsoleConfigController.java#L112-L139) · [Merged handler](https://github.com/alibaba/nacos/blob/3.0.3/console/src/main/java/com/alibaba/nacos/console/handler/impl/inner/config/ConfigInnerHandler.java#L160-L171) · [Independent handler](https://github.com/alibaba/nacos/blob/3.0.3/console/src/main/java/com/alibaba/nacos/console/handler/impl/remote/config/ConfigRemoteHandler.java#L89-L103)

Check compatibility with read-only requests at submission and again before the final read. Check the release, startup mode, and storage reported by `GET /v3/console/server/state`. Confirm merged mode with `GET /v1/console/server/state` on the same URL. In Nacos 3.0.3, only the merged deployment registers that route. Accept a valid legacy state response consistent with the v3 state, or HTTP 410 with the Nacos deprecation response (code `40000`) naming `/v3/console/server/state` as its replacement. Nacos can wrap the deprecation response in its servlet error message. A generic 410 gives no evidence of merged mode. [Merged-only controller](https://github.com/alibaba/nacos/blob/3.0.3/console/src/main/java/com/alibaba/nacos/console/controller/ServerStateController.java#L47-L71) · [Nacos compatibility filter](https://github.com/alibaba/nacos/blob/3.0.3/core/src/main/java/com/alibaba/nacos/core/controller/compatibility/ApiCompatibilityFilter.java#L65-L95)

Require an authentication denial on an unauthenticated GET to the v3 Console config route, then use the saved account for the authenticated read and CAS. Nacos enforces namespace write permission on CAS. A failed or inconclusive compatibility check returns `PUBLISH_UNAVAILABLE` and sends zero publish requests. Keep the reads and publish on the saved Console endpoint and disable redirects and publish retries. Any proxy in front of that endpoint must route the state probes, config reads, and publish to the same merged deployment and forward `casMd5` unchanged. Verify additional releases, storage backends, or deployment modes before enabling them.

## Compatibility and implementation order

1. Verify stock Nacos CAS publishing on the official build and storage backend before enabling publishing. Use a disposable namespace to check successful publishes, digest conflicts, missing and recreated records, write permissions, metadata preservation, and error responses.
2. Add typed connection loading and namespace selection to the catalog and Web UI. Map existing MySQL connections to `database` with engine `mysql` at the MCP boundary and retain their IDs, names, allowed databases, and default schemas.
3. Create and register the database and Nacos packages. Move the existing SQL paths into the database package and publish both packages' individual MCP tool schemas. `database_read` and `database_propose_change` replace `query` and `execute`.
4. Add the shared queue and Nacos proposal details, guarded approval claim, final read, stock CAS publish, and terminal outcomes. The MySQL path continues to execute the submitted SQL as written and return its existing result states. See [SQL execution semantics](../adr/0008-approved-script-runs-as-written.md).
5. Update the [Nacos connection guide](../nacos.md), the README, and the companion skills for the released tools. Keep the common workflow in `use-duckdb-mcp` and the argument definitions in the advertised schemas. Verify the following cases in a disposable Nacos namespace and with the existing MySQL tests.

| Case | Expected result |
| --- | --- |
| Same record and content at approval | One update, one Nacos history entry, and a `PUBLISHED` result. |
| The final read sees another writer's content, or Nacos explicitly rejects a racing write as a CAS conflict | `STALE`; the other writer's content is preserved. |
| Original content is restored on the same record | Approval can publish the proposal. |
| The final read sees a missing config | `STALE` with `CONFIG_MISSING`; zero publish requests. |
| The final read sees a replacement record, even with identical content | `STALE` with `BASELINE_MISMATCH`; zero publish requests. |
| Deletion or replacement occurs after the final read | At most one stock CAS publish goes out. Verify the observed result with an independent read. A successful publish can recreate an absent config or update a replacement with the same digest. |
| The connection is repointed or the namespace removed | A waiting proposal is invalidated before any publish attempt; a namespace display-name refresh preserves the selection. |
| Two browser approvals race | One claim runs the final read. At most one publish request goes out. |
| The call ends before approval starts | The proposal becomes `EXPIRED`. |
| Nacos may have committed before the publish response is lost | `OUTCOME_UNKNOWN`; the proposal has one publish attempt. |
| A compatible merged Console connection is already saved | A fresh read and proposal can publish through that URL with the existing settings and allowed namespaces, without a deployment environment variable or service restart. |
| The legacy state probe returns the route-specific Nacos deprecation response | The probe confirms the merged controller is registered. The v3 Console route serves reads and publishing. |
| The Console is independent, the probe is inconclusive, the build or storage is unsupported, or Console authorization is disabled | Submission returns `PUBLISH_UNAVAILABLE` before opening a review. If eligibility changes after submission, approval fails before any publish request. |
| The proposal reaches any terminal state | History contains metadata and the outcome, and the Nacos bodies and diff are gone. |
| An agent calls `tools/list` | Both packages expose their tools' required fields and operation descriptions. Valid general and project tokens see the same tool set. A call with a connection of the wrong type is rejected. |
| A saved MySQL client uses the old or new MCP entry points | Reads, SQL validation, approvals, and script history retain the current behavior. |

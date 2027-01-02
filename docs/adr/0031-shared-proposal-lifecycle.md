# Share the proposal lifecycle across connection types

MySQL write scripts and Nacos change proposals share one approval lifecycle. Previously, the MySQL handler ran SQL on the application event loop and the Nacos handler awaited a shielded publish task. The Approvals page could refresh during the Nacos publish only. The shared flow lets the page show progress for both types and gives future connection types the same lifecycle.

This revises the synchronous SQL execution described in [ADR 0015](0015-catalog-lock-and-approval-event.md), the browser adapter's role in [ADR 0020](0020-wait-registry-is-created-in-app.md), and the type-specific proposal states in [ADR 0030](0030-connection-type-modules.md).

## Status and outcome

```mermaid
stateDiagram-v2
    [*] --> WAIT_FOR_APPROVAL
    WAIT_FOR_APPROVAL --> RUNNING: approval committed
    WAIT_FOR_APPROVAL --> FINISHED: review ends without approval
    RUNNING --> FINISHED: outcome recorded
```

| Status | Meaning |
| --- | --- |
| `WAIT_FOR_APPROVAL` | The proposal can receive a decision while its review is eligible. |
| `RUNNING` | The service committed the approval and owns the attempt. This includes preparing the operation and recording its outcome. |
| `FINISHED` | The catalog contains a terminal outcome. |

The catalog records `outcome` with the transition to `FINISHED`. It records a reason when needed to explain the outcome or guide the caller. The outcome is empty in the two earlier statuses.

| Outcome | Meaning and examples |
| --- | --- |
| `SUCCEEDED` | The approved SQL completed or Nacos confirmed the publish. |
| `NOT_APPLIED` | The service knows the proposed change had no effect. Examples include rejection, ignore, expiry, and a confirmed Nacos baseline conflict. The reason distinguishes these cases. |
| `FAILED` | The service knows execution failed. A later SQL statement can fail after earlier statements have taken effect. |
| `UNKNOWN` | The service cannot determine the result of a possible upstream write, or it recovered an unfinished claim after restart. |

The same statuses and outcomes apply to future connection types. Each connection module supplies the checks, effects, reasons, and result data specific to its operation. The Web UI can display the outcome and reason in a finished row. For example, a stale Nacos change proposal finishes as `FINISHED / NOT_APPLIED` with `BASELINE_MISMATCH`, which tells the caller to reread the config before preparing another proposal.

## Approval and execution

The catalog atomically checks eligibility and claims the proposal by moving it to `RUNNING`. The claim must occur before the 15-minute review deadline. A deadline, observed MCP cancellation, or token revocation ends a proposal that is still waiting as `FINISHED / NOT_APPLIED` with the corresponding reason. An approval claimed at 14:59 can finish after 15:00.

After the claim, the service owns the attempt and can finish it if either caller disconnects. Pin the current MySQL connection settings in the claim transaction, release the catalog lock before upstream work, and run blocking SQL off the application event loop. Keep connection-specific safeguards, including [the Nacos final read and compare-and-swap publish](../specs/0001-nacos-config-approvals.md#approval-lifecycle) and [the rules for executing an approved write script](0008-approved-script-runs-as-written.md).

The first approval POST returns `202 Accepted` after committing the claim. The browser uses the regular Approvals refresh to see `RUNNING` or the recorded result. A repeated approval for the same running or finished proposal returns its current record. Only the transition from `WAIT_FOR_APPROVAL` to `RUNNING` authorizes an attempt.

The original MCP call waits for the recorded terminal result. It receives the shared status and outcome, the applicable reason, and any operation-specific result it already provides, such as the capped rows from the last SQL statement. The service saves the outcome before waking the caller.

## Recovery and uncertain outcomes

If saving the outcome fails, retry the catalog write once using the same result. If the retry fails, the waiting MCP caller receives a storage error and the last durable status stays `RUNNING`. On startup, finish abandoned reviews as `NOT_APPLIED` and unfinished claims as `UNKNOWN`, with restart as the reason in each case.

A caller who sees `UNKNOWN` checks the affected MySQL data or reads the exact Nacos config and checks its history before deciding what to do. Any further attempt goes through a new proposal and approval.

## Cutover

Move the catalog, Web UI, and both MCP proposal tools to the shared `status` and `outcome` in one change. Preserve existing proposal history when converting catalog rows. Update `setup-duckdb-mcp` and `use-duckdb-mcp` for the same cutover. The existing MCP result values are replaced by the shared fields.

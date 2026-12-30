# Accepted feature requests

`docs/specs/` records initial accepted feature requests. Each file captures the scope and behavior agreed for the first delivery and gives its implementation tickets a stable reference.

| Feature request | Accepted | Finalization |
| --- | --- | --- |
| [0001 Nacos config approvals](0001-nacos-config-approvals.md) | 2026-12-29 | 2026-12-30 · [#16](https://github.com/xingyuli/just-a-duckdb-mcp/issues/16) |

## Document roles

| Document | Owns |
| --- | --- |
| `docs/specs/NNNN-name.md` | The initial accepted request, its examples and acceptance cases, and its initial ticket link. |
| [GitHub issues](../agents/issue-tracker.md) | Work items, dependencies, delivery progress, and implementation decisions. |
| [README](../../README.md), [implementation design](../design.md), and companion skills | Setup, architecture, and workflows for the running implementation. Tool schemas describe the available MCP arguments. |
| [ADRs](../adr/) | Changes to an accepted feature request and the rationale for those decisions. |
| [Glossary](../../GLOSSARY.md) | Domain terms. |

## From proposal to release

1. **Shape the request.** Review the proposed scope and behavior with the owner in the discussion or issue. For a connection integration, cover the saved connection and resource selectors, package boundary, MCP tool inputs and outcomes, and Web UI behavior. If the type proposes changes, cover approval, retry behavior, history, and guarantees required from the backend.
2. **Record the initial acceptance.** Once the owner accepts the request, use the next number in `docs/specs/`. Record the acceptance date, agreed behavior, examples, acceptance cases, and open dependencies or implementation choices. Add the request to this index.
3. **Split into tickets and finalize.** Create the initial implementation tickets and link them to the request. Give each ticket a deliverable and acceptance criteria, and record prerequisites as [issue dependencies](../agents/issue-tracker.md#conventions). Record the tracking issue link and finalization date in the request as part of the split. Preserve the file as written after that point.
4. **Record later changes in ADRs.** A later decision that changes the accepted request goes in `docs/adr/`. Link the ADR to the finalized request and update the affected tickets to reference the decision. Keep ordinary delivery details and progress in GitHub issues.
5. **Document what ships.** Update the README, implementation design, tool schemas, and companion skills as applicable. Link the delivery from the tracking issue.

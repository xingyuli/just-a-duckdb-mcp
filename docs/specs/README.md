# Accepted feature requests

`docs/specs/` records accepted feature requests. Each file captures the agreed scope and behavior for the first release and serves as the reference for its implementation tickets.

| Feature request | Accepted | Initial ticket split |
| --- | --- | --- |
| [0001 Nacos config approvals](0001-nacos-config-approvals.md) | 2026-12-29 | 2026-12-30 · [#16](https://github.com/xingyuli/just-a-duckdb-mcp/issues/16) |

## Document roles

| Document | Owns |
| --- | --- |
| `docs/specs/NNNN-name.md` | The agreed first-release behavior, examples, acceptance cases, and tracking issue link. |
| [GitHub issues](../agents/issue-tracker.md) | Work items, dependencies, delivery progress, and implementation decisions. |
| [README](../../README.md), [implementation design](../design.md), and companion skills | Setup, architecture, and workflows for the running implementation. Tool schemas describe the available MCP arguments. |
| [ADRs](../adr/) | Architecture decisions and post-release changes to shipped feature requirements. |
| [Glossary](../../GLOSSARY.md) | Domain terms. |

## From proposal to release

1. **Shape the request.** Review the proposed scope and behavior with the owner in the discussion or issue. For a connection integration, cover the saved connection and resource selectors, package boundary, MCP tool inputs and outcomes, and Web UI behavior. If the type proposes changes, cover approval, retry behavior, history, and guarantees required from the backend.
2. **Record the initial acceptance.** Once the owner accepts the request, use the next number in `docs/specs/`. Record the acceptance date, agreed behavior, examples, acceptance cases, and open dependencies or implementation choices. Add the request to this index.
3. **Split into tickets.** Create the initial implementation tickets and link them to the request. Give each ticket a deliverable and acceptance criteria, and record prerequisites as [issue dependencies](../agents/issue-tracker.md#conventions). Record the split date and tracking issue link in the request.
4. **Revise the spec during first-release implementation.** Record agreed corrections to first-release behavior directly in the feature request. Update its examples, acceptance cases, and affected tickets together. Keep ordinary delivery details and progress in GitHub issues.
5. **Document the first release.** Record the release in the request and preserve the spec as the record of what shipped. Update the README, implementation design, tool schemas, and companion skills as applicable. Link the delivery from the tracking issue.
6. **Record post-release changes in ADRs.** When a decision changes shipped behavior, record it in `docs/adr/`. Link the ADR to the shipped request and update the affected tickets to reference the decision.

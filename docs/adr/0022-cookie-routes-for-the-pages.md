# Browser routes use the session cookie and MCP tools use bearer auth

The browser obtains a cookie through `POST /api/login`. The JSON routes for connections, tokens, approvals, and route discovery require that cookie. Each MCP tool reads its token from the HTTP `Authorization: Bearer <token>` header.

| Page | JSON routes |
| --- | --- |
| Sign-in | `POST /api/login`, `POST /api/logout`, `GET /api/check` |
| Connections | `GET` and `POST /api/connections`, `PATCH` and `DELETE /api/connections/{id}`, `POST /api/connections/test`, `POST /api/connections/resources` |
| Tokens | `GET` and `POST /api/tokens`, `PATCH /api/tokens/{id}` to rename, `POST /api/tokens/{id}/revoke`, `DELETE /api/tokens/{id}` for revoked tokens |
| Approvals | `GET /api/approvals`, `GET /api/approvals/{id}`, `POST /api/approvals/{id}/decision` with `action` set to `approve`, `reject`, or `ignore` |
| Routes | `GET /api/routes` for registered paths and methods, plus `GET /openapi.json` for descriptions where available |

The Connections page receives the password environment variable name. The Tokens page receives the token secret on creation and displays it once. Database script decisions require a pending script, and Ignore also requires an open `database_propose_change` call.

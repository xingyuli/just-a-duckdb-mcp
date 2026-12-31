# Browser routes use the session cookie and MCP tools use bearer auth

The browser obtains a cookie through `POST /api/login`. The JSON routes for connections, tokens, scripts, and route discovery require that cookie. Each MCP tool reads its token from the HTTP `Authorization: Bearer <token>` header.

| Page | JSON routes |
| --- | --- |
| Sign-in | `POST /api/login`, `POST /api/logout`, `GET /api/check` |
| Connections | `GET` and `POST /api/connections`, `PATCH /api/connections/{id}`, `POST /api/connections/test` |
| Tokens | `GET` and `POST /api/tokens`, `PATCH /api/tokens/{id}` to rename, `POST /api/tokens/{id}/revoke`, `DELETE /api/tokens/{id}` for revoked tokens |
| Scripts | `GET /api/scripts`, `POST /api/scripts/{id}/approve`, `POST /api/scripts/{id}/reject`, `POST /api/scripts/{id}/ignore` |
| Routes | `GET /api/routes` for registered paths and methods, plus `GET /openapi.json` for descriptions where available |

The Connections page receives the password environment variable name. The Tokens page receives the token secret on creation and displays it once. Database script decisions require a pending script, and Ignore also requires an open `database_propose_change` call.

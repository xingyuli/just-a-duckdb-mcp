# DuckDB MCP

DuckDB MCP runs SQL against saved MySQL connections through DuckDB. An MCP client can list connections, run read scripts, and submit write scripts. A person reviews pending scripts in the local Web UI and decides whether to run them.

Both run modes require [uv](https://docs.astral.sh/uv/), Python 3.12, Node.js with npm, and access to a MySQL database. The project pins DuckDB 2.0.1.

Both launchers listen on `127.0.0.1:8000` by default. Set `CATALOG`, `PORT`, or `UV_ENV_FILE` to override the defaults. Give the launchers different ports to run both at once.

Set `UI_PASSWORD` in the environment file to use the same Web UI password across restarts. If it is unset, the service generates a password and prints it at startup. Each saved connection specifies the environment variable that holds its MySQL password.

## Dev Run

Use Dev with your development connections. Create a private `~/.duckdb_mcp/dev.env` with your own values for the variables below.

```dotenv
UI_PASSWORD='replace-with-a-ui-password'
MYSQL_DEV_PASSWORD='replace-with-your-mysql-password'
```

```sh
npm ci --prefix frontend
./start-dev.sh
```

`start-dev.sh` builds the frontend on each launch and loads `dev.env` if present. The default catalog at `~/.duckdb_mcp/duckdb_mcp_dev.duckdb` keeps saved connections, tokens, and script history across restarts. The Web UI uses a lavender theme and displays **Development environment**.

For a fresh catalog, run `./start-dev.sh --temp`. This takes precedence over `CATALOG` and removes the temporary catalog when the launcher exits normally.

## Live (Production) Run

Use Live with your production connections. Create a private `~/.duckdb_mcp/live.env` with your own values for the variables below.

```dotenv
UI_PASSWORD='replace-with-a-ui-password'
MYSQL_LIVE_PASSWORD='replace-with-your-mysql-password'
```

Build the frontend from the checkout. If `start-dev.sh` already built it from the current frontend sources, run `./start.sh` directly.

```sh
npm ci --prefix frontend
npm run build --prefix frontend
./start.sh
```

`start.sh` serves the existing frontend build and loads `live.env` if present. The default catalog at `~/.duckdb_mcp/duckdb_mcp_live.duckdb` keeps saved connections, tokens, and script history across restarts. The Web UI uses a navy theme and displays **Live environment**.

## Set up the Web UI and MCP client

1. Open the [Web UI](http://127.0.0.1:8000/login) and sign in with the startup password.
2. In **Connections**, create a MySQL connection with a name, host, username, and allowed databases. The port defaults to 3306. Set **Password env var** to the variable you configured for the connection, such as `MYSQL_DEV_PASSWORD` or `MYSQL_LIVE_PASSWORD`, then use **Test** and **Create**. Set **Readonly** for connections you intend to use for reads only. Mark a production connection with **Prod**.
3. In **Tokens**, choose **New token** and copy the secret when it appears. The UI displays it once. A general token needs only a name. To name a checkout, add its path under **Projects**, then choose **Project token** and that project. Export the secret as `DUCKDB_MCP_TOKEN` in the environment that launches your MCP client.

In Codex, add this entry to your user-level `~/.codex/config.toml`, then open a new Codex session. The tool timeout gives a waiting `execute` call time for Web UI review. See [Codex configuration](https://learn.chatgpt.com/docs/config-file/config-basic) and [MCP settings](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

```toml
[mcp_servers.duckdb-mcp]
url = "http://127.0.0.1:8000/mcp"
bearer_token_env_var = "DUCKDB_MCP_TOKEN"
tool_timeout_sec = 930
```

Other MCP clients can use the same Streamable HTTP URL and send `Authorization: Bearer <token>` with tool calls. Adjust the URL if you changed the port. **Routes** in the Web UI lists the registered server paths and methods.

## Run a read

Call `list_connections` with no arguments to get the saved IDs, names, allowed databases, and `readonly` and `prod` flags. Use the returned ID in `connection_ids` and the saved name in SQL. Table references use [`connection.database.table`](docs/adr/0002-three-part-table-names.md).

For a connection named `dev_mysql` with an allowed database named `scratch_dev`, these are the arguments to `query`.

```json
{
  "sql": "SHOW TABLES FROM dev_mysql.scratch_dev",
  "connection_ids": ["<dev_mysql connection ID>"]
}
```

Use `query` for one read statement at a time. To join allowed databases on the same connection, qualify each table with the saved connection and database names. The result contains `rows`, `truncated`, and the SQL DuckDB ran. The service caps the returned rows at 1,000. See [read result limits](docs/adr/0006-cap-reads-by-wrapping.md).

## Submit, approve, and verify a write

1. Use `list_connections` to choose a disposable dev target with `readonly: false` and `prod: false`. Use an unused table name and a synthetic row. The example assumes the MySQL user has permission to create the table and insert into it.
2. Call `execute` with the following arguments, substituting the saved connection name, database, and ID. Keep the call open while the script is awaiting approval.

   ```json
   {
     "sql": "CREATE TABLE dev_mysql.scratch_dev.mcp_smoke_01 (id INTEGER PRIMARY KEY, marker VARCHAR(64) NOT NULL);\nINSERT INTO dev_mysql.scratch_dev.mcp_smoke_01 (id, marker) VALUES (1, 'approval-smoke');",
     "connection_ids": ["<dev_mysql connection ID>"]
   }
   ```

3. Open or refresh [Scripts](http://127.0.0.1:8000/scripts). Click **Review** on the pending script to see the full SQL and any production warning. Click **Approve and run** when the SQL matches your intent. The dialog also offers **Reject** with a reason and **Ignore** while the call is waiting. For completed scripts, open **View details** to inspect the recorded SQL and outcome.
4. Wait for `execute` to return `APPROVED`. Then call `query` independently against the same connection. Expect the row `[1, "approval-smoke"]`.

   ```json
   {
     "sql": "SELECT id, marker FROM dev_mysql.scratch_dev.mcp_smoke_01 WHERE id = 1",
     "connection_ids": ["<dev_mysql connection ID>"]
   }
   ```

The service waits up to 15 minutes for a decision. If the client times out, check **Scripts** before resubmitting. A script can run successfully even if the client misses the response, and a [later statement can fail after an earlier one has already run](docs/adr/0008-approved-script-runs-as-written.md).

## Development

```sh
uv run pytest
npm run build --prefix frontend
```

For frontend development, keep the backend running on port 8000 and run `npm run dev --prefix frontend`. See the [implementation design](docs/design.md) and [glossary](GLOSSARY.md).

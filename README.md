# DuckDB MCP

DuckDB MCP runs SQL against saved MySQL connections through DuckDB and reads existing configs on saved Nacos connections. An MCP client can submit a SQL write script or a replacement for one Nacos config. A person reviews and approves either change in the local Web UI.

Profiles require [uv](https://docs.astral.sh/uv/), Python 3.12, and Node.js with npm. You also need access to the MySQL server or Nacos deployment you plan to use. The project pins DuckDB 2.0.1.

`./cli.sh PROFILE COMMAND` reads [`profile.toml`](profile.toml). The shipped profiles are `debug` and `live`. Add a profile there to run another process with its own catalog, env file, port, and theme. `PORT`, `CATALOG`, and `UV_ENV_FILE` override one launch. `debug` and `live` both use port 8000 until you change `profile.toml`.

Set `UI_PASSWORD` in the profile's env file to use the same Web UI password across restarts. If it is unset, the service generates a password and prints it at startup. Each saved connection specifies the environment variable that holds its MySQL or Nacos password.

## Work with an agent

Two personal skills in [xingyuli/skills](https://github.com/xingyuli/skills) cover this service. Give the skill file to your agent.

- Run [setup-duckdb-mcp](https://github.com/xingyuli/skills/blob/main/skills/personal/setup-duckdb-mcp/SKILL.md) to start the live service. The skill points to this README for connection and MCP client setup.
- Give your agent [use-duckdb-mcp](https://github.com/xingyuli/skills/blob/main/skills/personal/use-duckdb-mcp/SKILL.md) to discover saved MySQL and Nacos connections, submit changes for review, and verify the result.

## Debug

Use debug with your development connections. Create a private `~/.duckdb_mcp/debug.env` with your own values for the variables below.

```dotenv
UI_PASSWORD='replace-with-a-ui-password'
MYSQL_DEV_PASSWORD='replace-with-your-mysql-password'
```

```sh
npm ci --prefix frontend
./cli.sh debug start --build
```

`./cli.sh debug start` runs in the foreground and loads `debug.env` if present. It serves the existing frontend build. `--build` runs `npm run build` first. The catalog at `~/.duckdb_mcp/duckdb_mcp_debug.duckdb` keeps saved connections, tokens, and script history across restarts. The Web UI uses the pebble theme and shows **DEBUG** in the corner.

For a fresh catalog, run `./cli.sh debug start --temp`. This ignores `CATALOG` and removes the temporary catalog when the launcher exits.

## Live

Use live with your production connections. Create a private `~/.duckdb_mcp/live.env` with your own values for the variables below.

```dotenv
UI_PASSWORD='replace-with-a-ui-password'
MYSQL_LIVE_PASSWORD='replace-with-your-mysql-password'
```

```sh
npm ci --prefix frontend
./cli.sh live start --build
./cli.sh live status
./cli.sh live restart --build
./cli.sh live stop
```

`./cli.sh live start` runs in the background and loads `live.env` if present. `--build` runs `npm run build` before the process starts or replaces a running one. The pid file is `~/.duckdb_mcp/duckdb_mcp_live.pid` and the log is `~/.duckdb_mcp/duckdb_mcp_live.log`. The catalog at `~/.duckdb_mcp/duckdb_mcp_live.duckdb` keeps saved connections, tokens, and script history across restarts. The Web UI uses the ruby theme and shows **LIVE** in the corner.

## Set up the Web UI and MCP client

1. Open the [Web UI](http://127.0.0.1:8000/login) and sign in with the startup password.
2. In **Connections**, choose **New connection** and select the connection type.
   - For **Database (MySQL)**, enter a name, host, username, and allowed databases. The port defaults to 3306. Set **Password env var** to the variable you configured for the connection, such as `MYSQL_DEV_PASSWORD`, then use **Test** and **Create**.
   - For **Nacos**, set the account password in the profile's env file and restart the service so it can load it. Enter a name, the **Nacos Console endpoint**, the username, and the **Password env var** name, such as `NACOS_DEV_PASSWORD`. Use **Load namespaces**, select the allowed rows by name and ID, and choose **Create**. For publishing, also follow [Enable Nacos publishing](#enable-nacos-publishing).

   Set **Readonly** for connections you intend to use for reads only. Mark production connections with **Prod**.
3. In **Tokens**, choose **New token** and copy the secret when it appears. The UI displays it once. A general token needs only a name. To name a checkout, add its path under **Projects**, then choose **Project token** and that project. Export the secret as `DUCKDB_MCP_TOKEN` in the environment that launches your MCP client.

In Codex, add this entry to your user-level `~/.codex/config.toml`, then open a new Codex session. The tool timeout gives a waiting proposal call time for Web UI review. See [Codex configuration](https://learn.chatgpt.com/docs/config-file/config-basic) and [MCP settings](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).

```toml
[mcp_servers.duckdb-mcp]
url = "http://127.0.0.1:8000/mcp"
bearer_token_env_var = "DUCKDB_MCP_TOKEN"
tool_timeout_sec = 930
```

Other MCP clients can use the same Streamable HTTP URL and send `Authorization: Bearer <token>` with tool calls. Adjust the URL if you changed the port. **Routes** in the Web UI lists the registered server paths and methods.

## Discover connections and tools

Call `list_connections` with no arguments to get saved IDs, names, connection types, allowed resources, and `readonly` and `prod` flags. A `database` connection reports its engine (`mysql`) and allowed databases. A `nacos` connection reports each allowed namespace's name and ID. The MCP server advertises its tool descriptions, required arguments, and field descriptions in `tools/list`.

## Read MySQL

Use `database_read` for one read statement at a time. Pass saved IDs in `connection_ids` and qualify tables by saved name as [`connection.database.table`](docs/adr/0002-three-part-table-names.md).

For a connection named `dev_mysql` with an allowed database named `scratch_dev`, call `database_read` with these arguments.

```json
{
  "connection_ids": ["<dev_mysql connection ID>"],
  "request": {"sql": "SHOW TABLES FROM dev_mysql.scratch_dev"}
}
```

To join allowed databases on the same connection, qualify each table with the saved connection and database names and include the connection ID once. The result contains `rows`, `truncated`, and the SQL DuckDB ran. The service caps the returned rows at 1,000. See [read result limits](docs/adr/0006-cap-reads-by-wrapping.md).

## Submit, approve, and verify a write

1. Use `list_connections` to choose a disposable dev target with `readonly: false` and `prod: false`. Use an unused table name and a synthetic row. The example assumes the MySQL user has permission to create the table and insert into it.
2. Call `database_propose_change` with the following arguments, substituting the saved connection name, database, and ID. Keep the call open while the script is awaiting approval.

   ```json
   {
     "connection_ids": ["<dev_mysql connection ID>"],
     "request": {
       "sql": "CREATE TABLE dev_mysql.scratch_dev.mcp_smoke_01 (id INTEGER PRIMARY KEY, marker VARCHAR(64) NOT NULL);\nINSERT INTO dev_mysql.scratch_dev.mcp_smoke_01 (id, marker) VALUES (1, 'approval-smoke');"
     }
   }
   ```

3. Open [Approvals](http://127.0.0.1:8000/approvals). Click **Review** on the pending script to see the full SQL and any production warning. Click **Approve and run** when the SQL matches your intent. The dialog also offers **Reject** with a reason and **Ignore** while the call is waiting. For completed scripts, open **View details** to inspect the recorded SQL and outcome.
4. Wait for `APPROVED`, then call `database_read` independently against the same connection. Expect the row `[1, "approval-smoke"]`.

   ```json
   {
     "connection_ids": ["<dev_mysql connection ID>"],
     "request": {"sql": "SELECT id, marker FROM dev_mysql.scratch_dev.mcp_smoke_01 WHERE id = 1"}
   }
   ```

The service waits up to 15 minutes for a decision. If the client times out or the script fails, check **Approvals** and read the affected rows before considering a retry. A later statement can fail after an earlier one has already run. See [approved script execution](docs/adr/0008-approved-script-runs-as-written.md).

Existing MCP clients can still call `query` and `execute` with the legacy top-level `sql` and `connection_ids` arguments. They use the same MySQL connections and approval queue.

## Enable Nacos publishing

The verified deployment runs the official Nacos 3.0.3 Linux ARM64 image in standalone mode with embedded Derby and built-in Nacos authentication. The image digest is `sha256:a223937902d4292e49ce6bcca8c9d47d29d508075b7f7c6ba98e1a34ff9c3f3b` for `nacos/nacos-server:v3.0.3`. Enable authentication and set `nacos.core.auth.admin.enabled=true` on Nacos. Give the saved account read and write permission for the intended namespace, such as `rw` on `<namespace-id>:*:*`. The verified path publishes ordinary unencrypted configs through the stock v3 Admin HTTP API. See [stock Nacos verification](https://github.com/xingyuli/just-a-duckdb-mcp/issues/19#issuecomment-8212810992).

Save the Nacos connection with **Readonly** off, then use `list_connections` to find its ID. Add `NACOS_PUBLISH_DEPLOYMENTS` to the same profile's env file and restart DuckDB MCP. Replace the example key with the saved ID and set both URLs to the same Nacos deployment. The `console_endpoint` must match the saved **Nacos Console endpoint**. The `admin_endpoint` uses the standard `/nacos` path. The following example uses the verified loopback ports.

```dotenv
NACOS_PUBLISH_DEPLOYMENTS='{"<saved Nacos connection ID>":{"profile":"nacos-3.0.3-arm64-derby-admin-http","console_endpoint":"http://127.0.0.1:8080","admin_endpoint":"http://127.0.0.1:8848/nacos"}}'
```

Only configured, verified deployments can publish. Connections to other deployments can still read allowed configs through the Nacos v3 Console API.

## Read and replace an existing Nacos config

1. Use `list_connections` to choose a Nacos connection and an allowed namespace. For a smoke test, choose a disposable namespace and an existing test config. Call `nacos_read_config` with the exact namespace ID, group, and data ID. Specify `public` and `DEFAULT_GROUP` explicitly when they are the target.

   ```json
   {
     "connection_id": "<saved Nacos connection ID>",
     "request": {
       "namespace_id": "<allowed disposable namespace ID>",
       "group": "DEFAULT_GROUP",
       "data_id": "application.yaml"
     }
   }
   ```

2. Use the returned `content` to draft the edit and pass the returned opaque `baseline` to `nacos_propose_config_change`. Send the complete replacement, including its formatting. This example assumes the existing config contains these two settings and changes the timeout from 30 to 45. Keep the call open for review.

   ```json
   {
     "connection_id": "<saved Nacos connection ID>",
     "request": {
       "baseline": "<baseline from nacos_read_config>",
       "content": "timeout_seconds: 45\nretries: 3\n"
     }
   }
   ```

3. In **Approvals**, select **Review** on the Nacos proposal. Check the exact target and content diff, then choose **Approve and publish**, **Reject**, or **Ignore**. Approval must begin within 15 minutes. **View details** for a completed proposal shows metadata such as the target, submitting token, and outcome. The approval detail shows a content diff only while the proposal is waiting for review.
4. After `PUBLISHED`, call `nacos_read_config` again for the same target and compare the exact content. If the call times out or reports `OUTCOME_UNKNOWN`, check **Approvals**, reread the config, and inspect Nacos history before deciding whether to submit again.

Approval rereads the exact config and compares its record ID and digest with the reviewed baseline. If the final read sees a deletion, it returns `STALE` with `CONFIG_MISSING`. If it sees a different record ID or digest, it returns `STALE` with `BASELINE_MISMATCH`. Both cases send zero publish requests. For a digest or record mismatch, read the current target and reapply the intended edit to a fresh baseline if the change is still wanted. Stop the replacement workflow if the config is missing.

If the final read matches, DuckDB MCP sends one compare-and-swap (CAS) publish using the reviewed digest. The final read and publish are separate operations. In that interval, stock Nacos can recreate a deleted config or update a replacement record with the same digest. An explicit CAS conflict returns `STALE` with `BASELINE_MISMATCH` and leaves the competing value in place. See the [Nacos publishing contract](docs/specs/0001-nacos-config-approvals.md#nacos-publishing-contract).

## Development

```sh
uv run pytest
npm run build --prefix frontend
```

For frontend development, keep the backend running on port 8000 and run `npm run dev --prefix frontend`. See the [implementation design](docs/design.md) and [glossary](GLOSSARY.md).

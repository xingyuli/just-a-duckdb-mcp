# Use Nacos with DuckDB MCP

Connect DuckDB MCP to the Nacos Console URL you already use. DuckDB MCP uses that URL to read configs and publish approved replacements.

## Merged and independent Console deployments

| Nacos deployment | How it works | DuckDB MCP support |
| --- | --- | --- |
| **Merged** (`-d merged`) | One Nacos process runs the Console and the server. The Console calls the config service inside that process. | Supported. Use the existing Console URL. |
| **Independent Console** (`-d console` with `-d server`) | A separate Console process forwards requests to a Nacos server. | Outside the supported scope. The Nacos 3.0.3 independent Console drops the compare-and-swap digest when it forwards a publish. |

Deployment mode describes how the Console and server are packaged. Startup mode describes whether the server runs standalone (`-m standalone`) or in a cluster. Even in merged mode, Nacos can listen on separate Console and server ports. The default Console port is `8080`. Use the Console URL reachable from DuckDB MCP, including any proxy URL your deployment uses. See the official [Nacos 3.0 deployment overview](https://nacos.io/en/docs/v3.0/manual/admin/deployment/deployment-overview/) and [independent Console deployment guide](https://nacos.io/en/docs/v3.0/manual/admin/deployment/deployment-independent/).

To identify the deployment, check the startup setting `nacos.deployment.type` or the `-d` startup argument. `GET /v3/console/server/state` reports the release and startup mode. On Nacos 3.0.3, only merged mode registers `GET /v1/console/server/state`. A valid state response or a Nacos 410 deprecation response naming `/v3/console/server/state` confirms the merged controller is present. [Nacos 3.0.3 state controller](https://github.com/alibaba/nacos/blob/3.0.3/console/src/main/java/com/alibaba/nacos/console/controller/ServerStateController.java#L47-L71)

## Connect to the Nacos Console

1. Use a Nacos account with read permission on each intended namespace. For publishing, give it write permission in those namespaces too, for example `rw` on `<namespace-id>:*:*` with Nacos's built-in authorization. Keep `nacos.core.auth.console.enabled=true`. See the official [Nacos authorization guide](https://nacos.io/en/docs/v3.0/manual/admin/auth/) and [Nacos Console API reference](https://nacos.io/en/docs/v3.0/manual/admin/console-api/).
2. Make the account password available to the DuckDB MCP profile, for example as `NACOS_DEV_PASSWORD` in its env file. Restart DuckDB MCP if it still needs to load that credential. [DuckDB MCP profile setup](../README.md#debug)
3. In **Connections**, choose **New connection** and select **Nacos**. Enter the name, **Nacos Console endpoint**, username, and **Password env var**. Choose **Test** to verify the account and check whether the Console runs in a supported merged deployment. Choose **Load namespaces**, select the allowed namespaces by name and ID, then choose **Create**.
4. Leave **Readonly** off if you want to approve config changes, and use **Prod** to mark a production connection. An existing compatible connection can use its saved URL, credentials, and allowed namespaces for publishing. The workflow needs no publishing environment variable or Admin URL.

## Read and replace an existing Nacos config

1. Use `list_connections` to find the saved connection ID and allowed namespace. For a smoke test, use an existing config in a disposable namespace. Call `nacos_read_config` with the exact namespace ID, group, and data ID. Supply `public` and `DEFAULT_GROUP` explicitly when they are the target.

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

2. Draft an edit from the returned `content`. Call `nacos_propose_config_change` with the opaque `baseline` from the read and the complete replacement, including its formatting. The example assumes the test config has the two settings shown and changes the timeout from 30 to 45. Keep the call open through review and execution.

   ```json
   {
     "connection_id": "<saved Nacos connection ID>",
     "request": {
       "baseline": "<baseline from nacos_read_config>",
       "content": "timeout_seconds: 45\nretries: 3\n"
     }
   }
   ```

3. In **Approvals**, select **Review**. Check the exact target and content diff, then choose **Approve and publish**, **Reject**, or **Ignore**. Approval must begin within 15 minutes of submission. After approval, **Approvals** shows the proposal while it runs. **View details** shows the target, submitting token, and recorded outcome.
4. When the MCP call returns `status: FINISHED` and `outcome: SUCCEEDED`, call `nacos_read_config` again for the same target and check the exact replacement content.

| Result | What to do |
| --- | --- |
| `NOT_APPLIED` with `PUBLISH_UNAVAILABLE` | Check that the saved URL reaches a supported merged deployment with Console authentication enabled. The verified Console publish path covers ordinary unencrypted configs on standalone Nacos 3.0.3 with MySQL or embedded Derby. If you use a proxy, check that the legacy state path reaches the merged Console and that the proxy preserves the `casMd5` request header. |
| `NOT_APPLIED` with `BASELINE_MISMATCH` | Read the config again. If the change is still wanted, reapply it to the current content and submit a new proposal with the fresh baseline. |
| `NOT_APPLIED` with `CONFIG_MISSING` | Stop the replacement workflow. The exact config was missing at the final read. |
| `UNKNOWN` or a client timeout | Check **Approvals**, reread the config, and check Nacos history before deciding whether to submit again. |

Approval compares the record ID and digest in a final read, then sends one compare-and-swap publish with the reviewed digest. Between the final read and the write, stock Nacos can recreate a config that was deleted or update a replacement record with the same digest. See the [Nacos publishing contract](specs/0001-nacos-config-approvals.md#nacos-publishing-contract) for compare-and-swap behavior and the [shared proposal lifecycle](adr/0031-shared-proposal-lifecycle.md) for statuses and outcomes.

# A run and the catalog are two modules

The run module owns a short-lived in-memory DuckDB, temporary secrets, the MySQL attachments, SQL execution, and capped results. The catalog module owns saved connections, script records, and token hashes on the long-lived `duckdb_mcp` connection. The MCP adapter checks the bearer token and tool arguments before it dispatches a read or stores a write script. The browser's JSON adapter checks the cookie and dispatches the stored SQL after approval. The two modules keep connection and run behavior in one place for both adapters.

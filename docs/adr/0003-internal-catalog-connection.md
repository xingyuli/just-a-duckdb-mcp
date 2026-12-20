# The catalog file has one internal connection

The service opens the parameterized `.duckdb` file once and calls that connection `duckdb_mcp`. It is not a saved connection, it is absent from `list_connections`, and agent SQL cannot name it. Attaching that file into every script would give the agent a second path to connection rows, scripts, and token hashes, and it would open the file once per call.

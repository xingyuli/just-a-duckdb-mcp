# Catalog, run, api, and tools are four packages

`src/duckdb_mcp/catalog/` owns the catalog file. `src/duckdb_mcp/run/` owns a memory run. `src/duckdb_mcp/api/` is the JSON adapter and checks the cookie. `src/duckdb_mcp/tools/` holds `list_connections`, `query`, and `execute`, checks the bearer token, and validates tool arguments. `src/duckdb_mcp/app.py` assembles the host and mounts the adapters. The separation keeps catalog access and SQL execution available to both adapters through shared interfaces. See [modules and interfaces](../design.md#modules-and-interfaces).

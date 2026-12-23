# A person starts the process with duckdb-mcp

The console script `duckdb-mcp --catalog PATH [--port 8000]` calls `duckdb_mcp.app:main`. The catalog path is required and the bind address is fixed at `127.0.0.1`. `startup-dev.sh` builds the frontend and invokes that command with the launcher defaults or the values of `CATALOG` and `PORT`. It uses `~/.config/duckdb-mcp/dev.env` when the file exists and `UV_ENV_FILE` is unset.

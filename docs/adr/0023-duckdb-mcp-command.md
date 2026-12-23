# A person starts the process with duckdb-mcp

The console script `duckdb-mcp --catalog PATH [--port 8000]` calls `duckdb_mcp.app:main`. The catalog path is required and the bind address is fixed at `127.0.0.1`.

`start-dev.sh` builds the frontend and defaults to `duckdb_mcp_dev.duckdb` and `dev.env`. `start.sh` uses the existing frontend build and defaults to `duckdb_mcp_live.duckdb` and `live.env`. Both keep their defaults under `~/.duckdb_mcp/` and honor `CATALOG`, `PORT`, and `UV_ENV_FILE` overrides. The dev launcher's `--temp` flag takes precedence over `CATALOG` and creates a fresh catalog for one run.

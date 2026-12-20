# A person starts the process with `duckdb-mcp`

The command is `duckdb-mcp --catalog PATH [--port 8000]`. The console script calls `duckdb_mcp.app:main`. `--catalog` is required. `--port` defaults to 8000. There is no flag for the bind address, which stays `127.0.0.1`. `UI_PASSWORD` stays an environment variable. The other choice was catalog path and port as environment variables.

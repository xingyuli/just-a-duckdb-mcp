# A person starts the process with duckdb-mcp

The console script `duckdb-mcp --catalog PATH --theme pebble|ruby --profile NAME [--port 8000]` calls `duckdb_mcp.app:main`. The catalog, theme, and profile are required. The port defaults to 8000. The bind address is fixed at `127.0.0.1`.

`cli.sh` reads `profile.toml` beside it. The profile name is the first argument and the command is the second: `start`, `stop`, `status`, or `restart`. The name `debug` runs in the foreground. Every other profile is one daemon. Its pid file is `~/.duckdb_mcp/duckdb_mcp_<profile>.pid` and its log is `duckdb_mcp_<profile>.log`. The log rotates at 5 MiB and keeps five history files.

The shipped `debug` profile uses `debug.env`, `duckdb_mcp_debug.duckdb`, port 8000, and the pebble theme. The shipped `live` profile uses `live.env`, `duckdb_mcp_live.duckdb`, port 8000, and the ruby theme. A relative path is under `~/.duckdb_mcp/`. An absolute path, or a path that starts with `~`, is used as given. `PORT`, `CATALOG`, and `UV_ENV_FILE` override one launch.

`--build` runs `npm run build --prefix frontend` before `start` or `restart`. A failed build leaves a running daemon in place. `--temp` is valid only for `./cli.sh debug start`. It ignores the profile catalog and `CATALOG`, and deletes the temporary catalog when that process exits.

`GET /api/theme` returns `{"theme": "ruby", "profile": "live"}`. The Web UI uses that theme for its colors and shows the profile name in uppercase in the corner. See ADR-0029.

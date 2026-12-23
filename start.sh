#!/bin/bash
# Start DuckDB MCP using an existing frontend build.
# Usage: [PORT=8000] [CATALOG=PATH] [UV_ENV_FILE=PATH] ./start.sh
#
# Defaults: port 8000, catalog ~/.duckdb_mcp/duckdb_mcp_live.duckdb, env ~/.duckdb_mcp/live.env

set -euo pipefail

cd "$(dirname "$0")"

data_dir="${HOME}/.duckdb_mcp"
if [[ -z "${CATALOG:-}" ]]; then
    mkdir -p -m 700 "${data_dir}"
    CATALOG="${data_dir}/duckdb_mcp_live.duckdb"
fi
PORT="${PORT:-8000}"

echo "Starting duckdb-mcp on http://127.0.0.1:${PORT}"
echo "Catalog: ${CATALOG}"
echo "UI:       http://127.0.0.1:${PORT}/login"
echo "MCP:      http://127.0.0.1:${PORT}/mcp"
echo "---"

live_env_file="${data_dir}/live.env"
if [[ -z "${UV_ENV_FILE:-}" && -f "${live_env_file}" ]]; then
    export UV_ENV_FILE="${live_env_file}"
fi

exec uv run duckdb-mcp --catalog "${CATALOG}" --port "${PORT}" --ui-environment live

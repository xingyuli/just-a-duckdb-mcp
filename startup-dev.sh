#!/bin/bash
# Build the frontend and start the DuckDB MCP service.
# Usage: ./build.sh [--port PORT] [--catalog PATH]
#
# Defaults: port 8000, catalog /tmp/duckdb-mcp-catalog.duckdb

set -euo pipefail

cd "$(dirname "$0")"

echo "=== Building frontend ==="
cd frontend
npm run build
cd ..

echo ""
echo "=== Starting service ==="

CATALOG="${CATALOG:-/tmp/duckdb-mcp-catalog.duckdb}"
PORT="${PORT:-8000}"

echo "Catalog: ${CATALOG}"
echo "UI:      http://127.0.0.1:${PORT}/login"
echo "MCP:     http://127.0.0.1:${PORT}/mcp"
echo "---"

# Set UI_PASSWORD in the private dev.env file for a persistent Web UI password.
dev_env_file="${HOME}/.config/duckdb-mcp/dev.env"
if [[ -z "${UV_ENV_FILE:-}" && -f "${dev_env_file}" ]]; then
    export UV_ENV_FILE="${dev_env_file}"
fi

exec uv run duckdb-mcp --catalog "${CATALOG}" --port "${PORT}"

#!/bin/bash
# Build the frontend and start the DuckDB MCP service.
# Usage: [PORT=8000] [CATALOG=PATH] [UV_ENV_FILE=PATH] ./start-dev.sh [--temp]
#
# Defaults: port 8000, catalog ~/.duckdb_mcp/duckdb_mcp_dev.duckdb, env ~/.duckdb_mcp/dev.env

set -euo pipefail

usage() {
    printf 'Usage: %s [--temp]\n' "${0##*/}"
    printf '  --temp  Use a fresh catalog in the system temporary directory.\n'
}

if (( $# > 1 )); then
    usage >&2
    exit 2
fi

case "${1:-}" in
    "") use_temp=false ;;
    --temp) use_temp=true ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac

cd "$(dirname "$0")"

echo "=== Building frontend ==="
cd frontend
npm run build
cd ..

echo ""
echo "=== Starting service ==="

data_dir="${HOME}/.duckdb_mcp"
if [[ "${use_temp}" == true ]]; then
    temp_dir="$(mktemp -d "${TMPDIR:-/tmp}/duckdb-mcp-dev.XXXXXX")"
    trap 'rm -rf -- "${temp_dir}"' EXIT
    CATALOG="${temp_dir}/duckdb_mcp_dev.duckdb"
elif [[ -z "${CATALOG:-}" ]]; then
    mkdir -p -m 700 "${data_dir}"
    CATALOG="${data_dir}/duckdb_mcp_dev.duckdb"
fi
PORT="${PORT:-8000}"

echo "Catalog: ${CATALOG}"
echo "UI:      http://127.0.0.1:${PORT}/login"
echo "MCP:     http://127.0.0.1:${PORT}/mcp"
echo "---"

# Set UI_PASSWORD in the private dev.env file for a persistent Web UI password.
dev_env_file="${data_dir}/dev.env"
if [[ -z "${UV_ENV_FILE:-}" && -f "${dev_env_file}" ]]; then
    export UV_ENV_FILE="${dev_env_file}"
fi

service_command=(uv run duckdb-mcp --catalog "${CATALOG}" --port "${PORT}" --ui-environment development)
if [[ "${use_temp}" == true ]]; then
    "${service_command[@]}"
else
    exec "${service_command[@]}"
fi

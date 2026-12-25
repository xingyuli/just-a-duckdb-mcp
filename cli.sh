#!/usr/bin/env bash
# Start, stop, and restart DuckDB MCP profiles declared in profile.toml.
# Usage: ./cli.sh PROFILE COMMAND [--build] [--temp]
#
# debug runs in the foreground. Every other profile is a daemon.
# Defaults live in profile.toml. PORT, CATALOG, and UV_ENV_FILE override one launch.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

DATA_DIR="${HOME}/.duckdb_mcp"
PROFILE_TOML="${ROOT}/profile.toml"
READY_TIMEOUT=60
STOP_TIMEOUT=15

PROFILE_AWK='
function trim(s) {
  gsub(/^[[:space:]]+|[[:space:]]+$/, "", s)
  return s
}
function fail(msg) {
  print msg > "/dev/stderr"
  aborted = 1
  exit 2
}
function finish_table() {
  if (current == "") return
  if (!seen_env) fail("Profile " current " is missing env_file.")
  if (!seen_catalog) fail("Profile " current " is missing catalog.")
  if (!seen_port) fail("Profile " current " is missing port.")
  if (!seen_theme) fail("Profile " current " is missing theme.")
  if (current == target) {
    found = 1
    out_env = val_env
    out_catalog = val_catalog
    out_port = val_port
    out_theme = val_theme
  }
}
BEGIN { current = ""; found = 0; aborted = 0 }
{
  line = $0
  sub(/\r$/, "", line)
  if (line ~ /^[[:space:]]*$/) next
  if (line ~ /^[[:space:]]*#/) next
  if (line ~ /^\[/) {
    finish_table()
    if (line !~ /^\[[a-z][a-z0-9-]*\]$/) fail("Invalid profile name in " line ".")
    name = line
    gsub(/^\[|\]$/, "", name)
    if (name in profiles) fail("Duplicate profile \"" name "\".")
    profiles[name] = 1
    current = name
    seen_env = seen_catalog = seen_port = seen_theme = 0
    val_env = val_catalog = val_port = val_theme = ""
    next
  }
  if (current == "") fail("Expected a profile table before: " line)
  eq = index(line, "=")
  if (eq == 0) fail("Invalid profile line: " line)
  key = trim(substr(line, 1, eq - 1))
  value = trim(substr(line, eq + 1))
  if (value ~ /^".*"$/) value = substr(value, 2, length(value) - 2)
  if (index(value, "\t") > 0) fail("Profile " current " value for " key " contains a tab.")
  if (key == "env_file") {
    if (seen_env) fail("Duplicate key env_file in profile " current ".")
    seen_env = 1
    val_env = value
  } else if (key == "catalog") {
    if (seen_catalog) fail("Duplicate key catalog in profile " current ".")
    seen_catalog = 1
    val_catalog = value
  } else if (key == "port") {
    if (seen_port) fail("Duplicate key port in profile " current ".")
    if (value !~ /^[0-9]+$/ || value + 0 < 1 || value + 0 > 65535) {
      fail("Profile " current " port must be an integer from 1 to 65535.")
    }
    seen_port = 1
    val_port = value + 0
  } else if (key == "theme") {
    if (seen_theme) fail("Duplicate key theme in profile " current ".")
    if (value != "lavender" && value != "navy") {
      fail("Profile " current " theme must be lavender or navy.")
    }
    seen_theme = 1
    val_theme = value
  } else {
    fail("Unknown key \"" key "\" in profile " current ".")
  }
}
END {
  if (aborted) exit 2
  finish_table()
  if (aborted) exit 2
  if (!found) exit 3
  printf "env_file\t%s\n", out_env
  printf "catalog\t%s\n", out_catalog
  printf "port\t%s\n", out_port
  printf "theme\t%s\n", out_theme
}
'

usage() {
  cat <<EOF
Usage: cli.sh PROFILE COMMAND [options]

Commands:
  start     Start the profile
  stop      Stop a daemon profile
  status    Show a daemon profile
  restart   Stop a daemon profile if it is running, then start it

Options:
  --build   Run npm run build before start or restart
  --temp    Fresh catalog for debug start, removed when that process exits

The profile names are declared in profile.toml.
EOF
  if [[ -f "$PROFILE_TOML" ]]; then
    printf 'Profiles:\n'
    list_profile_names | sed 's/^/  /'
  fi
}

list_profile_names() {
  awk '
    /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
    /^\[[a-z][a-z0-9-]*\]$/ {
      name = $0
      gsub(/^\[|\]$/, "", name)
      print name
    }
  ' "$PROFILE_TOML"
}

resolve_path() {
  local path="$1"
  if [[ "$path" == "~" ]]; then
    printf '%s\n' "$HOME"
  elif [[ "$path" == "~/"* ]]; then
    printf '%s/%s\n' "$HOME" "${path:2}"
  elif [[ "$path" == /* ]]; then
    printf '%s\n' "$path"
  else
    printf '%s/%s\n' "$DATA_DIR" "$path"
  fi
}

load_profile() {
  local parsed status key value
  if [[ ! -f "$PROFILE_TOML" ]]; then
    echo "Missing profile file: ${PROFILE_TOML}" >&2
    exit 2
  fi
  set +e
  parsed="$(awk -v target="$profile" "$PROFILE_AWK" "$PROFILE_TOML")"
  status=$?
  set -e
  if [[ "$status" -eq 3 ]]; then
    echo "Unknown profile: ${profile}" >&2
    echo "Profiles:" >&2
    list_profile_names | sed 's/^/  /' >&2
    exit 2
  fi
  if [[ "$status" -ne 0 ]]; then
    exit 2
  fi
  while IFS=$'\t' read -r key value; do
    case "$key" in
      env_file) env_file="$value" ;;
      catalog) catalog="$value" ;;
      port) port="$value" ;;
      theme) theme="$value" ;;
    esac
  done <<< "$parsed"
  env_file="$(resolve_path "$env_file")"
  catalog="$(resolve_path "$catalog")"
  if [[ -n "${PORT:-}" ]]; then
    port="$PORT"
  fi
  if [[ ! "$port" =~ ^[0-9]+$ ]]; then
    echo "Port must be an integer from 1 to 65535." >&2
    exit 2
  fi
  port=$((10#$port))
  if (( port < 1 || port > 65535 )); then
    echo "Port must be an integer from 1 to 65535." >&2
    exit 2
  fi
  if [[ "$temp" -eq 0 && -n "${CATALOG:-}" ]]; then
    catalog="$CATALOG"
  fi
}

apply_env_file() {
  if [[ -z "${UV_ENV_FILE:-}" && -f "$env_file" ]]; then
    export UV_ENV_FILE="$env_file"
  fi
}

ui_password_is_set() {
  local file=""
  if [[ "${UI_PASSWORD+x}" == "x" ]]; then
    return 0
  fi
  if [[ -n "${UV_ENV_FILE:-}" && -f "$UV_ENV_FILE" ]]; then
    file="$UV_ENV_FILE"
  elif [[ -f "$env_file" ]]; then
    file="$env_file"
  fi
  if [[ -n "$file" ]] && grep -E '^[[:space:]]*(export[[:space:]]+)?UI_PASSWORD=' "$file" >/dev/null; then
    return 0
  fi
  return 1
}

port_open() {
  (exec 3<>"/dev/tcp/127.0.0.1/$1") >/dev/null 2>&1
}

run_build() {
  if ! npm run build --prefix frontend; then
    echo "Frontend build failed." >&2
    exit 1
  fi
}

pid_file() {
  printf '%s/duckdb_mcp_%s.pid\n' "$DATA_DIR" "$profile"
}

log_file() {
  printf '%s/duckdb_mcp_%s.log\n' "$DATA_DIR" "$profile"
}

password_file() {
  printf '%s/duckdb_mcp_%s.password\n' "$DATA_DIR" "$profile"
}

read_pid() {
  local file
  file="$(pid_file)"
  if [[ -f "$file" ]]; then
    tr -d '[:space:]' < "$file"
  fi
}

pid_is_alive() {
  local pid="$1"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

listening_port() {
  local pid="$1" line
  if command -v lsof >/dev/null 2>&1; then
    line="$(lsof -nP -g "$pid" -a -iTCP -sTCP:LISTEN 2>/dev/null | awk 'NR > 1 { print $9; exit }')"
    if [[ "$line" =~ :([0-9]+)$ ]]; then
      printf '%s\n' "${BASH_REMATCH[1]}"
      return 0
    fi
  fi
  printf '%s\n' "$port"
}

ensure_data_dir() {
  mkdir -p -m 700 "$DATA_DIR"
  mkdir -p -- "$(dirname -- "$catalog")"
}

show_status() {
  local pid alive listen
  pid="$(read_pid || true)"
  printf 'profile: %s\n' "$profile"
  if pid_is_alive "$pid"; then
    listen="$(listening_port "$pid")"
    printf 'status: running\n'
    printf 'pid: %s\n' "$pid"
    printf 'port: %s\n' "$listen"
  else
    printf 'status: stopped\n'
  fi
  printf 'log: %s\n' "$(log_file)"
}

stop_profile() {
  local pid deadline file
  file="$(pid_file)"
  pid="$(read_pid || true)"
  if ! pid_is_alive "$pid"; then
    rm -f -- "$file" "$(password_file)"
    return 0
  fi
  kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  deadline=$((SECONDS + STOP_TIMEOUT))
  while (( SECONDS < deadline )); do
    if ! pid_is_alive "$pid"; then
      rm -f -- "$file" "$(password_file)"
      return 0
    fi
    sleep 0.2
  done
  kill -KILL -- "-${pid}" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
  sleep 0.2
  if pid_is_alive "$pid"; then
    echo "Profile ${profile} did not exit." >&2
    return 1
  fi
  rm -f -- "$file" "$(password_file)"
}

fail_start() {
  local pid
  pid="$(read_pid || true)"
  if pid_is_alive "$pid"; then
    kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    sleep 0.2
    if pid_is_alive "$pid"; then
      kill -KILL -- "-${pid}" 2>/dev/null || true
    fi
  fi
  rm -f -- "$(pid_file)" "$(password_file)"
  echo "Profile ${profile} failed to start." >&2
  if [[ -f "$(log_file)" ]]; then
    tail -n 40 "$(log_file)" >&2
  fi
  exit 1
}

print_generated_password() {
  local file
  file="$(password_file)"
  if [[ -s "$file" ]]; then
    cat -- "$file"
  fi
  rm -f -- "$file"
}

start_daemon() {
  local pid parsed deadline saw_port pw_file=""
  local running
  running="$(read_pid || true)"
  if pid_is_alive "$running"; then
    echo "Profile ${profile} is already running (pid ${running})." >&2
    exit 1
  fi
  rm -f -- "$(pid_file)"
  if [[ "$build" -eq 1 ]]; then
    run_build
  fi
  if port_open "$port"; then
    echo "Port ${port} is already in use." >&2
    exit 1
  fi
  ensure_data_dir
  apply_env_file
  if ! ui_password_is_set; then
    pw_file="$(password_file)"
    rm -f -- "$pw_file"
  fi
  set +e
  parsed="$(
    DUCKDB_MCP_ROOT="$ROOT" \
      DUCKDB_MCP_LOG="$(log_file)" \
      DUCKDB_MCP_CATALOG="$catalog" \
      DUCKDB_MCP_PORT="$port" \
      DUCKDB_MCP_THEME="$theme" \
      DUCKDB_MCP_PROFILE="$profile" \
      DUCKDB_MCP_PASSWORD_FILE="$pw_file" \
      uv run -- python -m duckdb_mcp.supervise --spawn
  )"
  local status=$?
  set -e
  if [[ "$status" -ne 0 ]]; then
    echo "Could not start the supervisor." >&2
    printf '%s\n' "$parsed" >&2
    exit 1
  fi
  pid="$(printf '%s\n' "$parsed" | tail -n 1 | tr -d '[:space:]')"
  if [[ ! "$pid" =~ ^[0-9]+$ ]]; then
    echo "Could not start the supervisor." >&2
    printf '%s\n' "$parsed" >&2
    exit 1
  fi
  (umask 077; printf '%s\n' "$pid" > "$(pid_file)")
  deadline=$((SECONDS + READY_TIMEOUT))
  saw_port=0
  while (( SECONDS < deadline )); do
    if ! pid_is_alive "$pid"; then
      fail_start
    fi
    if port_open "$port"; then
      saw_port=1
      break
    fi
    sleep 0.2
  done
  if [[ "$saw_port" -ne 1 ]]; then
    fail_start
  fi
  if [[ -n "$pw_file" ]]; then
    deadline=$((SECONDS + 2))
    while (( SECONDS < deadline )); do
      if [[ -s "$pw_file" ]]; then
        break
      fi
      sleep 0.1
    done
    print_generated_password
  fi
  printf 'pid: %s\n' "$pid"
  printf 'log: %s\n' "$(log_file)"
  printf 'UI:  http://127.0.0.1:%s/login\n' "$port"
  printf 'MCP: http://127.0.0.1:%s/mcp\n' "$port"
}

cleanup_temp() {
  if [[ -n "${temp_dir:-}" ]]; then
    rm -rf -- "$temp_dir"
  fi
}

start_debug() {
  if port_open "$port"; then
    echo "Port ${port} is already in use." >&2
    exit 1
  fi
  if [[ "$build" -eq 1 ]]; then
    run_build
  fi
  if [[ "$temp" -eq 1 ]]; then
    temp_dir="$(mktemp -d "${TMPDIR:-/tmp}/duckdb-mcp-debug.XXXXXX")"
    catalog="${temp_dir}/catalog.duckdb"
    trap cleanup_temp EXIT
    trap 'cleanup_temp; exit 1' INT TERM
  fi
  apply_env_file
  printf 'Catalog: %s\n' "$catalog"
  printf 'UI:      http://127.0.0.1:%s/login\n' "$port"
  printf 'MCP:     http://127.0.0.1:%s/mcp\n' "$port"
  if [[ "$temp" -eq 1 ]]; then
    uv run -- duckdb-mcp --catalog "$catalog" --port "$port" --theme "$theme" --profile "$profile"
  else
    exec uv run -- duckdb-mcp --catalog "$catalog" --port "$port" --theme "$theme" --profile "$profile"
  fi
}

start_profile() {
  if [[ "$profile" == "debug" ]]; then
    start_debug
  else
    start_daemon
  fi
}

restart_profile() {
  if [[ "$build" -eq 1 ]]; then
    if ! npm run build --prefix frontend; then
      echo "Frontend build failed." >&2
      exit 1
    fi
  fi
  if pid_is_alive "$(read_pid || true)"; then
    stop_profile || exit 1
  else
    rm -f -- "$(pid_file)"
  fi
  if port_open "$port"; then
    echo "Port ${port} is already in use." >&2
    exit 1
  fi
  build=0
  start_daemon
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ $# -lt 1 ]]; then
  usage >&2
  exit 2
fi

profile="$1"
shift

if [[ $# -lt 1 ]]; then
  usage >&2
  exit 2
fi

command="$1"
shift
build=0
temp=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --build) build=1 ;;
    --temp) temp=1 ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
  shift
done

case "$command" in
  start|stop|status|restart) ;;
  *)
    usage >&2
    exit 2
    ;;
esac

if [[ "$build" -eq 1 && "$command" != "start" && "$command" != "restart" ]]; then
  usage >&2
  exit 2
fi

if [[ "$temp" -eq 1 && ! ( "$profile" == "debug" && "$command" == "start" ) ]]; then
  usage >&2
  exit 2
fi

if [[ "$profile" == "debug" && "$command" != "start" ]]; then
  usage >&2
  exit 2
fi

if [[ ! "$profile" =~ ^[a-z][a-z0-9-]*$ ]]; then
  echo "Unknown profile: ${profile}" >&2
  if [[ -f "$PROFILE_TOML" ]]; then
    echo "Profiles:" >&2
    list_profile_names | sed 's/^/  /' >&2
  fi
  exit 2
fi

load_profile

case "$command" in
  start) start_profile ;;
  stop)
    stop_profile
    printf 'Profile %s is stopped.\n' "$profile"
    ;;
  status) show_status ;;
  restart) restart_profile ;;
esac

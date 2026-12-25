"""Tests for ticket #15 — cli.sh profiles, debug foreground, and the live daemon."""

import os
import signal
import socket
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "cli.sh"


def free_port() -> int:
    """Ask the OS for a free localhost port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def launcher_env(tmp_path: Path, port: int, **extra: str) -> dict[str, str]:
    """Environment that keeps catalogs and logs out of the real home directory."""
    env = os.environ.copy()
    env["HOME"] = str(tmp_path / "home")
    env["PORT"] = str(port)
    env.pop("UV_ENV_FILE", None)
    env.pop("UI_PASSWORD", None)
    env.pop("CATALOG", None)
    env.update(extra)
    return env


def run_cli(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run cli.sh and capture both streams."""
    return subprocess.run(
        [str(CLI), *args],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def wait_for_port(port: int, timeout: float = 30) -> None:
    """Wait until something accepts TCP connections on localhost."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise AssertionError(f"port {port} did not open")


def test_usage_and_profile_rules(tmp_path: Path):
    """Missing commands, debug verbs, and unknown profiles exit 2."""
    env = launcher_env(tmp_path, free_port())

    missing = run_cli([], env)
    assert missing.returncode == 2

    no_command = run_cli(["live"], env)
    assert no_command.returncode == 2

    debug_stop = run_cli(["debug", "stop"], env)
    assert debug_stop.returncode == 2

    temp_on_live = run_cli(["live", "start", "--temp"], env)
    assert temp_on_live.returncode == 2

    build_on_stop = run_cli(["live", "stop", "--build"], env)
    assert build_on_stop.returncode == 2

    unknown = run_cli(["nosuch", "start"], env)
    assert unknown.returncode == 2
    assert "debug" in unknown.stderr
    assert "live" in unknown.stderr
    assert "\n  test\n" not in unknown.stderr

    commented = run_cli(["test", "start"], env)
    assert commented.returncode == 2


def test_live_daemon_password_status_restart_and_stop(tmp_path: Path):
    """A live profile daemonizes, rotates nothing yet, and stop affects only that pid."""
    port = free_port()
    env = launcher_env(tmp_path, port)
    data_dir = tmp_path / "home" / ".duckdb_mcp"
    log_path = data_dir / "duckdb_mcp_live.log"
    pid_path = data_dir / "duckdb_mcp_live.pid"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "npm-ran"
    npm = bin_dir / "npm"
    npm.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    npm.chmod(0o755)

    try:
        started = run_cli(["live", "start"], env)
        assert started.returncode == 0, started.stderr + started.stdout
        lines = [line.strip() for line in started.stdout.splitlines() if line.strip()]
        password_lines = [
            line
            for line in lines
            if not line.startswith(("pid:", "log:", "UI:", "MCP:"))
        ]
        assert password_lines
        password = password_lines[0]
        assert f"http://127.0.0.1:{port}/login" in started.stdout
        assert password not in started.stderr
        wait_for_port(port)
        assert pid_path.is_file()
        assert oct(pid_path.stat().st_mode & 0o777) == "0o600"
        assert oct(data_dir.stat().st_mode & 0o777) == "0o700"
        assert log_path.is_file()
        assert oct(log_path.stat().st_mode & 0o777) == "0o600"
        assert password in log_path.read_text(encoding="utf-8")
        assert not (data_dir / "duckdb_mcp_live.password").exists()
        pid = pid_path.read_text(encoding="utf-8").strip()

        status = run_cli(["live", "status"], env)
        assert status.returncode == 0
        assert "status: running" in status.stdout
        assert f"pid: {pid}" in status.stdout
        assert f"port: {port}" in status.stdout
        assert str(log_path) in status.stdout

        blocked = run_cli(["live", "start", "--build"], env)
        assert blocked.returncode == 1
        assert "already running" in blocked.stderr
        assert not marker.exists()

        occupied = run_cli(["debug", "start"], env)
        assert occupied.returncode == 1
        assert "already in use" in occupied.stderr
        assert pid_path.read_text(encoding="utf-8").strip() == pid

        fail_env = env.copy()
        fail_env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
        failed_restart = run_cli(["live", "restart", "--build"], fail_env)
        assert failed_restart.returncode == 1
        assert "Frontend build failed." in failed_restart.stderr
        assert pid_path.read_text(encoding="utf-8").strip() == pid
        wait_for_port(port)

        npm.write_text(
            "#!/bin/sh\necho ran > \"$MARKER\"\nexit 0\n",
            encoding="utf-8",
        )
        npm.chmod(0o755)
        fail_env["MARKER"] = str(marker)
        restarted = run_cli(["live", "restart", "--build"], fail_env)
        assert restarted.returncode == 0, restarted.stderr + restarted.stdout
        assert marker.read_text(encoding="utf-8").strip() == "ran"
        new_pid = pid_path.read_text(encoding="utf-8").strip()
        assert new_pid != pid
        wait_for_port(port)
    finally:
        run_cli(["live", "stop"], env)

    stopped = run_cli(["live", "status"], env)
    assert "status: stopped" in stopped.stdout
    assert not pid_path.exists()
    with socket.socket() as sock:
        sock.settimeout(0.2)
        try:
            sock.connect(("127.0.0.1", port))
        except OSError:
            pass
        else:
            raise AssertionError("live port still accepts connections")


def test_debug_temp_catalog_is_removed_and_ignores_catalog_override(tmp_path: Path):
    """debug --temp stays in the foreground and deletes its catalog on exit."""
    port = free_port()
    override = tmp_path / "ignored.duckdb"
    env = launcher_env(tmp_path, port, CATALOG=str(override))
    proc = subprocess.Popen(
        [str(CLI), "debug", "start", "--temp"],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    catalog: Path | None = None
    try:
        assert proc.stdout is not None
        deadline = time.time() + 60
        while time.time() < deadline:
            line = proc.stdout.readline()
            if line.startswith("Catalog: "):
                catalog = Path(line.split(" ", 1)[1].strip())
                break
            if proc.poll() is not None:
                stderr = proc.stderr.read() if proc.stderr is not None else ""
                raise AssertionError(f"debug exited early: {stderr}")
        assert catalog is not None
        assert catalog.parent.name.startswith("duckdb-mcp-debug.")
        assert catalog != override
        assert not override.exists()
        wait_for_port(port)
    finally:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=15)
    assert catalog is not None
    assert not catalog.parent.exists()


def test_ui_password_from_the_environment_is_not_printed(tmp_path: Path):
    """A configured UI password stays off the terminal."""
    port = free_port()
    secret = "fixture-ui-password"
    env = launcher_env(tmp_path, port, UI_PASSWORD=secret)
    try:
        started = run_cli(["live", "start"], env)
        assert started.returncode == 0, started.stderr + started.stdout
        assert secret not in started.stdout
        assert secret not in started.stderr
        log_path = tmp_path / "home" / ".duckdb_mcp" / "duckdb_mcp_live.log"
        assert secret not in log_path.read_text(encoding="utf-8")
    finally:
        run_cli(["live", "stop"], env)

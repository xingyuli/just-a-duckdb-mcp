"""Keep one daemon's log rotating and run duckdb-mcp in that session."""

from __future__ import annotations

import os
import selectors
import subprocess
import sys
from pathlib import Path

LOG_MAX_BYTES = 5_242_880


def rotate_log(path: Path) -> None:
    """Keep ``path`` as the active log and at most five history files.

    ``path.1`` is the newest history file and ``path.5`` is the oldest.
    """
    oldest = Path(f"{path}.5")
    if oldest.exists():
        oldest.unlink()
    for index in range(4, 0, -1):
        src = Path(f"{path}.{index}")
        if src.exists():
            os.chmod(src, 0o600)
            src.rename(Path(f"{path}.{index + 1}"))
    if path.exists():
        os.chmod(path, 0o600)
        path.rename(Path(f"{path}.1"))


def append_log(path: Path, data: bytes, max_bytes: int = LOG_MAX_BYTES) -> None:
    """Append ``data``, rotating first when the active log is already at ``max_bytes``."""
    if not data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size >= max_bytes:
        rotate_log(path)
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        os.chmod(path, 0o600)
        os.write(fd, data)
    finally:
        os.close(fd)


def _write_password(password_file: Path, line: bytes) -> None:
    fd = os.open(password_file, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        os.chmod(password_file, 0o600)
        os.write(fd, line)
    finally:
        os.close(fd)


def _consume_stdout(
    log_path: Path,
    pending: bytes,
    password_file: str,
    password_sent: bool,
) -> tuple[bytes, bool]:
    """Log stdout. The first line is also the generated UI password when requested."""
    if password_sent or password_file == "":
        if pending:
            append_log(log_path, pending)
        return b"", True
    if b"\n" not in pending:
        return pending, False
    line, rest = pending.split(b"\n", 1)
    payload = line + b"\n"
    _write_password(Path(password_file), payload)
    append_log(log_path, payload)
    if rest:
        append_log(log_path, rest)
    return b"", True


def serve() -> int:
    """Run duckdb-mcp and copy its output into the rotating log. Return its exit code."""
    root = Path(os.environ["DUCKDB_MCP_ROOT"])
    log_path = Path(os.environ["DUCKDB_MCP_LOG"])
    password_file = os.environ.get("DUCKDB_MCP_PASSWORD_FILE", "")
    os.chdir(root)
    command = [
        "uv",
        "run",
        "duckdb-mcp",
        "--catalog",
        os.environ["DUCKDB_MCP_CATALOG"],
        "--port",
        os.environ["DUCKDB_MCP_PORT"],
        "--theme",
        os.environ["DUCKDB_MCP_THEME"],
        "--profile",
        os.environ["DUCKDB_MCP_PROFILE"],
    ]
    process = subprocess.Popen(
        command,
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout is not None
    assert process.stderr is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    pending = b""
    password_sent = password_file == ""
    while selector.get_map():
        events = selector.select(timeout=0.5)
        if not events and process.poll() is not None:
            break
        for key, _ in events:
            # read() waits until it fills the buffer. A short pipe read must return now.
            chunk = key.fileobj.read1(8192)
            if chunk == b"":
                selector.unregister(key.fileobj)
                continue
            if key.data == "stdout":
                pending, password_sent = _consume_stdout(
                    log_path, pending + chunk, password_file, password_sent
                )
            else:
                append_log(log_path, chunk)
    if pending:
        pending, _password_sent = _consume_stdout(
            log_path, pending, password_file, password_sent
        )
    return process.wait()


def spawn() -> None:
    """Fork a session leader that runs :func:`serve`, and print that leader's pid."""
    log_path = Path(os.environ["DUCKDB_MCP_LOG"])
    log_path.parent.mkdir(parents=True, exist_ok=True)
    ready_read, ready_write = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(ready_read)
            os.setsid()
            os.umask(0o077)
            os.chdir(os.environ["DUCKDB_MCP_ROOT"])
            devnull = os.open(os.devnull, os.O_RDONLY)
            os.dup2(devnull, 0)
            log_fd = os.open(log_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            os.chmod(log_path, 0o600)
            os.dup2(log_fd, 1)
            os.dup2(log_fd, 2)
            os.write(ready_write, b"1")
            os.close(ready_write)
            os.execvp(sys.executable, [sys.executable, "-m", "duckdb_mcp.supervise"])
        finally:
            os._exit(127)
    os.close(ready_write)
    ready = os.read(ready_read, 1)
    os.close(ready_read)
    if ready != b"1":
        raise SystemExit(1)
    print(pid)


def main() -> None:
    """Console entry used by ``cli.sh``: ``--spawn`` prints a pid, otherwise serve."""
    if len(sys.argv) > 1 and sys.argv[1] == "--spawn":
        spawn()
        return
    raise SystemExit(serve())


if __name__ == "__main__":
    main()

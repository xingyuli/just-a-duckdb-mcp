"""Tests for ticket #15 — log rotation keeps one active file and five history files."""

import os
from pathlib import Path

from duckdb_mcp.supervise import LOG_MAX_BYTES, append_log


def test_log_max_bytes_is_five_mebibytes():
    """Rotation starts at 5 MiB."""
    assert LOG_MAX_BYTES == 5_242_880


def test_rotation_keeps_one_active_log_and_five_history_files(tmp_path: Path):
    """The oldest history file is dropped and .1 is the previous active log."""
    log = tmp_path / "duckdb_mcp_live.log"
    for index in range(8):
        append_log(log, f"{index}\n".encode(), max_bytes=1)

    names = sorted(path.name for path in tmp_path.iterdir())
    assert names == [
        "duckdb_mcp_live.log",
        "duckdb_mcp_live.log.1",
        "duckdb_mcp_live.log.2",
        "duckdb_mcp_live.log.3",
        "duckdb_mcp_live.log.4",
        "duckdb_mcp_live.log.5",
    ]
    assert log.read_bytes() == b"7\n"
    assert Path(f"{log}.1").read_bytes() == b"6\n"
    assert Path(f"{log}.5").read_bytes() == b"2\n"
    for path in tmp_path.iterdir():
        assert os.stat(path).st_mode & 0o777 == 0o600


def test_one_chunk_larger_than_the_limit_stays_in_one_file(tmp_path: Path):
    """A single write may pass 5 MiB. The next write rotates first."""
    log = tmp_path / "duckdb_mcp_test.log"
    append_log(log, b"x" * 20, max_bytes=10)
    append_log(log, b"y\n", max_bytes=10)

    assert log.read_bytes() == b"y\n"
    assert Path(f"{log}.1").read_bytes() == b"x" * 20
    assert not Path(f"{log}.2").exists()

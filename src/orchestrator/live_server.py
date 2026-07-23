"""Run the governed MCP server as a subprocess for live agent runs.

Live mode needs a real streamable-HTTP endpoint for the SDK agents to call.
``running_mcp_server`` boots ``python -m mcp_server`` on a free ephemeral
port, waits for ``/healthz``, yields the MCP base URL, and always tears the
subprocess down (SIGTERM, then SIGKILL after a grace period).

When ``run_dir`` is provided it is exported to the subprocess as
``TELEMETRY_DIR``: the server's ``Settings`` reads that env var, so its audit
trail (``telemetry-server.jsonl``) and commit ledger (``ledger.jsonl``) land
inside the run directory alongside the engine's ``telemetry-agents.jsonl`` —
one directory holds the whole cross-process trace.
"""

import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

import httpx

_STARTUP_TIMEOUT_S = 15.0
_POLL_INTERVAL_S = 0.1
_SIGTERM_GRACE_S = 5.0
_STDERR_TAIL_BYTES = 2000


def _free_port() -> int:
    """Bind port 0 to let the OS pick a free ephemeral port, then release it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stderr_tail(stderr_file: IO[bytes]) -> str:
    """Last ``_STDERR_TAIL_BYTES`` of the captured subprocess stderr."""
    stderr_file.seek(0, os.SEEK_END)
    size = stderr_file.tell()
    stderr_file.seek(max(0, size - _STDERR_TAIL_BYTES))
    return stderr_file.read().decode("utf-8", errors="replace").strip()


def _wait_healthy(base_url: str, proc: subprocess.Popen[bytes], stderr_file: IO[bytes]) -> None:
    """Poll ``GET /healthz`` until 200 or ``_STARTUP_TIMEOUT_S`` elapses."""
    deadline = time.monotonic() + _STARTUP_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"MCP server subprocess exited with code {proc.returncode} during startup; "
                f"stderr tail: {_stderr_tail(stderr_file) or '<empty>'}"
            )
        try:
            response = httpx.get(f"{base_url}/healthz", timeout=2.0)
            if response.status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(_POLL_INTERVAL_S)
    proc.terminate()
    raise RuntimeError(
        f"MCP server did not become healthy within {_STARTUP_TIMEOUT_S:.0f}s; "
        f"stderr tail: {_stderr_tail(stderr_file) or '<empty>'}"
    )


@contextmanager
def running_mcp_server(run_dir: Path | None = None) -> Iterator[str]:
    """Boot the governed MCP server; yield its base URL ``http://127.0.0.1:<port>/mcp``.

    The subprocess inherits the parent environment plus ``PORT``/``HOST``
    overrides and — when ``run_dir`` is given — ``TELEMETRY_DIR=<run_dir>``
    so server-side telemetry joins the run directory.
    """
    port = _free_port()
    env = {**os.environ, "PORT": str(port), "HOST": "127.0.0.1"}
    if run_dir is not None:
        env["TELEMETRY_DIR"] = str(run_dir)

    with tempfile.TemporaryFile() as stderr_file:
        proc = subprocess.Popen(
            [sys.executable, "-m", "mcp_server"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
        )
        base_url = f"http://127.0.0.1:{port}"
        try:
            _wait_healthy(base_url, proc, stderr_file)
            yield f"{base_url}/mcp"
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=_SIGTERM_GRACE_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Helpers shared by the benchmark adapters: prompt-table lookup, JSON reads, and
process-group launch and kill."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

# Windows has no SIGKILL; there a forced kill is TerminateProcess, which proc.kill() sends.
SIGKILL: int = getattr(signal, "SIGKILL", signal.SIGTERM)


def join(*parts: str) -> str:
    """Join non-empty prompt fragments with blank lines."""
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def norm(value: str) -> str:
    """A table key: lower case, runs of non-alphanumerics folded to one underscore."""
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", (value or "").lower())).strip("_")


def lookup(table: dict[str, str], value: str) -> str:
    """`table[value]`, else the entry whose normalised key matches, else ""."""
    if value in table:
        return table[value]
    key = norm(value)
    for name, text in table.items():
        if norm(name) == key:
            return text
    return ""


def json_or_none(p: Path) -> dict | None:
    """Parse `p` as a JSON object; None when it is missing, torn, or not an object."""
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return got if isinstance(got, dict) else None


def signal_group(proc: subprocess.Popen, sig: int = SIGKILL) -> None:
    """Send `sig` to the process group `proc` leads (POSIX), or kill its tree (Windows).

    Falls back to killing `proc` alone when the group is gone or not ours.
    """
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
        proc.kill()
        return
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def run_detached(cmd: list[str], *, timeout: int, **kw) -> None:
    """Run `cmd` in its own process group and kill the group on a wall timeout."""
    proc = subprocess.Popen(cmd, start_new_session=True, **kw)
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        signal_group(proc)
        proc.wait()
        raise

    if proc.returncode != 0:
        raise RuntimeError(f"Benchmark runner exited with status {proc.returncode}")

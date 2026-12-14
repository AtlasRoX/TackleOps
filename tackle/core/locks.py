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

"""Cross-process exclusive file locks: `fcntl.flock` on POSIX, `msvcrt.locking` on Windows.

Each `file_lock` opens its own descriptor, so it also excludes other threads of the same
process. Locks are advisory and released when the block exits or the process dies.
"""

from __future__ import annotations

import contextlib
import sys
import time
from collections.abc import Generator
from pathlib import Path
from typing import IO

if sys.platform == "win32":
    import msvcrt

    def _acquire(f: IO) -> None:
        # LK_LOCK gives up after ~10 s and raises; keep waiting, as flock would.
        while True:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                return
            except OSError:
                time.sleep(0.5)

    def _release(f: IO) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _acquire(f: IO) -> None:
        fcntl.flock(f, fcntl.LOCK_EX)

    def _release(f: IO) -> None:
        fcntl.flock(f, fcntl.LOCK_UN)


@contextlib.contextmanager
def file_lock(path: Path | str) -> Generator[None]:
    """Hold an exclusive lock on `path` (created if missing) for the duration of the block."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        _acquire(f)
        try:
            yield
        finally:
            _release(f)

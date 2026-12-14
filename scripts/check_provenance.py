"""Verify the release's runner and patch files against dependencies/ASSETS.json.

Run: python scripts/check_provenance.py
After an intended change to a bundled runner or patch, record the new hashes with
--update. That rewrites the hashes of files already listed and adds new files under
third_party/; review the diff of dependencies/ASSETS.json before committing it.
"""

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "dependencies/ASSETS.json"
SKIP_PARTS = {"__pycache__"}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bundled() -> list[str]:
    return sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "third_party").rglob("*")
        if path.is_file()
        and not SKIP_PARTS.intersection(path.parts)
        and path.suffix not in SKIP_SUFFIXES
    )


def update() -> int:
    expected = json.loads(MANIFEST.read_text()) if MANIFEST.is_file() else {}
    names = sorted(set(_bundled()) | {name for name in expected if (ROOT / name).is_file()})
    dropped = sorted(name for name in expected if not (ROOT / name).is_file())
    fresh = {name: _digest(ROOT / name) for name in names}
    MANIFEST.write_text(json.dumps(fresh, indent=2) + "\n")
    changed = sorted(name for name in fresh if expected.get(name) != fresh[name])
    print(f"Recorded {len(fresh)} checksums ({len(changed)} new or changed).")
    for name in dropped:
        print(f"Dropped missing file: {name}")
    return 0


def check() -> int:
    try:
        expected = json.loads(MANIFEST.read_text())
        failures = []
        for name, digest in expected.items():
            path = ROOT / name
            if not path.is_file() or _digest(path) != digest:
                failures.append(name)
    except (OSError, ValueError) as exc:
        print(f"Provenance check failed: {exc}")
        return 1
    if failures:
        print("Changed or missing release assets: " + ", ".join(failures))
        return 1
    print(f"PASS: {len(expected)} release asset checksums")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--update", action="store_true", help="record current hashes")
    args = p.parse_args(argv)
    return update() if args.update else check()


if __name__ == "__main__":
    raise SystemExit(main())

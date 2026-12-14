"""Self-check helper: confirm the requested report exists and is not empty."""
import sys
from pathlib import Path

out = Path(sys.argv[1])
ok = out.is_file() and out.read_text(encoding="utf-8").strip()
print("ok" if ok else "missing report")
sys.exit(0 if ok else 1)

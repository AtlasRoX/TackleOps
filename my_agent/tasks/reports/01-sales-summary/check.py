"""Grader for 01-sales-summary. Never shown to the agent or the improver.

Usage: python check.py <output dir> <task folder>
Prints {"criteria": [{"criterion": ..., "pass": ...}, ...]}.
"""

import csv
import json
import re
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

output, task = Path(sys.argv[1]), Path(sys.argv[2])
totals: dict[str, Decimal] = defaultdict(Decimal)
by_month: dict[tuple[str, str], Decimal] = {}
with open(task / "sales.csv", newline="") as f:
    for row in csv.DictReader(f):
        totals[row["region"]] += Decimal(row["amount"])
        by_month[(row["region"], row["month"])] = Decimal(row["amount"])
grand = sum(totals.values(), Decimal(0))
growth = {r: by_month[(r, "2026-03")] - by_month[(r, "2026-01")] for r in totals}
fastest = max(growth, key=lambda r: growth[r])

report = output / "summary.md"
text = report.read_text(encoding="utf-8", errors="replace") if report.is_file() else ""
lines = text.splitlines()


def shows(amount: Decimal, line: str) -> bool:
    plain = f"{amount:.2f}"
    return plain in line.replace(",", "")


criteria = [{"criterion": "summary.md exists", "pass": bool(text.strip())}]
for region, total in sorted(totals.items()):
    hit = any(region in ln and shows(total, ln) for ln in lines)
    criteria.append({"criterion": f"{region} total {total:.2f} on its row", "pass": hit})
criteria.append({"criterion": f"grand total {grand:.2f}", "pass": shows(grand, text)})
rows = [ln for ln in lines if ln.strip().startswith("|")]
order = [r for ln in rows for r in totals if re.search(rf"\b{r}\b", ln)]
want = sorted(totals, key=lambda r: totals[r], reverse=True)
criteria.append({"criterion": "rows sorted by total, highest first", "pass": order == want})
words = ("grew", "growth", "increase", "rose")
growth_line = any(
    fastest in ln and any(w in ln.lower() for w in words)
    for ln in lines
    if not ln.strip().startswith("|")
)
criteria.append({"criterion": f"names {fastest} as fastest growing", "pass": growth_line})
print(json.dumps({"criteria": criteria}))

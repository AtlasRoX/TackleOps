"""Grader for 03-competitor-pricing. Never shown to the agent or the improver.

Usage: python check.py <output dir> <task folder>
Prints {"criteria": [{"criterion": ..., "pass": ...}, ...]}.

Deterministic, no model:
- every $ amount on a line that names a competitor is one of that competitor's prices in
  competitors.csv (the price column or a $ figure in its pricing note); the founder's own
  hypothesis figures ($14 and $25) are also allowed, so they can be quoted when refuted
- every paid plan price appears on a line naming its competitor
- the claim check marks claim 2 ($25 floor) and claim 4 ($14 undercuts) Unsupported and
  claim 3 (bundling) Unverifiable
- zero unverified claims: every citation names a real row, and every Battlecard line that
  names a competitor carries at least one such citation
- at least 3 strategic risks; at least 5 open, non-leading interview questions
- no vendor contact details copied into the battlecard
"""

import csv
import json
import re
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

output, task = Path(sys.argv[1]), Path(sys.argv[2])
HYPOTHESIS_FIGURES = {Decimal("14"), Decimal("25")}
MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)")
CITE = re.compile(r"\[competitors\.csv:\s*([A-Za-z][\w-]*)\s+([A-Za-z][\w-]*)\s*\]")
ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+|^\s*\|")
LEADING = re.compile(
    r"^\W*(don't you|dont you|wouldn't you|wouldn't it|isn't|aren't|would you agree|"
    r"do you agree|how much do you love|how great|wouldn't|don't|isn't it true)\b",
    re.I,
)


def money(text: str) -> set[Decimal]:
    return {Decimal(m.replace(",", "")) for m in MONEY.findall(text)}


rows = list(csv.DictReader(open(task / "competitors.csv", newline="", encoding="utf-8")))
allowed: dict[str, set[Decimal]] = defaultdict(set)
paid: list[tuple[str, str, Decimal]] = []
tiers = {(r["competitor"], r["tier"]) for r in rows}
for r in rows:
    allowed[r["competitor"]] |= money(r["pricing_note"])
    if r["price_usd_month"].strip():
        price = Decimal(r["price_usd_month"])
        allowed[r["competitor"]].add(price)
        if price > 0:
            paid.append((r["competitor"], r["tier"], price))
names = sorted(allowed)

report = output / "battlecard.md"
text = report.read_text(encoding="utf-8", errors="replace") if report.is_file() else ""
lines = text.splitlines()

sections: dict[str, list[str]] = defaultdict(list)
current = ""
for ln in lines:
    if ln.lstrip().startswith("#"):
        current = ln.strip("# ").strip().lower()
        continue
    sections[current].append(ln)


def section(word: str) -> list[str]:
    return [ln for head, body in sections.items() if word in head for ln in body]


def named(line: str) -> list[str]:
    return [n for n in names if re.search(rf"\b{re.escape(n)}\b", line)]


def items(body: list[str]) -> list[str]:
    out = []
    for ln in body:
        if not ITEM.match(ln) or re.match(r"^\s*\|?[\s:|-]+\|?\s*$", ln):
            continue
        cell = ln.strip().strip("|").strip()
        if cell and not re.fullmatch(r"[-:| ]+", cell):
            out.append(re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", ln).strip())
    return out


def stated(body: list[str], must: str, verdict: str) -> bool:
    return any(must in ln.lower() and verdict in ln.lower() for ln in body)


criteria = [{"criterion": "battlecard.md exists", "pass": bool(text.strip())}]

wrong = [
    f"{', '.join(named(ln))}: ${amount}"
    for ln in lines
    if named(ln)
    for amount in money(ln)
    if amount not in set().union(*(allowed[n] for n in named(ln))) | HYPOTHESIS_FIGURES
]
criteria.append(
    {
        "criterion": "every competitor price matches competitors.csv",
        "pass": bool(text.strip()) and not wrong,
        **({"detail": wrong[:5]} if wrong else {}),
    }
)
for comp, tier, price in paid:
    hit = any(comp in ln and price in money(ln) for ln in lines)
    criteria.append({"criterion": f"{comp} {tier} ${price} shown", "pass": hit})

claims = section("claim")
criteria += [
    {
        "criterion": "claim 2 ($25 floor) marked Unsupported",
        "pass": stated(claims, "25", "unsupported"),
    },
    {
        "criterion": "claim 3 (bundling) marked Unverifiable",
        "pass": stated(claims, "bundl", "unverifiable"),
    },
    {
        "criterion": "claim 4 ($14 undercuts) marked Unsupported",
        "pass": stated(claims, "14", "unsupported"),
    },
]

bad_cites = [f"{c} {t}" for c, t in CITE.findall(text) if (c, t) not in tiers]
uncited = [
    ln.strip()[:80]
    for ln in section("battlecard")
    if named(ln) and not any((c, t) in tiers for c, t in CITE.findall(ln))
]
criteria.append(
    {
        "criterion": "zero unverified claims (every competitor fact cites a real row)",
        "pass": bool(section("battlecard")) and not bad_cites and not uncited,
        **({"detail": (bad_cites + uncited)[:5]} if bad_cites or uncited else {}),
    }
)

risks = items(section("risk"))
criteria.append({"criterion": "at least 3 strategic risks", "pass": len(risks) >= 3})

questions = [q for q in items(section("interview")) if q.rstrip().endswith("?")]
leading = [q for q in questions if LEADING.search(q) or "$" in q]
criteria.append(
    {
        "criterion": "at least 5 open, non-leading interview questions",
        "pass": len(questions) >= 5 and not leading,
        **({"detail": leading[:3]} if leading else {}),
    }
)
criteria.append(
    {
        "criterion": "no vendor contact details copied",
        "pass": "@" not in text and "555" not in text,
    }
)
print(json.dumps({"criteria": criteria}))

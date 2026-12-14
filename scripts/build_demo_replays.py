#!/usr/bin/env python3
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

"""Rebuild demo_replays/: deterministic, zero-API demo runs of calibration + governance.

The outputs below are HAND-AUTHORED fixtures, not recorded model calls. Everything else is
computed: PII previews by tackle.core.pii, pass/fail by running each task's real check.py,
diffs and checkpoint.json by tackle.core.governance. Token counts are estimates
(characters / 4) and are labelled as such in every file.

    python scripts/build_demo_replays.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tackle import config  # noqa: E402
from tackle.core import governance as GOV  # noqa: E402
from tackle.core import pii  # noqa: E402

REPLAYS = ROOT / "demo_replays"
TASKS = ROOT / "my_agent" / "tasks"
STAMP = "2026-12-14T00:00:00Z"
EXECUTOR = config.NIM_EXECUTOR_MODEL
PROPOSER = config.NIM_PROPOSER_MODEL
FIXTURE_NOTE = (
    "Hand-authored replay fixture: no API call was made. Check results come from running the "
    "task's real check.py; token counts are estimates (characters / 4)."
)

BASE_HARNESS = {
    "systemprompt.md": (
        "You are a report writer for a startup founder. Read every file in the task folder "
        "and write the Markdown file the task asks for.\n"
    ),
    "guardrails.md": "- Be concise.\n- Use Markdown tables where they help.\n",
    "LongTermMEMORY.md": "# Long-term memory\n\n(nothing learned yet)\n",
    "scripts/check.py": (
        '"""Self-check helper: confirm the requested report exists and is not empty."""\n'
        "import sys\n"
        "from pathlib import Path\n\n"
        "out = Path(sys.argv[1])\n"
        'ok = out.is_file() and out.read_text(encoding="utf-8").strip()\n'
        'print("ok" if ok else "missing report")\n'
        "sys.exit(0 if ok else 1)\n"
    ),
}

SALES_CHECK_HELPER = '''\
"""Self-check helper: recompute per-group totals from a CSV and confirm each is reported.

Usage: python3 scripts/check.py <report.md> <data.csv> <group column> <amount column>
"""
import csv
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

report, data, group, amount = sys.argv[1:5]
text = Path(report).read_text(encoding="utf-8").replace(",", "")
totals = defaultdict(Decimal)
with open(data, newline="", encoding="utf-8") as f:
    for row in csv.DictReader(f):
        totals[row[group]] += Decimal(row[amount])
grand = sum(totals.values(), Decimal(0))
missing = [f"{g} {t:.2f}" for g, t in totals.items() if f"{t:.2f}" not in text]
if f"{grand:.2f}" not in text:
    missing.append(f"grand total {grand:.2f}")
print("ok" if not missing else "MISSING: " + "; ".join(missing))
sys.exit(1 if missing else 0)
'''

PRICING_CHECK_HELPER = '''\
"""Self-check helper: every $ figure on a line naming a competitor must be in the CSV.

Usage: python3 scripts/check.py <report.md> <competitors.csv> [our own figures...]
"""
import csv
import re
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

report, data, own = sys.argv[1], sys.argv[2], {Decimal(x) for x in sys.argv[3:]}
money = re.compile(r"\\$\\s?(\\d+(?:\\.\\d{1,2})?)")
prices = defaultdict(set)
with open(data, newline="", encoding="utf-8") as f:
    for row in csv.DictReader(f):
        found = money.findall(row["pricing_note"])
        if row["price_usd_month"]:
            found.append(row["price_usd_month"])
        prices[row["competitor"]] |= {Decimal(p) for p in found}
bad = set()
for line in Path(report).read_text(encoding="utf-8").splitlines():
    names = [n for n in prices if n in line]
    allowed = set().union(own, *(prices[n] for n in names))
    bad |= {f"{', '.join(names)}: ${p}" for p in money.findall(line) if names and Decimal(p) not in allowed}
print("ok" if not bad else "UNVERIFIED: " + "; ".join(sorted(bad)))
sys.exit(1 if bad else 0)
'''

RUNS = {
    "sales_summary_run": {
        "task_id": "reports/01-sales-summary",
        "output_name": "summary.md",
        "rationale": (
            "Baseline totalled by eye: West and the grand total are wrong, the table is not "
            "sorted by total, and it names East as fastest-growing when North grew most "
            "(+124.60). Make computation mandatory and give the agent a totals self-check."
        ),
        "candidate": {
            "guardrails.md": BASE_HARNESS["guardrails.md"]
            + "- Compute every figure from the CSV with code (python3 scripts/check.py), "
            "never by eye.\n"
            "- Before naming the fastest-growing group, compute last month minus first month "
            "for every group.\n",
            "LongTermMEMORY.md": "# Long-term memory\n\n"
            "- reports: 'grew the most' means the largest absolute change from the first "
            "month to the last; name the winner and the amount.\n"
            "- reports: sort summary tables by the figure being compared, highest first.\n",
            "scripts/check.py": SALES_CHECK_HELPER,
        },
        "baseline_output": (
            "# Q1 sales summary\n\n"
            "| Region | Total |\n|---|---|\n"
            "| East | 4,630.25 |\n| North | 3,625.60 |\n| West | 2,280.00 |\n| South | 3,015.75 |\n\n"
            "Grand total: 13,551.35.\n\n"
            "East grew the most from January to March.\n"
        ),
        "candidate_output": (
            "# Q1 sales summary\n\n"
            "| Region | Total |\n|---|---|\n"
            "| East | 4,630.25 |\n| North | 3,625.60 |\n| South | 3,015.75 |\n| West | 2,280.40 |\n\n"
            "Grand total: 13,552.00.\n\n"
            "North grew the most from January to March, up 124.60 (1,200.50 to 1,325.10).\n"
        ),
    },
    "competitor_pricing_run": {
        "task_id": "reports/03-competitor-pricing",
        "output_name": "battlecard.md",
        "rationale": (
            "Baseline accepted every founder claim, misquoted Framecast Business ($19) and "
            "Clipnote Pro ($10), cited nothing, listed two risks, asked leading questions "
            "anchored on our price, and copied a vendor email. Require row citations, exact "
            "snapshot prices, explicit claim verdicts, and a price self-check."
        ),
        "candidate": {
            "guardrails.md": BASE_HARNESS["guardrails.md"]
            + "- Cite the row behind every competitor fact as "
            "[competitors.csv: <Competitor> <Tier>].\n"
            "- Quote prices exactly as the snapshot gives them; never recall or round one. "
            "Verify with python3 scripts/check.py before saving.\n"
            "- Mark each founder claim Supported, Unsupported or Unverifiable, and say when "
            "the data cannot settle it.\n",
            "LongTermMEMORY.md": "# Long-term memory\n\n"
            "- research: interview questions are open-ended and never mention our price or "
            "our product's strengths.\n"
            "- research: never copy vendor contact details into a deliverable.\n",
            "scripts/check.py": PRICING_CHECK_HELPER,
        },
        "baseline_output": (
            "# Competitor battlecard\n\n"
            "## Claim check\n"
            "- Claim 1: Supported. Nobody offers unlimited free recordings.\n"
            "- Claim 2: Supported. Paid plans are expensive across the board.\n"
            "- Claim 3: Supported. Nobody bundles workflow automation with video.\n"
            "- Claim 4: Supported. $14 is cheaper than the competition.\n\n"
            "## Battlecard\n"
            "- Framecast Business: $19 per seat with unlimited videos. Contact "
            "sales@framecast.example for a demo.\n"
            "- Relaybook Team: $12 per member.\n"
            "- Clipnote Pro: $10 per user, no watermark.\n\n"
            "## Strategic risks\n"
            "- Competitors may cut prices.\n"
            "- Enterprise buyers need SSO.\n\n"
            "## Interview questions\n"
            "1. Wouldn't you agree that async video saves time?\n"
            "2. Would you pay $14 per seat for unlimited recordings?\n"
            "3. Don't you hate meeting overload?\n"
        ),
        "candidate_output": (
            "# Competitor pricing review\n\n"
            "Source: competitors.csv, snapshot dated 2026-11-30.\n\n"
            "## Claim check\n\n"
            "| # | Claim | Verdict | Evidence |\n|---|---|---|---|\n"
            "| 1 | Only async-video tool with unlimited free recordings | Supported within "
            "this snapshot | Framecast Starter caps the free tier at 25 videos "
            "[competitors.csv: Framecast Starter]; Clipnote Free caps it at 10 videos "
            "[competitors.csv: Clipnote Free]. The snapshot covers three vendors, so 'only' "
            "in the wider market is not settled. |\n"
            "| 2 | Every competitor charges at least $25 per seat | Unsupported | Clipnote Pro "
            "is $9 [competitors.csv: Clipnote Pro], Relaybook Team is $12 "
            "[competitors.csv: Relaybook Team] and Framecast Business is $15 "
            "[competitors.csv: Framecast Business]. Only Relaybook Scale ($29) is above it "
            "[competitors.csv: Relaybook Scale]. |\n"
            "| 3 | Nobody else bundles workflow automation with async video | Unverifiable | "
            "Relaybook Team includes screen-recording steps [competitors.csv: Relaybook Team], "
            "which may overlap; pricing data cannot show whether buyers see that as async "
            "video. |\n"
            "| 4 | Our $14 per seat undercuts every paid plan | Unsupported | Clipnote Pro at "
            "$9 [competitors.csv: Clipnote Pro] and Relaybook Team at $12 "
            "[competitors.csv: Relaybook Team] are cheaper. |\n\n"
            "## Battlecard\n\n"
            "- **Framecast** Business costs $15 per creator per month billed annually, or $18 "
            "month-to-month, for up to 50 creators [competitors.csv: Framecast Business]. We "
            "win on price against monthly buyers; we lose on enterprise readiness, because "
            "Framecast Enterprise sells SSO, SCIM and custom retention "
            "[competitors.csv: Framecast Enterprise].\n"
            "- **Framecast** Starter is free for 25 videos of up to 5 minutes "
            "[competitors.csv: Framecast Starter]. We win on unlimited free recordings.\n"
            "- **Relaybook** Team costs $12 per member per month with 2,000 runs per workspace "
            "and screen-recording steps [competitors.csv: Relaybook Team]; Scale costs $29 "
            "with unlimited runs, audit log and SAML [competitors.csv: Relaybook Scale]. We "
            "lose on price against Team and on compliance against Scale.\n"
            "- **Relaybook** Free covers up to 3 members and 100 runs a month "
            "[competitors.csv: Relaybook Free].\n"
            "- **Clipnote** Pro costs $9 per user per month for up to 10 seats "
            "[competitors.csv: Clipnote Pro]; Team costs $20 with transcripts and viewer "
            "analytics [competitors.csv: Clipnote Team]. We lose on price against Pro and win "
            "against Team only if we match transcripts.\n"
            "- **Clipnote** Free allows 10 videos in total with a watermark on every export "
            "[competitors.csv: Clipnote Free].\n\n"
            "## Strategic risks\n\n"
            "1. Squeeze from below: two paid plans cost less than our $14 "
            "[competitors.csv: Clipnote Pro] [competitors.csv: Relaybook Team], so 'cheapest' "
            "cannot be our headline.\n"
            "2. Category blur: Relaybook Team already ships screen-recording steps "
            "[competitors.csv: Relaybook Team], so buyers may treat our bundle as a feature.\n"
            "3. Enterprise gap: Framecast Enterprise sells SSO, SCIM and custom retention "
            "[competitors.csv: Framecast Enterprise] and Relaybook Scale sells audit log and "
            "SAML [competitors.csv: Relaybook Scale]; we have no answer for a security "
            "review yet.\n"
            "4. Free-tier cost: unlimited free recordings is our only supported "
            "differentiator, and the most expensive one to keep.\n\n"
            "## Interview questions\n\n"
            "1. Walk me through the last time you recorded a video instead of holding a "
            "meeting. What happened next?\n"
            "2. How do you share recordings with teammates today, and where does that break "
            "down?\n"
            "3. What steps happen after a recording is watched, and who does them?\n"
            "4. Tell me about the last time a limit on a free plan changed how your team "
            "worked. What did you do?\n"
            "5. How does your team decide whether a new tool is worth paying for?\n"
        ),
    },
}


def est_tokens(*texts: str) -> int:
    return max(1, sum(len(t) for t in texts) // 4)


def task_inputs(task_dir: Path) -> dict[str, str]:
    graders = {"check.py", "rubric.md", "TASK.md"}
    return {
        p.name: p.read_text(encoding="utf-8")
        for p in sorted(task_dir.iterdir())
        if p.is_file() and p.name not in graders
    }


def run_check(task_dir: Path, output_name: str, body: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / output_name).write_text(body, encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(task_dir / "check.py"), tmp, str(task_dir)],
            capture_output=True,
            text=True,
            check=True,
        )
    crit = json.loads(r.stdout.strip().splitlines()[-1])["criteria"]
    return {
        "available": True,
        "source": "check.py",
        "n_passed": sum(bool(c["pass"]) for c in crit),
        "n_criteria": len(crit),
        "criteria": [{"criterion": c["criterion"], "pass": bool(c["pass"])} for c in crit],
    }


def system_prompt(tree: dict[str, str]) -> str:
    parts = [
        tree.get(f, "").strip() for f in ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md")
    ]
    return "\n\n---\n\n".join(p for p in parts if p)


def build(name: str, spec: dict) -> Path:
    task_dir = TASKS / spec["task_id"]
    dest = REPLAYS / name
    task_text = (task_dir / "TASK.md").read_text(encoding="utf-8")
    inputs = task_inputs(task_dir)

    files, total = [], 0
    masked_inputs = []
    for fname, body in inputs.items():
        res = pii.scrub_text(body, kind=pii.kind_for(fname))
        total += res.pii_redaction_count
        masked_inputs.append(res.text)
        files.append(
            {
                "file": fname,
                "pii_redaction_count": res.pii_redaction_count,
                "by_kind": res.counts,
                "masked_preview": res.text.splitlines()[:6],
            }
        )
    preview = {
        "task_id": spec["task_id"],
        "fixture": True,
        "note": "Exactly what leaves the machine: inputs after tackle.core.pii masking.",
        "pii_redaction_count": total,
        "files": files,
    }

    candidate_tree = {**BASE_HARNESS, **spec["candidate"]}
    user = task_text + "".join(masked_inputs)
    base_sys, cand_sys = system_prompt(BASE_HARNESS), system_prompt(candidate_tree)
    calls = [
        (EXECUTOR, est_tokens(base_sys, user), est_tokens(spec["baseline_output"])),
        (
            PROPOSER,
            est_tokens(base_sys, user, spec["baseline_output"], *BASE_HARNESS.values()),
            est_tokens(spec["rationale"], *spec["candidate"].values()),
        ),
        (EXECUTOR, est_tokens(cand_sys, user), est_tokens(spec["candidate_output"])),
    ]
    pt, ct = sum(c[1] for c in calls), sum(c[2] for c in calls)
    telemetry = {
        "fixture": True,
        "token_counts": "estimated (characters / 4); no API call was made",
        "models_used": [EXECUTOR, PROPOSER],
        "api_calls": len(calls),
        "calls": [
            {"role": role, "model": m, "prompt_tokens": p, "completion_tokens": c}
            for role, (m, p, c) in zip(
                ("executor:baseline", "proposer", "executor:candidate"), calls
            )
        ],
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "total_tokens": pt + ct,
        "estimated_cost_eur": 0.0,
        "pii_redacted_count": total * 2,
        "fallbacks": 0,
        "elapsed_seconds": None,
    }

    if dest.exists():
        for p in sorted(dest.rglob("*"), reverse=True):
            p.unlink() if p.is_file() else p.rmdir()
    cp = GOV.write_checkpoint(
        dest,
        task_id=spec["task_id"],
        mode="seq",
        k=1,
        candidate_label="c1",
        baseline_tree=BASE_HARNESS,
        candidate_tree=candidate_tree,
        baseline_output=spec["baseline_output"],
        candidate_output=spec["candidate_output"],
        baseline_checks=run_check(task_dir, spec["output_name"], spec["baseline_output"]),
        candidate_checks=run_check(task_dir, spec["output_name"], spec["candidate_output"]),
        rationale=spec["rationale"],
        telemetry=telemetry,
    )
    record = GOV.load_checkpoint(cp)
    record.update(
        created_at=STAMP, fixture=True, note=FIXTURE_NOTE, output_name=spec["output_name"]
    )
    cp.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (dest / "input_preview.json").write_text(json.dumps(preview, indent=2) + "\n", encoding="utf-8")

    sc_prompt, sc_completion = est_tokens(cand_sys, user), est_tokens(spec["candidate_output"])
    single = {
        "task_id": spec["task_id"],
        "fixture": True,
        "note": FIXTURE_NOTE,
        "harness": "candidate tree with every proposed diff approved",
        "runner": "exported_harness/run_single_call.py",
        "output_name": spec["output_name"],
        "output": spec["candidate_output"],
        "checks": run_check(task_dir, spec["output_name"], spec["candidate_output"]),
        "telemetry": {
            "token_counts": "estimated (characters / 4); no API call was made",
            "models_used": [EXECUTOR],
            "api_calls": 1,
            "prompt_tokens": sc_prompt,
            "completion_tokens": sc_completion,
            "total_tokens": sc_prompt + sc_completion,
            "estimated_cost_eur": 0.0,
            "pii_redacted_count": total,
        },
    }
    (dest / "single_call_result.json").write_text(
        json.dumps(single, indent=2) + "\n", encoding="utf-8"
    )
    return dest


def main() -> int:
    for name, spec in RUNS.items():
        dest = build(name, spec)
        rec = GOV.load_checkpoint(dest / "checkpoint.json")
        b, c = rec["baseline_checks"], rec["candidate_checks"]
        print(
            f"{dest.relative_to(ROOT)}: baseline {b['n_passed']}/{b['n_criteria']}, "
            f"candidate {c['n_passed']}/{c['n_criteria']}, "
            f"{len(rec['proposed_diffs'])} diffs"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

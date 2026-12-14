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

"""Founder Ops demo: calibration + human governance + single-call export.

    replay   zero API calls: walks demo_replays/ through preview, checkpoint, founder decisions,
             governed export and the recorded single-call result. Re-runs every task check.py
             locally, so the pass/fail shown is computed, not stored.
    live     NVIDIA NIM: baseline call, proposer critique, candidate call, real check.py, then
             a pending checkpoint.json for you to resolve. Needs NVIDIA_API_KEY.
    resolve  apply founder decisions to a checkpoint and export the frozen bundle.

    python scripts/founder_demo.py replay
    python scripts/founder_demo.py live --task reports/03-competitor-pricing
    python scripts/founder_demo.py resolve --checkpoint runs/demo/.../checkpoint.json \\
        --decide d1=approved d2=edited:path/to/text.md d3=rejected
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tackle import config  # noqa: E402
from tackle.cli import export  # noqa: E402
from tackle.core import governance as GOV  # noqa: E402

REPLAYS = ROOT / "demo_replays"
REPLAY_RUNS = ("sales_summary_run", "competitor_pricing_run")
GRADERS = {"check.py", "rubric.md", "TASK.md"}


def rule(title: str) -> None:
    print(f"\n=== {title} " + "=" * max(0, 70 - len(title)))


def check_output(task_dir: Path, output_name: str, body: str) -> dict:
    """Run the task's own check.py on `body`; {"available": False} for rubric-only tasks."""
    if not (task_dir / "check.py").is_file():
        return {"available": False, "n_passed": None, "n_criteria": None, "criteria": []}
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / output_name).write_text(body, encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(task_dir / "check.py"), tmp, str(task_dir)],
            capture_output=True,
            text=True,
            env=config.scrub_env(),
        )
    try:
        crit = json.loads(r.stdout.strip().splitlines()[-1])["criteria"]
    except (IndexError, ValueError, KeyError):
        return {"available": False, "error": r.stderr[-300:], "criteria": []}
    return {
        "available": True,
        "source": "check.py",
        "n_passed": sum(bool(c["pass"]) for c in crit),
        "n_criteria": len(crit),
        "criteria": [{"criterion": c["criterion"], "pass": bool(c["pass"])} for c in crit],
    }


def show_checks(label: str, checks: dict) -> None:
    if not checks.get("available"):
        print(f"  {label}: no check.py for this task")
        return
    print(f"  {label}: {checks['n_passed']}/{checks['n_criteria']} checks pass")
    for c in checks["criteria"]:
        if not c["pass"]:
            print(f"    FAIL  {c['criterion']}")


def decisions_for(record: dict, preset: str) -> dict:
    """approve-all, or mixed: approve guardrails, edit memory, reject everything else."""
    out: dict = {}
    for d in record["proposed_diffs"]:
        if preset == "approve-all" or d["file_path"] == "guardrails.md":
            out[d["id"]] = "approved"
        elif d["file_path"] == "LongTermMEMORY.md":
            out[d["id"]] = {
                "decision": "edited",
                "new_content": (d["new_content"] or "").rstrip() + "\n- (founder-reviewed)\n",
            }
        else:
            out[d["id"]] = "rejected"
    return out


def resolve_and_export(cp: Path, decisions: dict, out: Path) -> Path:
    report = GOV.apply_governance_decisions(cp, decisions, reviewer="founder")
    for verdict in ("approved", "edited", "rejected"):
        ids = report[verdict]
        files = [
            d["file_path"] for d in GOV.load_checkpoint(cp)["proposed_diffs"] if d["id"] in ids
        ]
        print(f"  {verdict:<9}{', '.join(files) or '-'}")
    print(f"  audit:   {report['audit']}")
    bundle = export.export_governed(cp, out)
    print(f"  export:  {bundle}  ({', '.join(sorted(p.name for p in bundle.iterdir()))})")
    return bundle


def cmd_replay(args) -> int:
    out_root = Path(args.out)
    runs = REPLAY_RUNS if args.run == "all" else (args.run,)
    for name in runs:
        src = REPLAYS / name
        work = out_root / name
        if work.exists():
            shutil.rmtree(work)
        shutil.copytree(src, work)  # the committed fixtures are never mutated
        cp = work / GOV.CHECKPOINT_FILE
        record = GOV.load_checkpoint(cp)
        task_dir = ROOT / "my_agent" / "tasks" / record["task_id"]
        preview = json.loads((work / "input_preview.json").read_text(encoding="utf-8"))

        rule(f"{record['task_id']}  (replay, 0 API calls)")
        print(f"1. Input, PII-masked: {preview['pii_redaction_count']} redaction(s)")
        for f in preview["files"]:
            print(f"   {f['file']}: {f['by_kind']}")
            for line in f["masked_preview"][:3]:
                print(f"     | {line[:100]}")

        print("2. Calibration: baseline vs candidate, re-checked locally now")
        name_out = record["output_name"]
        for label, key in (("baseline ", "baseline_output"), ("candidate", "candidate_output")):
            show_checks(label, check_output(task_dir, name_out, record[key]))
        tel = record["telemetry"]
        print(
            f"   telemetry: {tel['api_calls']} NIM calls, {tel['total_tokens']:,} tokens "
            f"({tel['token_counts']}), EUR {tel['estimated_cost_eur']:.2f}"
        )

        print(f"3. Checkpoint: status {record['status']!r}; proposed diffs:")
        for d in record["proposed_diffs"]:
            plus = sum(
                1
                for ln in d["unified_diff"].splitlines()
                if ln.startswith("+") and not ln.startswith("+++")
            )
            print(f"   {d['id']} {d['change_type']:<8} {d['file_path']:<20} +{plus} lines")
        print(f"   why: {record['proposed_diffs'][0]['rationale']}")

        print(f"4. Founder decisions ({args.decisions}):")
        resolve_and_export(cp, decisions_for(record, args.decisions), work)

        single = json.loads((work / "single_call_result.json").read_text(encoding="utf-8"))
        print("5. Production: frozen harness, one NIM call per input")
        show_checks("single call", check_output(task_dir, single["output_name"], single["output"]))
        st = single["telemetry"]
        print(f"   {st['api_calls']} call, {st['total_tokens']:,} tokens ({st['token_counts']})")
    print(f"\nReplay finished: 0 API calls. Working copies in {out_root}")
    return 0


def _task_files(task_dir: Path) -> tuple[str, str]:
    task = (task_dir / "TASK.md").read_text(encoding="utf-8")
    m = re.search(r"`([\w.-]+\.md)`", task)
    blocks = [
        f"\n\n## {p.name}\n\n{p.read_text(encoding='utf-8')}"
        for p in sorted(task_dir.iterdir())
        if p.is_file() and p.name not in GRADERS
    ]
    return task + "".join(blocks), (m.group(1) if m else "output.md")


def _system(tree: dict) -> str:
    parts = [
        tree.get(f, "").strip() for f in ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md")
    ]
    return "\n\n---\n\n".join(p for p in parts if p)


def cmd_live(args) -> int:
    from tackle.substrate import NIMSubstrate

    task_dir = ROOT / "my_agent" / "tasks" / args.task
    if not (task_dir / "TASK.md").is_file():
        print(f"no task at {task_dir}", file=sys.stderr)
        return 2
    nim = NIMSubstrate()
    try:
        nim.preflight()
    except RuntimeError as exc:
        print(f"live mode needs NVIDIA NIM: {exc}", file=sys.stderr)
        return 2
    base_tree = GOV.read_files(Path(args.base or REPLAYS / REPLAY_RUNS[0] / GOV.BASELINE_DIR))
    prompt, output_name = _task_files(task_dir)

    rule(f"{args.task}  (live, NVIDIA NIM)")
    baseline = nim.chat(prompt, role="executor", system=_system(base_tree), temperature=0)
    print(f"1. baseline  {baseline.model}: {baseline.total_tokens} tokens")
    critique = nim.chat(
        "You improve an AI agent's harness. Here is the task, the agent's current harness and "
        "its output. Find what is wrong with the output and rewrite the harness so the next "
        "attempt is better. Reply with ONLY a JSON object with keys guardrails_md, "
        "longterm_memory_md, check_py (a standalone Python self-check script the agent can "
        "run) and rationale.\n\n# TASK\n\n"
        + prompt
        + "\n\n# HARNESS\n\n"
        + json.dumps(base_tree, indent=1)
        + "\n\n# OUTPUT\n\n"
        + baseline.text,
        role="proposer",
        temperature=0,
    )
    print(
        f"2. proposer  {critique.model}: {critique.total_tokens} tokens"
        + ("  (fell back to executor)" if critique.fallback_triggered else "")
    )
    m = re.search(r"\{.*\}", critique.text, re.S)
    try:
        prop = json.loads(m.group(0) if m else "")
    except ValueError:
        print("proposer reply was not JSON; nothing to review", file=sys.stderr)
        return 1
    cand_tree = dict(base_tree)
    for key, rel in (
        ("guardrails_md", "guardrails.md"),
        ("longterm_memory_md", "LongTermMEMORY.md"),
        ("check_py", "scripts/check.py"),
    ):
        if isinstance(prop.get(key), str) and prop[key].strip():
            cand_tree[rel] = prop[key].rstrip() + "\n"
    candidate = nim.chat(prompt, role="executor", system=_system(cand_tree), temperature=0)
    print(f"3. candidate {candidate.model}: {candidate.total_tokens} tokens")
    b_checks = check_output(task_dir, output_name, baseline.text)
    c_checks = check_output(task_dir, output_name, candidate.text)
    show_checks("baseline ", b_checks)
    show_checks("candidate", c_checks)

    dest = Path(args.out) / args.task.replace("/", "__")
    cp = GOV.write_checkpoint(
        dest,
        task_id=args.task,
        mode="seq",
        k=1,
        candidate_label="c1",
        baseline_tree=base_tree,
        candidate_tree=cand_tree,
        baseline_output=baseline.text,
        candidate_output=candidate.text,
        baseline_checks=b_checks,
        candidate_checks=c_checks,
        rationale=str(prop.get("rationale", ""))[:2000],
        telemetry=nim.telemetry.to_dict(),
    )
    nim.telemetry.write(dest)
    print(f"4. checkpoint awaiting review: {cp}")
    for d in GOV.load_checkpoint(cp)["proposed_diffs"]:
        print(f"   {d['id']} {d['change_type']:<8} {d['file_path']}")
    print(
        f"   resolve: python scripts/founder_demo.py resolve --checkpoint {cp} "
        "--decide d1=approved d2=rejected ..."
    )
    return 0


def cmd_resolve(args) -> int:
    cp = Path(args.checkpoint)
    decisions: dict = {}
    for item in args.decide:
        did, _, verdict = item.partition("=")
        if verdict.startswith("edited:"):
            text = Path(verdict[len("edited:") :]).read_text(encoding="utf-8")
            decisions[did] = {"decision": "edited", "new_content": text}
        else:
            decisions[did] = verdict
    try:
        resolve_and_export(cp, decisions, Path(args.out) if args.out else cp.parent)
    except GOV.GovernanceError as exc:
        print(f"not resolved: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay", help="zero-API demo from demo_replays/")
    r.add_argument("--run", default="all", choices=("all",) + REPLAY_RUNS)
    r.add_argument("--decisions", default="mixed", choices=("mixed", "approve-all"))
    r.add_argument("--out", default=str(config.RUNS / "demo_replay"))
    lv = sub.add_parser("live", help="calibrate one task on NVIDIA NIM")
    lv.add_argument("--task", default="reports/03-competitor-pricing")
    lv.add_argument("--base", help="baseline harness dir (default: the demo baseline)")
    lv.add_argument("--out", default=str(config.RUNS / "demo_live"))
    rs = sub.add_parser("resolve", help="apply founder decisions and export")
    rs.add_argument("--checkpoint", required=True)
    rs.add_argument("--decide", nargs="+", required=True, metavar="ID=VERDICT")
    rs.add_argument("--out")
    args = p.parse_args(argv)
    return {"replay": cmd_replay, "live": cmd_live, "resolve": cmd_resolve}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())

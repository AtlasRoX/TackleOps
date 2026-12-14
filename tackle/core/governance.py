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

"""Human governance checkpoint: proposed harness edits pause for founder review.

At k=1, once the composed candidate has been probed against the baseline, the recursion writes

    <work_dir>/governance/<mode>1/checkpoint.json      status "awaiting_human_review"
    <work_dir>/governance/<mode>1/baseline_harness/    the tree the diffs apply to

and selection refuses to adopt anything while that checkpoint is pending, so neither the
experience library nor the final output changes. `apply_governance_decisions` applies only
the approved and edited diffs, writes `governed_harness/`, marks the checkpoint "resolved" and
appends to `governance_audit.json`. A resumed run then adopts the governed tree.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

from .. import config
from . import context

CHECKPOINT_FILE = "checkpoint.json"
AUDIT_FILE = "governance_audit.json"
BASELINE_DIR = "baseline_harness"
GOVERNED_DIR = "governed_harness"
STATUS_PENDING = "awaiting_human_review"
STATUS_RESOLVED = "resolved"
DECISIONS = ("approved", "edited", "rejected")
SCHEMA_VERSION = 1

Tree = dict[str, str]


class GovernanceError(ValueError):
    """A checkpoint or a set of decisions is not in a state that can be applied."""


def checkpoint_dir(work_dir: Path | str, mode: str, k: int) -> Path:
    return Path(work_dir) / "governance" / f"{mode}{int(k)}"


def checkpoint_path(work_dir: Path | str, mode: str, k: int) -> Path:
    return checkpoint_dir(work_dir, mode, k) / CHECKPOINT_FILE


def enabled(adapter: Any, flag: bool | None = None) -> bool:
    """Resolve the `human_checkpoint` flag: an explicit bool wins, then TACKLE_HUMAN_CHECKPOINT,
    then on for your own agent (`--bench my`) and off for the published benchmarks."""
    if flag is not None:
        return bool(flag)
    raw = (config.env("TACKLE_HUMAN_CHECKPOINT", "") or "").strip().lower()
    if raw:
        return raw in ("1", "true", "yes", "on")
    return getattr(getattr(adapter, "spec", None), "name", "") == "my"


def _sha(text: str | None) -> str:
    return "" if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def tree_fingerprint(tree: Mapping[str, str]) -> str:
    h = hashlib.sha256()
    for rel in sorted(tree):
        h.update(rel.encode() + b"\0" + str(tree[rel]).encode() + b"\0")
    return h.hexdigest()


def read_files(root: Path | str) -> Tree:
    root = Path(root)
    if not root.is_dir():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def write_files(tree: Mapping[str, str], root: Path | str) -> Path:
    """Replace `root` with exactly `tree` (rel -> text)."""
    root = Path(root)
    if root.is_dir():
        for p in sorted(root.rglob("*"), reverse=True):
            p.unlink() if p.is_file() else p.rmdir()
    root.mkdir(parents=True, exist_ok=True)
    for rel, body in tree.items():
        t = root / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(str(body), encoding="utf-8")
    return root


def proposed_diffs(baseline: Mapping[str, str], candidate: Mapping[str, str], rationale: str = ""):
    """One pending diff per added, modified or removed file, in path order."""
    out = []
    for rel in sorted(set(baseline) | set(candidate)):
        old, new = baseline.get(rel), candidate.get(rel)
        if old == new:
            continue
        change = "added" if old is None else "removed" if new is None else "modified"
        udiff = "".join(
            difflib.unified_diff(
                (old or "").splitlines(keepends=True),
                (new or "").splitlines(keepends=True),
                fromfile=f"baseline/{rel}",
                tofile=f"candidate/{rel}",
            )
        )
        out.append(
            {
                "id": f"d{len(out) + 1}",
                "file_path": rel,
                "change_type": change,
                "rationale": rationale,
                "unified_diff": udiff,
                "new_content": new,
                "decision": "pending",
            }
        )
    return out


def run_checks(adapter: Any, run_dir: Path | None, task_id: str) -> dict:
    """Pass/fail assertions from the task's check.py or rubric, via `adapter.score`."""
    empty = {"available": False, "n_passed": None, "n_criteria": None, "criteria": []}
    score = getattr(adapter, "score", None)
    if run_dir is None or not callable(score):
        return empty
    try:
        got = score(Path(run_dir), task_id)
    except Exception as exc:
        return {**empty, "error": f"{type(exc).__name__}: {exc}"[:300]}
    if not isinstance(got, dict):
        return empty
    return {
        "available": True,
        "n_passed": got.get("n_passed"),
        "n_criteria": got.get("n_criteria"),
        "criteria": [
            {"criterion": str(c.get("criterion", "")), "pass": bool(c.get("pass"))}
            for c in got.get("criteria") or []
            if isinstance(c, dict)
        ],
    }


def output_text(adapter: Any, run_dir: Path | None) -> str:
    if run_dir is None:
        return "(no rollout)"
    try:
        return adapter.deliverable_text(Path(run_dir)) or "(no deliverable produced)"
    except Exception as exc:
        return f"(deliverable unavailable: {type(exc).__name__}: {exc})"


def write_checkpoint(
    dest_dir: Path | str,
    *,
    task_id: str,
    mode: str,
    k: int,
    candidate_label: str,
    baseline_tree: Mapping[str, str],
    candidate_tree: Mapping[str, str],
    baseline_output: str,
    candidate_output: str,
    baseline_checks: Mapping[str, Any],
    candidate_checks: Mapping[str, Any],
    rationale: str = "",
    telemetry: Mapping[str, Any] | None = None,
) -> Path:
    """Write checkpoint.json (status awaiting_human_review) plus the baseline tree snapshot."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    write_files(baseline_tree, dest / BASELINE_DIR)
    record = {
        "schema_version": SCHEMA_VERSION,
        "task_id": task_id,
        "status": STATUS_PENDING,
        "mode": mode,
        "k": int(k),
        "candidate_label": candidate_label,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "baseline_fingerprint": tree_fingerprint(baseline_tree),
        "candidate_fingerprint": tree_fingerprint(candidate_tree),
        "baseline_output": baseline_output,
        "candidate_output": candidate_output,
        "baseline_checks": dict(baseline_checks),
        "candidate_checks": dict(candidate_checks),
        "proposed_diffs": proposed_diffs(baseline_tree, candidate_tree, rationale),
        "telemetry": dict(telemetry or {}),
    }
    path = dest / CHECKPOINT_FILE
    _dump(path, record)
    return path


def load_checkpoint(path: Path | str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def status(path: Path | str) -> str:
    p = Path(path)
    if not p.is_file():
        return ""
    try:
        return str(load_checkpoint(p).get("status", ""))
    except (OSError, ValueError):
        return STATUS_PENDING  # an unreadable checkpoint never counts as approved


def governed_tree(path: Path | str) -> Tree:
    """The resolved, founder-approved tree for a checkpoint."""
    p = Path(path)
    if status(p) != STATUS_RESOLVED:
        raise GovernanceError(f"{p} is not resolved (status {status(p)!r})")
    return read_files(p.parent / GOVERNED_DIR)


def _dump(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _normalise(decision: Any) -> tuple[str, str | None]:
    if isinstance(decision, str):
        return decision, None
    if isinstance(decision, Mapping):
        content = decision.get("new_content")
        return str(decision.get("decision", "")), None if content is None else str(content)
    raise GovernanceError(f"a decision must be a string or a mapping, got {decision!r}")


def _validate(tree: Mapping[str, str]) -> list[str]:
    errors: list[str] = []
    try:
        context.assert_tree_has_no_grader_verdicts(tree)
    except ValueError as exc:
        errors.append(str(exc)[:300])
    for rel, body in tree.items():
        if rel.endswith(".py"):
            try:
                compile(body, rel, "exec")
            except SyntaxError as exc:
                errors.append(f"{rel}: SyntaxError line {exc.lineno}: {exc.msg}")
    return errors


def apply_governance_decisions(
    checkpoint: Path | str,
    decisions: Mapping[str, str | Mapping[str, Any]],
    *,
    target_harness: Path | str | None = None,
    reviewer: str = "founder",
) -> dict:
    """Apply a founder's per-diff decisions to the baseline tree and resolve the checkpoint.

    `decisions` maps each diff id to "approved", "rejected", or
    {"decision": "edited", "new_content": "<founder text>"}. Every pending diff must be
    decided; nothing is approved by default. Only approved and edited diffs change the tree.
    The result is validated (no grader-verdict strings, Python files compile) BEFORE anything
    is written; an invalid result raises and leaves the checkpoint pending.

    Writes governed_harness/ (and `target_harness`, when given), marks checkpoint.json
    "resolved", appends one audit record per diff to governance_audit.json, and returns the
    final report.
    """
    path = Path(checkpoint)
    record = load_checkpoint(path)
    if record.get("status") != STATUS_PENDING:
        raise GovernanceError(f"{path} has status {record.get('status')!r}, not {STATUS_PENDING!r}")
    diffs = record["proposed_diffs"]
    ids = {d["id"] for d in diffs}
    unknown = sorted(set(decisions) - ids)
    missing = sorted(ids - set(decisions))
    if unknown or missing:
        raise GovernanceError(
            f"decisions must cover exactly {sorted(ids)}; unknown {unknown}, missing {missing}"
        )

    baseline = read_files(path.parent / BASELINE_DIR)
    if tree_fingerprint(baseline) != record["baseline_fingerprint"]:
        raise GovernanceError(
            f"{path.parent / BASELINE_DIR} changed since the checkpoint was written"
        )
    tree: Tree = dict(baseline)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    audit_rows = []
    for d in diffs:
        verdict, edited = _normalise(decisions[d["id"]])
        if verdict not in DECISIONS:
            raise GovernanceError(
                f"{d['id']}: decision must be one of {DECISIONS}, got {verdict!r}"
            )
        rel = d["file_path"]
        before = tree.get(rel)
        if verdict == "edited":
            if edited is None:
                raise GovernanceError(f"{d['id']}: an 'edited' decision needs new_content")
            tree[rel] = edited
        elif verdict == "approved":
            if d["change_type"] == "removed":
                tree.pop(rel, None)
            else:
                tree[rel] = d["new_content"]
        d["decision"] = verdict
        if verdict == "edited":
            d["founder_content"] = edited
        audit_rows.append(
            {
                "at": now,
                "reviewer": reviewer,
                "task_id": record["task_id"],
                "diff_id": d["id"],
                "file_path": rel,
                "change_type": d["change_type"],
                "decision": verdict,
                "sha256_before": _sha(before),
                "sha256_after": _sha(tree.get(rel)),
            }
        )

    errors = _validate(tree)
    if errors:
        raise GovernanceError("governed harness failed validation: " + "; ".join(errors))

    write_files(tree, path.parent / GOVERNED_DIR)
    if target_harness is not None:
        write_files(tree, target_harness)
    audit_path = path.parent / AUDIT_FILE
    audit = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.is_file() else []
    _dump(audit_path, audit + audit_rows)

    by = {v: [d["id"] for d in diffs if d["decision"] == v] for v in DECISIONS}
    record.update(
        status=STATUS_RESOLVED,
        resolved_at=now,
        reviewer=reviewer,
        governed_fingerprint=tree_fingerprint(tree),
    )
    _dump(path, record)
    return {
        "task_id": record["task_id"],
        "status": STATUS_RESOLVED,
        "approved": by["approved"],
        "edited": by["edited"],
        "rejected": by["rejected"],
        "changed_files": sorted(
            rel for rel in set(baseline) | set(tree) if baseline.get(rel) != tree.get(rel)
        ),
        "governed_harness": str(path.parent / GOVERNED_DIR),
        "governed_fingerprint": record["governed_fingerprint"],
        "validation": {"ok": True, "errors": []},
        "baseline_checks": record["baseline_checks"],
        "candidate_checks": record["candidate_checks"],
        "telemetry": record["telemetry"],
        "audit": str(audit_path),
    }


def checkpoint_mode(
    result: Any,
    *,
    adapter: Any,
    work_dir: Path | str,
    base: Any,
    base_tree: Mapping[str, str],
    rationale: str = "",
) -> Path | None:
    """The recursion hook for a k=1 ModeResult: write or honour its checkpoint.

    Pending: (re)write checkpoint.json unless an identical candidate is already pending.
    Resolved: swap the governed tree in for the final, so adoption carries only what the
    founder approved. Sets `result.checkpoint` and `result.awaiting_review`.
    """
    if int(result.k) != 1 or not result.finals:
        return None
    label = result.finals[0]
    cand_tree = dict(result.trees.get(label) or {})
    path = checkpoint_path(work_dir, result.mode, result.k)
    result.checkpoint = path
    st = status(path)
    if st == STATUS_RESOLVED:
        prev = load_checkpoint(path)
        if prev.get("candidate_fingerprint") == tree_fingerprint(cand_tree):
            governed = governed_tree(path)
            result.trees[label] = governed
            write_files(governed, Path(work_dir) / "harnesses" / label)
            result.awaiting_review = False
            return path
    if st == STATUS_PENDING and path.is_file():
        try:
            if load_checkpoint(path).get("candidate_fingerprint") == tree_fingerprint(cand_tree):
                result.awaiting_review = True
                return path
        except ValueError:
            pass
    base_run = next((r for r in base if getattr(r, "ok", False)), None)
    cand_run = result.rollouts.get(label)
    base_dir = getattr(base_run, "run_dir", None)
    cand_dir = getattr(cand_run, "run_dir", None) if getattr(cand_run, "ok", False) else None
    tele = {"ledger": result.ledger.to_dict()} if getattr(result, "ledger", None) else {}
    write_checkpoint(
        path.parent,
        task_id=result.task_id,
        mode=result.mode,
        k=result.k,
        candidate_label=label,
        baseline_tree=base_tree,
        candidate_tree=cand_tree,
        baseline_output=output_text(adapter, base_dir),
        candidate_output=output_text(adapter, cand_dir),
        baseline_checks=run_checks(adapter, base_dir, result.task_id),
        candidate_checks=run_checks(adapter, cand_dir, result.task_id),
        rationale=rationale,
        telemetry=tele,
    )
    result.awaiting_review = True
    return path


__all__ = [
    "AUDIT_FILE",
    "CHECKPOINT_FILE",
    "GovernanceError",
    "STATUS_PENDING",
    "STATUS_RESOLVED",
    "apply_governance_decisions",
    "checkpoint_mode",
    "checkpoint_path",
    "enabled",
    "governed_tree",
    "load_checkpoint",
    "proposed_diffs",
    "status",
    "write_checkpoint",
]

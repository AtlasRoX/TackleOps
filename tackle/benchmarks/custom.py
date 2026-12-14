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

"""Your own agent as a benchmark (`--bench my`): tasks and graders from a folder you edit.

    <agent dir>/agent.toml                      what the agent does (see my_agent/README.md)
    <agent dir>/base/                           optional starting harness
    <agent dir>/tasks/<area>/<task>/TASK.md     the request, as the agent receives it
    <agent dir>/tasks/<area>/<task>/...         input files the agent may read
    <agent dir>/tasks/<area>/<task>/check.py    optional deterministic grader
    <agent dir>/tasks/<area>/<task>/rubric.md   optional criteria for the model judge
    <agent dir>/tasks/<area>/<task>/expected/   optional reference data for check.py

The agent and the improver never see check.py, rubric.md or expected/. Execution reuses the
JobBench workspace runner: the task's files land in task_folder/ and the agent writes its
deliverables to output/.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from dataclasses import replace
from pathlib import Path

from .. import config
from ..core import runmark as RM
from ..core import tree as HT
from ..core.proposer import Proposer, ProposerError
from ..core.spec import BenchPrompts, BenchSpec, ChannelSpec
from ..install import codex_config_error
from . import jobbench as JB
from .tasks import select

GRADING = frozenset({"check.py", "rubric.md", "expected"})
_IGNORED = frozenset({"__pycache__", ".DS_Store"})
_SOURCE_LOCK = threading.Lock()
_VERDICT = re.compile(r"^[\W_]*C(\d+)\W*[:\-]\W*(PASS|FAIL)\b\W*(.*)$", re.I | re.M)

JUDGE_MISSION = """\
You are checking a finished piece of work against a list of requirements.

The request the worker received is in context/TASK.md. What they delivered is in
context/deliverables/, one text file per delivered file (an empty folder means nothing
was delivered).

Read both. For each requirement below, decide whether the delivered work meets it. Judge only
what is in the deliverables; do not fix, redo or extend the work.

Requirements:
{criteria}

Reply with exactly one line per requirement, in order, in this form and nothing else:
C1: PASS - short reason
C2: FAIL - short reason
"""


class AgentConfigError(ValueError):
    """agent.toml or the task folder is not usable; the message says how to fix it."""


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agent"


def load_agent(agent_dir: Path) -> dict:
    """agent.toml as a checked dict: name, work, domain_word, guidance, timeout."""
    path = Path(agent_dir) / "agent.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AgentConfigError(
            f"{path} not found; copy my_agent/ or set TACKLE_AGENT_DIR to your agent folder"
        ) from None
    except tomllib.TOMLDecodeError as exc:
        raise AgentConfigError(f"{path}: {exc}") from None
    work = str(raw.get("work") or "").strip()
    if not work:
        raise AgentConfigError(f"{path}: set `work` to a description of what the agent does")
    guidance = raw.get("guidance") or {}
    if not isinstance(guidance, dict) or not all(isinstance(v, str) for v in guidance.values()):
        raise AgentConfigError(f"{path}: [guidance] maps an area name to a text")
    timeout = raw.get("timeout", 1800)
    if not isinstance(timeout, int) or timeout < 60:
        raise AgentConfigError(f"{path}: timeout is a number of seconds, at least 60")
    return {
        "name": _slug(str(raw.get("name") or Path(agent_dir).name)),
        "work": work,
        "domain_word": str(raw.get("domain_word") or "area"),
        "guidance": {str(k): v.strip() for k, v in guidance.items()},
        "timeout": timeout,
    }


def rubric_criteria(path: Path) -> list[str]:
    """One criterion per Markdown list item (`- `, `* ` or `1. `); other lines are notes."""
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"^\s*(?:[-*]|\d+[.)])\s+(.*\S)", line)
        if m:
            out.append(m.group(1))
    return out


def parse_check_output(stdout: str) -> list[dict]:
    """check.py's report as criteria. Accepted forms, as the last JSON value printed:
    {"passed": 2, "total": 3}, or {"criteria": [{"criterion": "...", "pass": true}, ...]},
    or that list on its own."""
    lines = [ln for ln in stdout.strip().splitlines() if ln.strip()]
    for start in range(len(lines) - 1, -1, -1):
        try:
            got = json.loads("\n".join(lines[start:]))
            break
        except json.JSONDecodeError:
            continue
    else:
        raise ValueError("check.py printed no JSON report")
    if isinstance(got, dict) and "criteria" in got:
        got = got["criteria"]
    if isinstance(got, dict):
        passed, total = got.get("passed"), got.get("total")
        if not isinstance(passed, int) or not isinstance(total, int) or not 0 <= passed <= total:
            raise ValueError('check.py report needs integers {"passed": p, "total": t}, p <= t')
        return [
            {"criterion": f"check {i + 1}", "pass": i < passed, "grader": "check.py"}
            for i in range(total)
        ]
    if not isinstance(got, list) or not all(isinstance(c, dict) and "pass" in c for c in got):
        raise ValueError('check.py criteria must be a list of {"criterion": ..., "pass": ...}')
    return [
        {
            "criterion": str(c.get("criterion") or f"check {i + 1}"),
            "pass": bool(c["pass"]),
            "reason": str(c.get("reason") or ""),
            "grader": "check.py",
        }
        for i, c in enumerate(got)
    ]


def parse_verdicts(text: str, n: int) -> list[tuple[bool, str]] | None:
    """The judge's `C<i>: PASS|FAIL - reason` lines; None unless all n are present."""
    found: dict[int, tuple[bool, str]] = {}
    for m in _VERDICT.finditer(text):
        i = int(m.group(1))
        if 1 <= i <= n and i not in found:
            found[i] = (m.group(2).upper() == "PASS", m.group(3).strip(" -:"))
    if len(found) != n:
        return None
    return [found[i] for i in range(1, n + 1)]


def _visible_files(task_dir: Path) -> list[Path]:
    return sorted(
        p
        for p in task_dir.rglob("*")
        if p.is_file()
        and p.relative_to(task_dir).parts[0] not in GRADING
        and not _IGNORED.intersection(p.parts)
    )


def _digest(paths: list[Path], root: Path) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:16]


class CustomAdapter(JB.JobBenchAdapter):
    """Tasks and graders from an agent folder; execution and harness rendering from JobBench."""

    def __init__(
        self,
        substrate: str = "oc",
        *,
        agent_dir: Path | None = None,
        split_file: Path | None = None,
    ):
        self.agent_dir = Path(agent_dir or config.AGENT_DIR)
        self.agent = load_agent(self.agent_dir)
        super().__init__(substrate, timeout=self.agent["timeout"], split_file=split_file)
        root = config.RUNS / "my" / self.agent["name"]
        self.spec = BenchSpec(
            name="my",
            runs_root=root,
            install_mode=self.spec.install_mode,
            prompts=self._prompts(""),
            channels=self.spec.channels,
            domain_word=self.agent["domain_word"],
            leak_globs=("rubric.md", "check.py", "expected/**", "eval_result/**"),
            allow_subagents=self.spec.allow_subagents,
            obs_trunc=self.spec.obs_trunc,
            proposer_deliverables="contents",
        )
        self.store = root / "store"
        self.source = root / "source"

    # -- tasks -------------------------------------------------------------------------------

    def _discover(self) -> dict[str, str]:
        root = self.agent_dir / "tasks"
        found = {
            p.parent.relative_to(root).as_posix(): p.parent.relative_to(root).parts[0]
            for p in sorted(root.glob("*/*/TASK.md"))
        }
        if not found:
            raise FileNotFoundError(
                f"No tasks found: add {root}/<area>/<task>/TASK.md (see my_agent/README.md)"
            )
        return found

    def tasks(self, split: str = "all") -> list[str]:
        return select(self._discover(), split, self.split_file, benchmark="my")

    def reference_domain_order(self) -> list[str]:
        return sorted(set(self._discover().values()))

    def _prompts(self, domain: str) -> BenchPrompts:
        try:
            return replace(
                JB.JOBBENCH_BASE,
                work=self.agent["work"],
                domain_word=self.agent["domain_word"],
                domain_guidance=self.agent["guidance"].get(domain, ""),
            )
        except ValueError as exc:
            raise AgentConfigError(
                f"{self.agent_dir / 'agent.toml'}: {exc} The improver must not learn how the "
                "work is graded."
            ) from None

    def prompts_for(self, task_id: str) -> BenchPrompts:
        return self._prompts(self.domain_of(task_id))

    def _user_task(self, task_id: str) -> Path:
        if task_id.count("/") != 1 or ".." in task_id or task_id.startswith("/"):
            raise ValueError(f"malformed task id {task_id!r} (expected '<area>/<task>')")
        return self.agent_dir / "tasks" / task_id

    def _dataset_task(self, task_id: str) -> Path:
        """The task as the runner expects it: task_folder/ with TASK_INSTRUCTIONS.txt and the
        input files, rebuilt whenever the files in the agent folder change. Graders stay out."""
        src = self._user_task(task_id)
        dest = self.source / task_id
        if not (src / "TASK.md").is_file():
            raise FileNotFoundError(f"{src / 'TASK.md'} is missing")
        files = _visible_files(src)
        digest = _digest(files, src)
        stamp = dest / ".source-digest"
        with _SOURCE_LOCK:
            if stamp.is_file() and stamp.read_text().strip() == digest:
                return dest
            tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
            shutil.rmtree(tmp, ignore_errors=True)
            folder = tmp / "task_folder"
            for p in files:
                rel = p.relative_to(src)
                target = folder / ("TASK_INSTRUCTIONS.txt" if rel.as_posix() == "TASK.md" else rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, target)
            (tmp / ".source-digest").write_text(digest + "\n")
            shutil.rmtree(dest, ignore_errors=True)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, dest)
        return dest

    def _ensure_store_task(self, task_id: str) -> Path:
        """Copy the current task inputs into the run store, replacing an outdated copy."""
        src = self._dataset_task(task_id) / "task_folder"
        dst = self.store / task_id / "task_folder"
        with _SOURCE_LOCK:
            if dst.is_dir() and RM.inputs_fingerprint("", dst) == RM.inputs_fingerprint("", src):
                return dst
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(src, dst)
        return dst

    def _details_candidates(self, task_id: str, label: str) -> tuple[Path | None, Path]:
        """Where this run's grade is cached; a re-roll deletes it with its parent directory."""
        return None, self.store / task_id / "eval_result" / label / "score.json"

    # -- harness and deliverables --------------------------------------------------------------

    def base_harness(self) -> Path:
        mine = self.agent_dir / "base"
        if mine.is_dir() and any(mine.iterdir()):
            if not HT.is_tree(self.substrate.surface(), mine):
                raise AgentConfigError(
                    f"{mine} is not a {self.substrate.surface().name} harness tree; "
                    "remove it to start from the stock harness"
                )
            return mine
        return super().base_harness()

    def _extract(self, run_dir: Path) -> dict:
        """JobBench's document reader when it is installed, otherwise plain text reads."""
        if (config.jb_repo() / "eval" / "judge.py").is_file():
            return super()._extract(run_dir)
        return self._raw_extract(Path(run_dir))

    # -- readiness ------------------------------------------------------------------------------

    def judge_model(self) -> str:
        """The rubric judge: TACKLE_JUDGE_MODEL when it is a provider/model ID, else the
        improver model."""
        judge = str(config.JUDGE_MODEL or "")
        return judge if "/" in judge else str(config.IMPROVER_MODEL or "")

    def preflight(self) -> None:
        self.substrate.preflight()
        if self.substrate.name == "cx":
            config.require("TACKLE_CODEX_API_KEY", needed_by="Codex rollouts")
            stale = codex_config_error()
            if stale is not None:
                raise RuntimeError(stale)
        ungraded, rubrics = [], False
        for task_id in self.tasks():
            src = self._user_task(task_id)
            has_check = (src / "check.py").is_file()
            has_rubric = bool(rubric_criteria(src / "rubric.md"))
            rubrics |= has_rubric
            if not (has_check or has_rubric):
                ungraded.append(task_id)
            self._dataset_task(task_id)
        if rubrics and "/" not in self.judge_model():
            raise RuntimeError(
                "rubric.md grading needs a provider/model judge: set TACKLE_JUDGE_MODEL "
                "(or TACKLE_IMPROVER_MODEL) to e.g. anthropic/<model>"
            )
        if ungraded:
            print(
                f"  [my] {len(ungraded)} task(s) have no check.py or rubric.md and cannot be "
                f"measured: {', '.join(ungraded[:5])}",
                flush=True,
            )

    # -- grading ------------------------------------------------------------------------------

    def _graders_digest(self, src: Path) -> str:
        files = [src / "check.py", src / "rubric.md"]
        files += sorted(p for p in (src / "expected").rglob("*") if p.is_file())
        return _digest([p for p in files if p.is_file()], src)

    def _run_check(self, src: Path, run_dir: Path, task_id: str) -> list[dict] | None:
        cmd = [
            sys.executable,
            str(src / "check.py"),
            str(run_dir),
            str(self._dataset_task(task_id) / "task_folder"),
        ]
        try:
            r = subprocess.run(
                cmd,
                cwd=src,
                env=config.scrub_env(),
                capture_output=True,
                text=True,
                timeout=600,
            )
            if r.returncode != 0:
                raise ValueError(f"exit {r.returncode}: {r.stderr.strip()[-300:]}")
            return parse_check_output(r.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            print(f"  [my] check.py failed for {task_id}: {exc}", flush=True)
            return None

    def _judge_rubric(
        self, src: Path, run_dir: Path, task_id: str, criteria: list[str], audit: Path
    ) -> list[dict] | None:
        if not self.delivered(run_dir):
            return [
                {"criterion": c, "pass": False, "reason": "nothing delivered", "grader": "rubric"}
                for c in criteria
            ]
        prop = Proposer(
            ChannelSpec("opencode", self.judge_model(), steps=40, timeout=900), audit_dir=audit
        )
        with tempfile.TemporaryDirectory(prefix="tackle-judge-") as td:
            ctx = Path(td)
            (ctx / "deliverables").mkdir()
            shutil.copy(src / "TASK.md", ctx / "TASK.md")
            for name, text in sorted(self.deliverable_files(run_dir).items()):
                safe = name.replace("/", "__").replace("\\", "__")
                (ctx / "deliverables" / f"{safe}.txt").write_text(str(text), encoding="utf-8")
            mission = JUDGE_MISSION.format(
                criteria="\n".join(f"C{i}: {c}" for i, c in enumerate(criteria, 1))
            )
            try:
                reply = prop.call(mission, ctx, f"judge-{run_dir.name}")
            except ProposerError as exc:
                print(f"  [my] rubric judge failed for {task_id}: {exc}", flush=True)
                return None
        verdicts = parse_verdicts(reply.text, len(criteria))
        if verdicts is None:
            prop.forget(reply)
            print(f"  [my] rubric judge reply unreadable for {task_id}", flush=True)
            return None
        return [
            {"criterion": c, "pass": ok, "reason": why, "grader": "rubric"}
            for c, (ok, why) in zip(criteria, verdicts, strict=True)
        ]

    def score(self, run_dir: Path, task_id: str) -> dict | None:
        """check.py and rubric.md results, one point per criterion. None when a grader failed
        or the task has no grader: that is "not measured", never a zero."""
        run_dir = Path(run_dir)
        src = self._user_task(task_id)
        result_dir = self.store / task_id / "eval_result" / run_dir.name
        cache = result_dir / "score.json"
        graders = self._graders_digest(src)
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if cached.get("graders") == graders:
                return cached
        except (OSError, ValueError, AttributeError):
            pass
        results: list[dict] = []
        if (src / "check.py").is_file():
            got = self._run_check(src, run_dir, task_id)
            if got is None:
                return None
            results += got
        criteria = rubric_criteria(src / "rubric.md")
        if criteria:
            got = self._judge_rubric(src, run_dir, task_id, criteria, result_dir / "judge")
            if got is None:
                return None
            results += got
        if not results:
            return None
        n_passed = sum(1 for r in results if r["pass"])
        out = {
            "n_passed": n_passed,
            "n_criteria": len(results),
            "all_pass": n_passed == len(results),
            "metric": "criteria",
            "graders": graders,
            "criteria": results,
        }
        result_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out, indent=2), encoding="utf-8")
        return out


__all__ = ["CustomAdapter", "AgentConfigError", "load_agent", "rubric_criteria"]

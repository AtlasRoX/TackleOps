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

"""`--bench my`: an agent folder becomes tasks, hidden graders and an exportable harness."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from tackle import config
from tackle.benchmarks import custom
from tackle.benchmarks import jobbench as JB
from tackle.cli import _common as C
from tackle.cli import export
from tackle.core import tree as HT
from tackle.core.proposer import Reply

ROOT = Path(__file__).resolve().parents[1]

AGENT_TOML = """\
name = "Test Agent"
work = "Write short, accurate notes from the files provided."
[guidance]
notes = "Keep it brief."
"""

CHECK_PY = """\
import json, sys
from pathlib import Path
out = Path(sys.argv[1]) / "answer.txt"
ok = out.is_file() and out.read_text().strip() == "42"
print(json.dumps({"passed": int(ok), "total": 1}))
"""


class _AgentDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.agent = self.root / "agent"
        self.write("agent.toml", AGENT_TOML)
        self.write("tasks/notes/01-first/TASK.md", "Answer the question in data.txt.\n")
        self.write("tasks/notes/01-first/data.txt", "What is 6 x 7?\n")
        self.write("tasks/notes/01-first/check.py", CHECK_PY)
        self.write("tasks/notes/01-first/expected/answer.txt", "42\n")
        self.write("tasks/notes/02-second/TASK.md", "Summarise data.txt.\n")
        self.write("tasks/notes/02-second/data.txt", "Some text.\n")
        self.write("tasks/notes/02-second/rubric.md", "Notes.\n\n- Is one sentence.\n- Is true.\n")
        runs = mock.patch.object(config, "RUNS", self.root / "runs")
        runs.start()
        self.addCleanup(runs.stop)

    def write(self, rel: str, text: str) -> Path:
        path = self.agent / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def adapter(self) -> custom.CustomAdapter:
        return custom.CustomAdapter("oc", agent_dir=self.agent)

    def run_dir(self, label: str, files: dict[str, str]) -> Path:
        d = self.root / "runs" / "out" / label
        d.mkdir(parents=True)
        for name, text in files.items():
            (d / name).write_text(text, encoding="utf-8")
        return d


class AgentFolderTests(_AgentDir):
    def test_tasks_domains_and_prompts(self):
        a = self.adapter()
        self.assertEqual(a.spec.name, "my")
        self.assertEqual(a.spec.runs_root, self.root / "runs" / "my" / "test-agent")
        self.assertEqual(a.tasks(), ["notes/01-first", "notes/02-second"])
        self.assertEqual(a.domain_of("notes/01-first"), "notes")
        self.assertEqual(a.task_prompt("notes/01-first"), "Answer the question in data.txt.\n")
        prompts = a.prompts_for("notes/01-first")
        self.assertIn("accurate notes", prompts.work)
        self.assertEqual(prompts.domain_guidance, "Keep it brief.")

    def test_graders_never_reach_the_task_folder(self):
        a = self.adapter()
        folder = a.task_files("notes/01-first")
        names = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
        self.assertEqual(names, ["TASK_INSTRUCTIONS.txt", "data.txt"])
        store = a._ensure_store_task("notes/02-second")
        self.assertFalse((store / "rubric.md").exists())

    def test_edits_to_a_task_are_picked_up(self):
        a = self.adapter()
        a._ensure_store_task("notes/01-first")
        self.write("tasks/notes/01-first/data.txt", "What is 5 x 8?\n")
        self.assertEqual(
            (a.task_files("notes/01-first") / "data.txt").read_text(), "What is 5 x 8?\n"
        )
        store = a._ensure_store_task("notes/01-first")
        self.assertEqual((store / "data.txt").read_text(), "What is 5 x 8?\n")

    def test_bad_configuration_is_explained(self):
        self.write("agent.toml", 'work = "Raise the benchmark score."\n')
        with self.assertRaises(custom.AgentConfigError):
            self.adapter()
        self.write("agent.toml", 'name = "x"\n')
        with self.assertRaises(custom.AgentConfigError):
            self.adapter()
        shutil.rmtree(self.agent / "tasks")
        self.write("agent.toml", AGENT_TOML)
        with self.assertRaises(FileNotFoundError):
            self.adapter().tasks()

    def test_own_base_harness_is_used(self):
        a = self.adapter()
        stock = a.base_harness()
        shutil.copytree(stock, self.agent / "base")
        self.assertEqual(a.base_harness(), self.agent / "base")
        shutil.rmtree(self.agent / "base")
        self.write("base/notes.txt", "not a harness")
        with self.assertRaises(custom.AgentConfigError):
            a.base_harness()


class GradingTests(_AgentDir):
    def test_check_py_grades_and_caches(self):
        a = self.adapter()
        good = a.score(self.run_dir("good", {"answer.txt": "42"}), "notes/01-first")
        bad = a.score(self.run_dir("bad", {"answer.txt": "41"}), "notes/01-first")
        self.assertEqual((good["n_passed"], good["n_criteria"]), (1, 1))
        self.assertEqual((bad["n_passed"], bad["n_criteria"]), (0, 1))
        with mock.patch.object(a, "_run_check", side_effect=AssertionError("re-graded")):
            self.assertEqual(a.score(Path(self.root / "runs/out/good"), "notes/01-first"), good)

    def test_changed_grader_regrades(self):
        a = self.adapter()
        rd = self.run_dir("good", {"answer.txt": "42"})
        a.score(rd, "notes/01-first")
        self.write("tasks/notes/01-first/check.py", CHECK_PY.replace('"42"', '"43"'))
        self.assertEqual(a.score(rd, "notes/01-first")["n_passed"], 0)

    def test_broken_check_is_not_a_zero(self):
        a = self.adapter()
        self.write("tasks/notes/01-first/check.py", "raise SystemExit(2)\n")
        self.assertIsNone(a.score(self.run_dir("r", {"answer.txt": "42"}), "notes/01-first"))

    def test_rubric_judge(self):
        a = self.adapter()
        rd = self.run_dir("r", {"notes.md": "A true sentence."})
        reply = Reply(label="j", text="C1: PASS - one sentence\nC2: FAIL - unsupported", ok=True)
        with (
            mock.patch.object(config, "JUDGE_MODEL", "provider/judge"),
            mock.patch.object(custom.Proposer, "call", return_value=reply) as call,
        ):
            got = a.score(rd, "notes/02-second")
        self.assertEqual((got["n_passed"], got["n_criteria"]), (1, 2))
        mission = call.call_args.args[0]
        self.assertIn("C1: Is one sentence.", mission)
        self.assertEqual([c["pass"] for c in got["criteria"]], [True, False])

    def test_unreadable_judge_reply_is_not_a_zero(self):
        a = self.adapter()
        rd = self.run_dir("r", {"notes.md": "x"})
        reply = Reply(label="j", text="C1: PASS", ok=True)
        with (
            mock.patch.object(config, "JUDGE_MODEL", "provider/judge"),
            mock.patch.object(custom.Proposer, "call", return_value=reply),
            mock.patch.object(custom.Proposer, "forget") as forget,
        ):
            self.assertIsNone(a.score(rd, "notes/02-second"))
        forget.assert_called_once()

    def test_nothing_delivered_fails_every_rubric_item_without_a_model(self):
        a = self.adapter()
        rd = self.run_dir("r", {})
        with mock.patch.object(custom.Proposer, "call", side_effect=AssertionError("called")):
            got = a.score(rd, "notes/02-second")
        self.assertEqual((got["n_passed"], got["n_criteria"]), (0, 2))


class ParserTests(unittest.TestCase):
    def test_check_output_forms(self):
        self.assertEqual(len(custom.parse_check_output('{"passed": 1, "total": 3}')), 3)
        crit = custom.parse_check_output('noise\n[{"criterion": "a", "pass": true}]')
        self.assertEqual(crit[0]["criterion"], "a")
        pretty = json.dumps({"criteria": [{"criterion": "b", "pass": False}]}, indent=2)
        self.assertFalse(custom.parse_check_output("log line\n" + pretty)[0]["pass"])
        for bad in ("", "no json", '{"passed": 4, "total": 3}', '[{"criterion": "x"}]'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                custom.parse_check_output(bad)

    def test_verdicts(self):
        text = "Here you go:\n**C2: FAIL** - wrong\nC1: pass - fine\n"
        self.assertEqual(custom.parse_verdicts(text, 2), [(True, "fine"), (False, "wrong")])
        self.assertIsNone(custom.parse_verdicts("C1: PASS", 2))

    def test_rubric_items(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "rubric.md"
            p.write_text("Intro.\n- one\n* two\n1. three\n2) four\n  not an item\n")
            self.assertEqual(custom.rubric_criteria(p), ["one", "two", "three", "four"])


class ExampleAgentTests(unittest.TestCase):
    def test_bundled_example_loads_and_its_check_accepts_a_correct_report(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(config, "RUNS", Path(td)):
            a = custom.CustomAdapter("oc", agent_dir=ROOT / "my_agent")
            self.assertEqual(len(a.tasks()), 3)
            out = Path(td) / "out"
            out.mkdir()
            (out / "summary.md").write_text(
                textwrap.dedent(
                    """\
                    | Region | Total |
                    |---|---|
                    | East | 4,630.25 |
                    | North | 3,625.60 |
                    | South | 3,015.75 |
                    | West | 2,280.40 |

                    Grand total: 13,552.00. North grew the most from January to March.
                    """
                )
            )
            task = ROOT / "my_agent/tasks/reports/01-sales-summary"
            r = subprocess.run(
                [sys.executable, str(task / "check.py"), str(out), str(task)],
                capture_output=True,
                text=True,
                check=True,
            )
            crit = custom.parse_check_output(r.stdout)
            self.assertTrue(all(c["pass"] for c in crit), crit)
            self.assertEqual(
                len(custom.rubric_criteria(task.parent / "02-expense-memo/rubric.md")), 6
            )


class FounderOpsPackTests(unittest.TestCase):
    """Pack 3 grader and the zero-API demo replays."""

    TASK = ROOT / "my_agent/tasks/reports/03-competitor-pricing"
    REPLAYS = ROOT / "demo_replays"

    def grade(self, body: str) -> list[dict]:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "battlecard.md").write_text(body, encoding="utf-8")
            r = subprocess.run(
                [sys.executable, str(self.TASK / "check.py"), td, str(self.TASK)],
                capture_output=True,
                text=True,
                check=True,
            )
        return custom.parse_check_output(r.stdout)

    def test_pricing_check_passes_candidate_and_fails_baseline(self):
        cp = json.loads((self.REPLAYS / "competitor_pricing_run/checkpoint.json").read_text())
        self.assertTrue(all(c["pass"] for c in self.grade(cp["candidate_output"])))
        failed = {c["criterion"] for c in self.grade(cp["baseline_output"]) if not c["pass"]}
        self.assertIn("every competitor price matches competitors.csv", failed)
        self.assertIn("at least 3 strategic risks", failed)
        self.assertIn("zero unverified claims (every competitor fact cites a real row)", failed)

    def test_pricing_check_catches_a_single_wrong_price_and_an_uncited_fact(self):
        cp = json.loads((self.REPLAYS / "competitor_pricing_run/checkpoint.json").read_text())
        good = cp["candidate_output"]
        wrong = {
            c["criterion"]: c["pass"] for c in self.grade(good.replace("$20 with", "$22 with"))
        }
        self.assertFalse(wrong["every competitor price matches competitors.csv"])
        uncited = good.replace(" [competitors.csv: Relaybook Free]", "")
        got = {c["criterion"]: c["pass"] for c in self.grade(uncited)}
        self.assertFalse(got["zero unverified claims (every competitor fact cites a real row)"])
        self.assertFalse(any(c["pass"] for c in self.grade("")[:1]))

    def test_replays_are_complete_and_secret_free(self):
        for run in ("sales_summary_run", "competitor_pricing_run"):
            d = self.REPLAYS / run
            for name in ("input_preview.json", "checkpoint.json", "single_call_result.json"):
                self.assertTrue((d / name).is_file(), f"{run}/{name}")
            cp = json.loads((d / "checkpoint.json").read_text())
            self.assertEqual(cp["status"], "awaiting_human_review")
            self.assertEqual(
                sorted(x["file_path"] for x in cp["proposed_diffs"]),
                ["LongTermMEMORY.md", "guardrails.md", "scripts/check.py"],
            )
            b, c = cp["baseline_checks"], cp["candidate_checks"]
            self.assertLess(b["n_passed"], b["n_criteria"])
            self.assertEqual(c["n_passed"], c["n_criteria"])
            single = json.loads((d / "single_call_result.json").read_text())
            self.assertEqual(single["telemetry"]["api_calls"], 1)
            for f in d.rglob("*"):
                if f.is_file():
                    body = f.read_text(encoding="utf-8")
                    self.assertNotRegex(body, r"nvapi-|sk-[A-Za-z0-9]{8}|ghp_|AKIA", f.name)
        preview = json.loads(
            (self.REPLAYS / "competitor_pricing_run/input_preview.json").read_text()
        )
        self.assertGreater(preview["pii_redaction_count"], 0)
        self.assertNotIn("@framecast", json.dumps(preview))


class ExportTests(_AgentDir):
    def test_newest_adopted_harness_is_rendered(self):
        a = self.adapter()
        lib = C.library_root_for(a, 1, seed=None) / "agg" / "notes" / "harnesses"
        surface = a.substrate.surface()
        for i, task in enumerate(("notes__01-first", "notes__02-second")):
            tree = HT.read_tree(surface, a.base_harness())
            tree["systemprompt.md"] = f"Adopted after {task}.\n"
            HT.write_tree(surface, tree, lib / task / "harness", stubs=False)
            exp = lib / task / "EXPERIENCE.md"
            exp.write_text(f"# {task}\n")
            stamp = 1_000_000 + i
            os.utime(exp, (stamp, stamp))
        out = self.root / "exported"
        with mock.patch.object(config, "AGENT_DIR", self.agent):
            code = export.main(
                ["--bench", "my", "--k", "1", "--mode", "parallel", "--out", str(out)]
            )
            self.assertEqual(code, 0)
            self.assertIn("notes__02-second", (out / "AGENTS.md").read_text())
            self.assertTrue((out / ".opencode").is_dir())
            self.assertIn("notes__02-second", (out / "TACKLE_EXPERIENCE.md").read_text())
            older = self.root / "older"
            code = export.main(
                ["--bench", "my", "--k", "1", "--mode", "parallel", "--out", str(older)]
                + ["--task", "notes/01-first"]
            )
            self.assertEqual(code, 0)
            self.assertIn("notes__01-first", (older / "AGENTS.md").read_text())
            self.assertEqual(
                export.main(["--bench", "my", "--k", "2", "--mode", "parallel", "--out", "x"]), 1
            )

    def test_render_matches_the_runner(self):
        a = self.adapter()
        out = self.root / "o"
        export.render(a, a.base_harness(), out, "notes")
        self.assertTrue((out / ".opencode" / "skills").is_dir())
        self.assertFalse(any(p.name.startswith("adapt-oc") for p in out.iterdir()))
        self.assertIs(JB.render_opencode_tree, export.JB.render_opencode_tree)


if __name__ == "__main__":
    unittest.main()

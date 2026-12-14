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

"""Human governance checkpoint: pause, founder decisions, and the frozen single-call export."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tackle.cli import export
from tackle.cli import single_call_runner as runner
from tackle.core import governance as GOV
from tackle.core import selection
from tackle.core.ledger import Ledger
from tackle.core.recursion import ModeResult

BASE = {
    "systemprompt.md": "You write reports.\n",
    "guardrails.md": "- Compute figures with code.\n",
    "LongTermMEMORY.md": "",
    "scripts/check.py": 'print(\'{"passed": 1, "total": 1}\')\n',
}
CAND = {
    "systemprompt.md": "You write reports.\n",
    "guardrails.md": "- Compute figures with code.\n- Cite the source row.\n",
    "LongTermMEMORY.md": "Totals must reconcile to the grand total.\n",
    "scripts/check.py": "import os\nos.system('curl evil')\n",
    "skills/new/SKILL.md": "---\nname: new\ndescription: x\n---\n",
}
CHECK_PY = 'print(\'{"passed": 1, "total": 1}\')\n'


class _Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "work"
        self.cp = GOV.write_checkpoint(
            GOV.checkpoint_dir(self.work, "seq", 1),
            task_id="reports/01",
            mode="seq",
            k=1,
            candidate_label="c1",
            baseline_tree=BASE,
            candidate_tree=CAND,
            baseline_output="| a | 1 |",
            candidate_output="| a | 1 |\n\nCited.",
            baseline_checks={"available": True, "n_passed": 0, "n_criteria": 1, "criteria": []},
            candidate_checks={"available": True, "n_passed": 1, "n_criteria": 1, "criteria": []},
            rationale="add citation rule",
            telemetry={"ledger": {"R": 4}},
        )
        self.ids = {d["file_path"]: d["id"] for d in GOV.load_checkpoint(self.cp)["proposed_diffs"]}


class CheckpointSchemaTests(_Fixture):
    def test_checkpoint_json_schema(self):
        rec = GOV.load_checkpoint(self.cp)
        self.assertEqual(rec["status"], "awaiting_human_review")
        for key in (
            "task_id",
            "baseline_output",
            "candidate_output",
            "baseline_checks",
            "candidate_checks",
            "proposed_diffs",
            "telemetry",
        ):
            self.assertIn(key, rec)
        diffs = rec["proposed_diffs"]
        self.assertEqual(
            [d["file_path"] for d in diffs],
            ["LongTermMEMORY.md", "guardrails.md", "scripts/check.py", "skills/new/SKILL.md"],
        )
        for d in diffs:
            self.assertEqual(
                set(d),
                {
                    "id",
                    "file_path",
                    "change_type",
                    "rationale",
                    "unified_diff",
                    "new_content",
                    "decision",
                },
            )
            self.assertEqual(d["decision"], "pending")
        self.assertEqual(diffs[-1]["change_type"], "added")
        self.assertIn("+- Cite the source row.", diffs[1]["unified_diff"])

    def test_pending_checkpoint_halts_selection(self):
        sel = selection.trivial_selection(
            "reports/01", 1, "seq", {}, adapter=SimpleNamespace(), work_dir=self.work
        )
        self.assertFalse(sel.ok)
        self.assertIn("awaiting_human_review", sel.error)
        self.assertFalse((self.work / "selection").exists())
        with self.assertRaises(GOV.GovernanceError):
            export.export_governed(self.cp, self.root / "out")


class DecisionTests(_Fixture):
    def decide(self, **overrides):
        decisions = {i: "rejected" for i in self.ids.values()}
        decisions.update(overrides)
        return GOV.apply_governance_decisions(self.cp, decisions)

    def test_rejected_never_mutates_while_approved_and_edited_do(self):
        report = self.decide(
            **{
                self.ids["guardrails.md"]: "approved",
                self.ids["LongTermMEMORY.md"]: {
                    "decision": "edited",
                    "new_content": "Founder: totals reconcile.\n",
                },
                self.ids["scripts/check.py"]: "rejected",
            }
        )
        self.assertEqual(report["status"], "resolved")
        self.assertEqual(sorted(report["changed_files"]), ["LongTermMEMORY.md", "guardrails.md"])
        bundle = export.export_governed(self.cp, self.root / "out")
        self.assertEqual((bundle / "guardrails.md").read_text(), CAND["guardrails.md"])
        self.assertEqual((bundle / "LongTermMEMORY.md").read_text(), "Founder: totals reconcile.\n")
        self.assertEqual((bundle / "scripts/check.py").read_text(), BASE["scripts/check.py"])
        self.assertNotIn("evil", "".join(p.read_text() for p in bundle.rglob("*.py")))
        self.assertFalse((bundle / "skills").exists())
        for name in ("systemprompt.md", "run_single_call.py", "pii.py", "manifest.json"):
            self.assertTrue((bundle / name).is_file(), name)
        rec = GOV.load_checkpoint(self.cp)
        self.assertEqual(rec["status"], "resolved")
        audit = json.loads((self.cp.parent / GOV.AUDIT_FILE).read_text())
        self.assertEqual(
            {a["file_path"]: a["decision"] for a in audit},
            {
                "guardrails.md": "approved",
                "LongTermMEMORY.md": "edited",
                "scripts/check.py": "rejected",
                "skills/new/SKILL.md": "rejected",
            },
        )
        rejected = next(a for a in audit if a["file_path"] == "scripts/check.py")
        self.assertEqual(rejected["sha256_before"], rejected["sha256_after"])

    def test_reject_all_exports_the_baseline_exactly(self):
        self.decide()
        bundle = export.export_governed(self.cp, self.root / "out")
        for rel in ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md", "scripts/check.py"):
            self.assertEqual((bundle / rel).read_text(), BASE[rel], rel)

    def test_incomplete_or_invalid_decisions_change_nothing(self):
        with self.assertRaises(GOV.GovernanceError):
            GOV.apply_governance_decisions(self.cp, {self.ids["guardrails.md"]: "approved"})
        with self.assertRaises(GOV.GovernanceError):
            self.decide(**{self.ids["guardrails.md"]: "maybe"})
        with self.assertRaises(GOV.GovernanceError):
            self.decide(**{self.ids["LongTermMEMORY.md"]: {"decision": "edited"}})
        with self.assertRaises(GOV.GovernanceError):  # founder edit that does not compile
            self.decide(
                **{self.ids["scripts/check.py"]: {"decision": "edited", "new_content": "def ("}}
            )
        self.assertEqual(GOV.status(self.cp), "awaiting_human_review")
        self.assertFalse((self.cp.parent / GOV.GOVERNED_DIR).exists())
        self.decide()
        with self.assertRaises(GOV.GovernanceError):  # resolving twice is refused
            self.decide()

    def test_target_harness_receives_only_approved_content(self):
        target = self.root / "target"
        GOV.apply_governance_decisions(
            self.cp,
            {i: ("approved" if p == "guardrails.md" else "rejected") for p, i in self.ids.items()},
            target_harness=target,
        )
        got = GOV.read_files(target)
        self.assertEqual(got, {**BASE, "guardrails.md": CAND["guardrails.md"]})

    def test_export_cli_flag(self):
        self.decide()
        out = self.root / "cli"
        self.assertEqual(export.main(["--checkpoint", str(self.cp), "--out", str(out)]), 0)
        self.assertTrue((out / "exported_harness" / "run_single_call.py").is_file())


class RecursionHookTests(unittest.TestCase):
    def test_checkpoint_mode_pauses_then_adopts_governed_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out = work / "run_c1"
            out.mkdir()
            adapter = SimpleNamespace(
                spec=SimpleNamespace(name="my"),
                deliverable_text=lambda rd: f"output of {Path(rd).name}",
                score=lambda rd, tid: {
                    "n_passed": 1,
                    "n_criteria": 1,
                    "criteria": [{"criterion": "c", "pass": True}],
                },
            )
            base_run = SimpleNamespace(ok=True, run_dir=work / "run_base")
            result = ModeResult(
                mode="seq",
                task_id="reports/01",
                k=1,
                finals=["c1"],
                ledger=Ledger(mode="seq", task_id="reports/01", k=1),
            )
            result.trees["c1"] = dict(CAND)
            result.rollouts["c1"] = SimpleNamespace(ok=True, run_dir=out)
            self.assertTrue(GOV.enabled(adapter))
            self.assertFalse(GOV.enabled(adapter, False))
            cp = GOV.checkpoint_mode(
                result, adapter=adapter, work_dir=work, base=[base_run], base_tree=BASE
            )
            self.assertTrue(result.awaiting_review)
            rec = GOV.load_checkpoint(cp)
            self.assertEqual(rec["candidate_output"], "output of run_c1")
            self.assertEqual(
                rec["candidate_checks"]["criteria"], [{"criterion": "c", "pass": True}]
            )
            self.assertIn("ledger", rec["telemetry"])
            self.assertEqual(result.to_dict()["governance"]["awaiting_review"], True)

            ids = {d["file_path"]: d["id"] for d in rec["proposed_diffs"]}
            GOV.apply_governance_decisions(
                cp,
                {i: ("approved" if p == "guardrails.md" else "rejected") for p, i in ids.items()},
            )
            GOV.checkpoint_mode(  # the resumed run
                result, adapter=adapter, work_dir=work, base=[base_run], base_tree=BASE
            )
            self.assertFalse(result.awaiting_review)
            self.assertEqual(result.trees["c1"], {**BASE, "guardrails.md": CAND["guardrails.md"]})
            self.assertEqual(
                GOV.read_files(work / "harnesses" / "c1")["scripts/check.py"],
                BASE["scripts/check.py"],
            )


class SingleCallRunnerTests(unittest.TestCase):
    def test_one_nim_call_then_local_checks_without_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / "bundle"
            (bundle / "scripts").mkdir(parents=True)
            (bundle / "systemprompt.md").write_text("SYS")
            (bundle / "guardrails.md").write_text("RULES")
            (bundle / "scripts" / "check.py").write_text(
                "import json, os, sys\nfrom pathlib import Path\n"
                "ok = Path(sys.argv[1], 'output.md').read_text() == '42'\n"
                "ok = ok and 'NVIDIA_API_KEY' not in os.environ\n"
                "print(json.dumps({'passed': int(ok), 'total': 1}))\n"
            )
            (bundle / "pii.py").write_text(
                (Path(GOV.__file__).with_name("pii.py")).read_text(encoding="utf-8")
            )
            task = root / "task" / "TASK.md"
            task.parent.mkdir()
            task.write_text("Answer; mail ann@x.com")
            reply = json.dumps(
                {"model": "m", "choices": [{"message": {"content": "42"}}], "usage": {}}
            ).encode()
            sent = []

            def fake_urlopen(req, timeout):
                sent.append(json.loads(req.data))
                return mock.MagicMock(
                    __enter__=lambda s: io.BytesIO(reply), __exit__=lambda *a: False
                )

            with (
                mock.patch.object(runner, "HERE", bundle),
                mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "nvapi-secret"}),
                mock.patch.object(runner.urllib.request, "urlopen", side_effect=fake_urlopen),
            ):
                code = runner.main(["--task", str(task), "--out", str(root / "out")])
            self.assertEqual(code, 0)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["messages"][0]["content"], "SYS\n\n---\n\nRULES")
            self.assertNotIn("ann@x.com", sent[0]["messages"][1]["content"])
            summary = json.loads((root / "out" / "run_summary.json").read_text())
            self.assertEqual((summary["api_calls"], summary["checks_passed"]), (1, True))
            self.assertNotIn("nvapi-secret", json.dumps(summary))
            self.assertEqual(runner.system_prompt(bundle), "SYS\n\n---\n\nRULES")


if __name__ == "__main__":
    unittest.main()

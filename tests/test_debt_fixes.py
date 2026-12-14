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

"""Regressions for the technical-debt fixes: leak tripwires stop a mode, a reflection failure
keeps the finished selection, unusable replies are not cached as good ones, JobBench's
domain lens applies, the run wrappers judge the run they started, and WorkBuddy job YAMLs
are private and swept."""

import dataclasses
import json
import os
import shutil
import stat
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from tackle.benchmarks import jobbench, workbuddy
from tackle.core import context, schedule
from tackle.core import proposer as proposer_mod
from tackle.core.proposer import Proposer, Reply
from tackle.demo import DemoAdapter, DemoProposer

ROOT = Path(__file__).resolve().parents[1]


class _Base(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.adapter = DemoAdapter(self.root)
        self.spec = self.adapter.spec.channels["proposer"]

    def run_stream(self, k, prop, selector=None):
        return schedule.run_domain(
            "accounting",
            self.adapter.tasks(),
            k,
            adapter=self.adapter,
            prop=prop,
            selector_prop=selector or prop,
            runs_root=self.adapter.spec.runs_root,
            library_root=self.root / "library" / str(k),
        )

    def summary(self, k, task_id):
        path = self.adapter.spec.runs_root / f"demo-oc-agg{k}" / task_id / "summary.json"
        return json.loads(path.read_text())


class LeakTripwireTests(_Base):
    def test_leak_stops_the_mode_instead_of_falling_back(self):
        leak = context.LeakError("answer-key path(s) would enter model context: answer.json")
        with mock.patch.object(context, "build", side_effect=leak):
            self.run_stream(1, DemoProposer(self.spec))
        for task_id in self.adapter.tasks():
            got = self.summary(1, task_id)
            self.assertEqual(got["status"], "partial")
            for mode in ("agg", "seq"):
                self.assertFalse(got["modes"][mode]["ok"])
                self.assertIn("answer-key", got["modes"][mode]["error"])

    def test_evidence_infrastructure_failure_marks_the_mode_not_ok(self):
        with mock.patch.object(context, "build", side_effect=OSError("disk gone")):
            self.run_stream(1, DemoProposer(self.spec))
        for task_id in self.adapter.tasks():
            got = self.summary(1, task_id)
            for mode in ("agg", "seq"):
                stages = got["modes"][mode]["stages"]
                self.assertTrue(stages and all(s["execution_failed"] for s in stages))
                self.assertFalse(got["modes"][mode]["ok"])

    def test_leak_error_is_still_a_value_error(self):
        self.assertTrue(issubclass(context.LeakError, ValueError))


class ReflectionFailureTests(_Base):
    def test_reflection_failure_keeps_the_selection_and_skips_the_library(self):
        boom = RuntimeError("reflection evidence could not be built")
        with mock.patch("tackle.core.selection.reflect_adoption", side_effect=boom):
            self.run_stream(1, DemoProposer(self.spec))
        for task_id in self.adapter.tasks():
            got = self.summary(1, task_id)
            for mode in ("agg", "seq"):
                self.assertTrue(got["modes"][mode]["ok"])
                sel = got["selections"][mode]
                self.assertTrue(sel["ok"])
                self.assertTrue(sel["chosen_label"])
                self.assertIn("RuntimeError", sel["reflection_error"])
                self.assertEqual(sel["experience"], {})
            self.assertTrue(any("reflection failed" in e for e in got["errors"]))
        entries = list((self.root / "library").rglob("EXPERIENCE.md"))
        self.assertEqual(entries, [])


class ReplyCacheTests(_Base):
    def test_non_json_cli_output_with_failing_exit_is_an_error(self):
        self.assertTrue(proposer_mod._parse_json("Error: not logged in")["_unparsed"])
        self.assertNotIn("_unparsed", proposer_mod._parse_json('{"result": "ok"}'))
        spec = dataclasses.replace(self.spec, kind="claude_cli")
        prop = Proposer(spec)
        done = subprocess.CompletedProcess([], 1, stdout="Error: not logged in", stderr="")
        with mock.patch.object(proposer_mod.subprocess, "run", return_value=done):
            text, _cost, err = prop._claude_cli(self.root, "mission", "", 10)
        self.assertEqual(text, "")
        self.assertIn("rc=1", err)

    def test_non_json_output_with_success_exit_is_still_a_reply(self):
        spec = dataclasses.replace(self.spec, kind="claude_cli")
        done = subprocess.CompletedProcess([], 0, stdout="plain answer", stderr="")
        with mock.patch.object(proposer_mod.subprocess, "run", return_value=done):
            text, _cost, err = Proposer(spec)._claude_cli(self.root, "mission", "", 10)
        self.assertEqual((text, err), ("plain answer", ""))

    def test_forget_evicts_a_cached_reply(self):
        prop = Proposer(self.spec, audit_dir=self.root / "audit")
        reply = Reply("select.agg2", "no choice here", True, cache_key="abc123")
        prop._write_audit(reply, "mission", "", "abc123")
        self.assertIsNotNone(prop._cached("select.agg2", "abc123"))
        prop.forget(reply)
        self.assertIsNone(prop._cached("select.agg2", "abc123"))

    def test_unparseable_selector_reply_is_forgotten(self):
        class NoChoiceSelector(DemoProposer):
            forgotten: list[str] = []

            def call(self, mission, context_dir, label, **kwargs):
                if label.startswith("select."):
                    reply = Reply(label, "I could not decide.", True, attempts=1)
                    self._calls.append(reply)
                    return reply
                return super().call(mission, context_dir, label, **kwargs)

            def forget(self, reply):
                type(self).forgotten.append(reply.label)

        selector = NoChoiceSelector(self.spec)
        self.run_stream(2, DemoProposer(self.spec), selector)
        self.assertTrue(NoChoiceSelector.forgotten)
        self.assertTrue(all(lbl.startswith("select.") for lbl in NoChoiceSelector.forgotten))


class JobBenchDomainTests(unittest.TestCase):
    def test_every_profession_maps_to_a_domain_lens(self):
        groups = jobbench.JOBBENCH_PROFESSION_GROUPS
        for profession in jobbench.JOBBENCH_PROFESSIONS:
            with self.subTest(profession=profession):
                self.assertIn(jobbench._norm(profession), groups)
        for group in groups.values():
            self.assertIn(group, jobbench.JOBBENCH_DOMAINS)

    def test_profession_domain_receives_the_group_lens(self):
        base = jobbench.jobbench_prompts()
        lawyers = jobbench.jobbench_prompts(domain="lawyers", profession="lawyers")
        lens = jobbench.JOBBENCH_DOMAINS["Other (Legal·Sales·Sci·Edu)"]
        self.assertNotEqual(base, lawyers)
        self.assertIn(lens[:40], json.dumps(dataclasses.asdict(lawyers), ensure_ascii=False))


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "needs POSIX bash")
class RunWrapperTests(unittest.TestCase):
    def test_k_mode_and_subset_reach_judge_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp)
            log = bin_dir / "calls.log"
            for name in ("tackle", "tackle-check", "tackle-judge", "tackle-report"):
                script = bin_dir / name
                script.write_text(
                    textwrap.dedent(f"""\
                        #!/usr/bin/env bash
                        echo "{name} $*" >> "{log}"
                    """)
                )
                script.chmod(0o755)
            env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "SUBSET": "web"}
            subprocess.run(
                [
                    "bash",
                    str(ROOT / "scripts/run_workbuddy.sh"),
                    "--k",
                    "2",
                    "--mode=sequential",
                    "--subset",
                    "code",
                    "--seed",
                    "3",
                ],
                env=env,
                check=True,
            )
            calls = log.read_text().splitlines()
        want = "--bench wb --subset code --substrate oc --k 2 --mode sequential --seed 3"
        judge = next(c for c in calls if c.startswith("tackle-judge "))
        report = next(c for c in calls if c.startswith("tackle-report "))
        self.assertEqual(judge, f"tackle-judge {want}")
        self.assertEqual(report, f"tackle-report {want}")


class WorkBuddyJobYamlTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    @unittest.skipUnless(os.name == "posix", "POSIX file modes")
    def test_job_yaml_is_owner_only_from_creation(self):
        path = self.root / "job.yaml"
        path.write_text("stale")
        path.chmod(0o644)
        workbuddy._write_private(path, "env_override:\n  VERTEX_PROXY_KEY: secret\n")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertIn("secret", path.read_text())

    def test_orphan_sweep_runs_once_and_spares_fresh_yamls(self):
        jobs = self.root / "configs" / "jobs"
        jobs.mkdir(parents=True)
        old = jobs / f"{workbuddy.EPHEMERAL_PREFIX}old.yaml"
        fresh = jobs / f"{workbuddy.EPHEMERAL_PREFIX}fresh.yaml"
        old.write_text("x")
        fresh.write_text("x")
        stale = time.time() - 2 * 86400
        os.utime(old, (stale, stale))
        with (
            mock.patch.object(workbuddy.config, "wb_repo", return_value=self.root),
            mock.patch.object(workbuddy, "_swept", False),
        ):
            workbuddy._sweep_once()
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists())
            old.write_text("x")
            os.utime(old, (stale, stale))
            workbuddy._sweep_once()
            self.assertTrue(old.exists())


if __name__ == "__main__":
    unittest.main()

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

"""Regressions for the second round of technical-debt fixes: .env parsing, executor identity
in completion markers, the cross-platform file lock, bridge settings files, LAB probe
failures, bundled-asset checksums, optional adapter hooks and shared process helpers."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tackle import config, install
from tackle.benchmarks import _common, lab
from tackle.cli import bridge, run_sweep
from tackle.core import runmark
from tackle.core.locks import file_lock
from tackle.core.spec import OPTIONAL_HOOKS, optional_hook


class _Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


class DotenvTests(_Tmp):
    def test_values(self):
        cases = {
            "plain": "plain",
            "  padded  ": "padded",
            "key#1": "key#1",
            "value # comment": "value",
            "value\t# comment": "value",
            '"quoted # kept"': "quoted # kept",
            '"quoted" # comment': "quoted",
            "'single # kept' # comment": "single # kept",
            "": "",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(config._dotenv_value(raw), want)

    def test_file_loading_keeps_shell_values(self):
        path = self.root / ".env"
        path.write_text(
            "# comment\n\nTACKLE_T_A=from-file # note\nTACKLE_T_B='x # y'\nTACKLE_T_C=file\n",
            encoding="utf-8",
        )
        keys = ("TACKLE_T_A", "TACKLE_T_B", "TACKLE_T_C")
        with mock.patch.dict(os.environ, {"TACKLE_T_C": "shell"}):
            for key in keys[:2]:
                os.environ.pop(key, None)
            config.load_dotenv(path)
            self.assertEqual([os.environ[k] for k in keys], ["from-file", "x # y", "shell"])

    def test_dotenv_switch_disables_loading(self):
        env = {**os.environ, "TACKLE_DOTENV": "0", "TACKLE_HOME": str(self.root)}
        (self.root / ".env").write_text("TACKLE_JUDGE_MODEL=from-file\n", encoding="utf-8")
        env.pop("TACKLE_JUDGE_MODEL", None)
        out = subprocess.run(
            [sys.executable, "-c", "import tackle.config as c; print(c.JUDGE_MODEL)"],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "")


class IdentityMarkerTests(_Tmp):
    def test_identity_change_blocks_reuse(self):
        ident = {"solver": "provider/a", "version": "1"}
        runmark.mark_complete(self.root, run_id="r1", identity=ident)
        self.assertTrue(runmark.is_complete(self.root, identity=ident))
        other = {**ident, "solver": "provider/b"}
        self.assertFalse(runmark.is_complete(self.root, identity=other))
        self.assertIn("executor identity", runmark.why_not(self.root, identity=other))

    def test_identity_is_key_order_independent(self):
        runmark.mark_complete(self.root, run_id="r1", identity={"a": 1, "b": 2})
        self.assertTrue(runmark.is_complete(self.root, identity={"b": 2, "a": 1}))

    def test_legacy_marker_stays_reusable(self):
        runmark.mark_complete(self.root, run_id="r1")
        self.assertTrue(runmark.is_complete(self.root, identity={"solver": "x"}))


class RunIdentityTests(_Tmp):
    def _args(self):
        return argparse.Namespace(
            substrate="oc", split="all", max_tasks=None, only_domains="", seed=None
        )

    def test_model_change_in_same_namespace_is_refused(self):
        with mock.patch.object(run_sweep, "_stream_for", return_value=(None, ["t1"])):
            with mock.patch.object(config, "JUDGE_MODEL", "judge-a"):
                run_sweep._check_identity(object(), self._args(), self.root)
                run_sweep._check_identity(object(), self._args(), self.root)
            with mock.patch.object(config, "JUDGE_MODEL", "judge-b"):
                with self.assertRaises(ValueError):
                    run_sweep._check_identity(object(), self._args(), self.root)


class FileLockTests(_Tmp):
    def test_second_holder_waits_for_release(self):
        path = self.root / "x.lock"
        order: list[str] = []
        held = threading.Event()

        def first():
            with file_lock(path):
                held.set()
                time.sleep(0.4)
                order.append("first-released")

        def second():
            held.wait(5)
            with file_lock(path):
                order.append("second-acquired")

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(order, ["first-released", "second-acquired"])


class BridgeTests(_Tmp):
    def test_settings_file_is_private_and_replaced(self):
        path = self.root / "codex" / "bridge.env"
        bridge._write_private(path, "A=1\n")
        bridge._write_private(path, "A=2\n")
        self.assertEqual(path.read_text(encoding="utf-8"), "A=2\n")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in path.parent.iterdir()], ["bridge.env"])

    def test_local_url(self):
        self.assertEqual(bridge._local_url("0.0.0.0", 9), "http://127.0.0.1:9/v1")
        self.assertEqual(bridge._local_url("127.0.0.1", 9), "http://127.0.0.1:9/v1")
        self.assertEqual(bridge._local_url("172.17.0.1", 9), "http://172.17.0.1:9/v1")
        self.assertEqual(bridge._local_url("fd00::1", 9), "http://[fd00::1]:9/v1")


class LabProbeTests(unittest.TestCase):
    def _adapter(self):
        adapter = lab.LabAdapter.__new__(lab.LabAdapter)
        adapter.skill_mode = "native"
        return adapter

    def _validate(self, **run):
        adapter = self._adapter()
        with (
            mock.patch.object(lab.HT, "write_tree", return_value=Path(".")),
            mock.patch.object(lab, "_lab_env", return_value={}),
            mock.patch.object(lab.subprocess, "run", **run),
        ):
            adapter._validate_oc({})

    def test_broken_environment_is_an_infrastructure_error(self):
        out = subprocess.CompletedProcess([], 0, stdout='{"infra": true, "error": "no module"}')
        with self.assertRaises(RuntimeError):
            self._validate(return_value=out)

    def test_probe_that_cannot_run_is_an_infrastructure_error(self):
        with self.assertRaises(RuntimeError):
            self._validate(side_effect=FileNotFoundError("python"))
        with self.assertRaises(RuntimeError):
            self._validate(return_value=subprocess.CompletedProcess([], 1, stdout="Traceback"))

    def test_harness_fault_is_still_feedback(self):
        out = subprocess.CompletedProcess([], 0, stdout='{"error": "bad template"}')
        with self.assertRaises(ValueError) as caught:
            self._validate(return_value=out)
        self.assertNotIsInstance(caught.exception, RuntimeError)


class AssetChecksumTests(_Tmp):
    def _root(self, digest: str):
        (self.root / "third_party").mkdir()
        (self.root / "third_party" / "a.txt").write_text("a", encoding="utf-8")
        (self.root / "dependencies").mkdir()
        (self.root / "dependencies" / "ASSETS.json").write_text(
            json.dumps({"third_party/a.txt": digest, "third_party/gone.txt": "0" * 64})
        )
        return mock.patch.object(config, "ROOT", self.root)

    def test_changed_and_missing_files_are_reported(self):
        with self._root("0" * 64):
            self.assertEqual(
                install.changed_assets(), ["third_party/a.txt", "third_party/gone.txt"]
            )

    def test_matching_files_pass_and_missing_manifest_is_unchecked(self):
        good = hashlib.sha256(b"a").hexdigest()
        with self._root(good):
            self.assertEqual(install.changed_assets(), ["third_party/gone.txt"])
        with mock.patch.object(config, "ROOT", self.root / "nowhere"):
            self.assertEqual(install.changed_assets(), [])

    def test_this_checkout_matches_its_manifest(self):
        self.assertEqual(install.changed_assets(), [])


class OptionalHookTests(unittest.TestCase):
    def test_declared_hooks_resolve_and_unknown_names_fail(self):
        class Adapter:
            def prompts_for(self, task_id):
                return task_id

            task_files = None

        adapter = Adapter()
        self.assertEqual(optional_hook(adapter, "prompts_for")("t"), "t")
        self.assertIsNone(optional_hook(adapter, "task_files"))
        self.assertIsNone(optional_hook(adapter, "execute_many"))
        with self.assertRaises(KeyError):
            optional_hook(adapter, "prompt_for")

    def test_core_probes_only_declared_hooks(self):
        core = Path(__file__).resolve().parents[1] / "tackle" / "core"

        used = set()
        for path in core.glob("*.py"):
            used |= set(re.findall(r'optional_hook\(\w+, "(\w+)"\)', path.read_text("utf-8")))
        self.assertTrue(used)
        self.assertLessEqual(used, OPTIONAL_HOOKS)


class SharedHelperTests(unittest.TestCase):
    def test_lookup_normalises_keys(self):
        table = {"Real Estate & Construction": "x"}
        self.assertEqual(_common.lookup(table, "real_estate_construction"), "x")
        self.assertEqual(_common.lookup(table, "unknown"), "")

    def test_json_or_none_rejects_non_objects(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.json"
            p.write_text("[1]", encoding="utf-8")
            self.assertIsNone(_common.json_or_none(p))
            p.write_text('{"a": 1}', encoding="utf-8")
            self.assertEqual(_common.json_or_none(p), {"a": 1})
            self.assertIsNone(_common.json_or_none(Path(td) / "missing.json"))

    def test_run_detached_kills_on_timeout_and_reports_failure(self):
        slow = [sys.executable, "-c", "import time; time.sleep(30)"]
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            _common.run_detached(slow, timeout=1)
        self.assertLess(time.monotonic() - started, 20)
        with self.assertRaises(RuntimeError):
            _common.run_detached([sys.executable, "-c", "raise SystemExit(3)"], timeout=30)


if __name__ == "__main__":
    unittest.main()

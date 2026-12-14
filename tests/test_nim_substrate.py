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

"""NIMSubstrate backoff/fallback, PII pre-flight scrubbing, telemetry and key hygiene.

No network: the OpenAI client is a fake whose `create` replays scripted responses/errors.
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import openai

from tackle import config
from tackle.core import context, pii
from tackle.core.ledger import Telemetry
from tackle.substrate import BaseSubstrate, Install, NIMError, NIMSubstrate

SECRET = "nvapi-TEST-SECRET-0123456789"
EXEC = "nvidia/nemotron-3.5-lightning-30b-a3b"
PROP = "nvidia/nemotron-3-ultra-550b-a55b"
URL = "https://integrate.api.nvidia.com/v1/chat/completions"


def _status_error(status: int, headers: dict | None = None) -> openai.APIStatusError:
    response = httpx.Response(status, headers=headers or {}, request=httpx.Request("POST", URL))
    cls = {429: openai.RateLimitError, 400: openai.BadRequestError}.get(
        status, openai.InternalServerError
    )
    return cls(f"HTTP {status}", response=response, body=None)


def _timeout() -> openai.APITimeoutError:
    return openai.APITimeoutError(request=httpx.Request("POST", URL))


def _ok(text: str = "done", pt: int = 11, ct: int = 7):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=pt, completion_tokens=ct, total_tokens=pt + ct),
    )


class FakeClient:
    """Scripted chat.completions.create: per-model queues of responses or exceptions."""

    def __init__(self, script: dict[str, list], *, is_async: bool = False):
        self.script = {m: list(v) for m, v in script.items()}
        self.calls: list[dict] = []
        create = self._acreate if is_async else self._create
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

    def _next(self, model: str, messages: list[dict], **params):
        self.calls.append({"model": model, "messages": messages, **params})
        item = self.script[model].pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def _create(self, *, model, messages, **params):
        return self._next(model, messages, **params)

    async def _acreate(self, *, model, messages, **params):
        return self._next(model, messages, **params)


def _substrate(client=None, **kw) -> tuple[NIMSubstrate, list[float]]:
    sleeps: list[float] = []
    sub = NIMSubstrate(
        api_key=SECRET,
        executor_model=EXEC,
        proposer_model=PROP,
        client=client,
        sleep=sleeps.append,
        backoff_base=0.5,
        backoff_max=4.0,
        **kw,
    )
    return sub, sleeps


class FallbackTests(unittest.TestCase):
    def test_proposer_429_falls_back_to_executor(self):
        client = FakeClient({PROP: [_status_error(429)] * 3, EXEC: [_ok("rules")]})
        sub, sleeps = _substrate(client, max_retries=2)
        res = sub.chat("critique this trajectory", role="proposer")

        self.assertTrue(res.fallback_triggered)
        self.assertTrue(res.metadata()["fallback_triggered"])
        self.assertEqual((res.requested_model, res.model, res.text), (PROP, EXEC, "rules"))
        self.assertEqual([c["model"] for c in client.calls], [PROP, PROP, PROP, EXEC])
        self.assertEqual(len(sleeps), 2)
        self.assertLessEqual(sleeps[0], sleeps[1] + 0.5)  # exponential, jitter <= base
        self.assertTrue(all(0 < s <= 4.0 for s in sleeps))
        self.assertEqual(res.attempts, 4)
        t = sub.telemetry.to_dict()
        self.assertEqual((t["api_calls"], t["failed_calls"], t["fallbacks"]), (4, 3, 1))
        self.assertEqual(t["models_used"], [EXEC])

    def test_503_retries_same_model_without_fallback(self):
        client = FakeClient({EXEC: [_status_error(503), _ok()]})
        sub, sleeps = _substrate(client)
        res = sub.chat("probe")
        self.assertFalse(res.fallback_triggered)
        self.assertEqual((res.model, res.attempts, len(sleeps)), (EXEC, 2, 1))

    def test_retry_after_header_is_honoured(self):
        client = FakeClient({EXEC: [_status_error(429, {"retry-after": "3"}), _ok()]})
        sub, sleeps = _substrate(client)
        sub.chat("probe")
        self.assertEqual(sleeps, [3.0])

    def test_proposer_timeout_falls_back_immediately(self):
        client = FakeClient({PROP: [_timeout()], EXEC: [_ok()]})
        sub, sleeps = _substrate(client)
        res = sub.chat("critique", role="proposer")
        self.assertTrue(res.fallback_triggered)
        self.assertEqual(sleeps, [])

    def test_non_retryable_error_propagates(self):
        client = FakeClient({PROP: [_status_error(400)], EXEC: [_ok()]})
        sub, _ = _substrate(client)
        with self.assertRaises(openai.BadRequestError):
            sub.chat("x", role="proposer")
        self.assertEqual(len(client.calls), 1)

    def test_exhausted_raises_without_leaking_key(self):
        client = FakeClient({PROP: [_status_error(429)] * 2, EXEC: [_status_error(429)] * 2})
        sub, _ = _substrate(client, max_retries=1)
        with self.assertRaises(NIMError) as cm:
            sub.chat("x", role="proposer")
        self.assertNotIn(SECRET, str(cm.exception))
        self.assertIn("HTTP 429", str(cm.exception))

    def test_async_proposer_429_falls_back(self):
        client = FakeClient({PROP: [_status_error(429)] * 2, EXEC: [_ok()]}, is_async=True)
        slept: list[float] = []

        async def fake_sleep(d: float) -> None:
            slept.append(d)

        sub = NIMSubstrate(
            api_key=SECRET,
            executor_model=EXEC,
            proposer_model=PROP,
            async_client=client,
            async_sleep=fake_sleep,
            max_retries=1,
            backoff_base=0.1,
        )
        res = asyncio.run(sub.achat("critique", role="proposer"))
        self.assertTrue(res.fallback_triggered)
        self.assertEqual(len(slept), 1)


class PIITests(unittest.TestCase):
    def test_csv_name_columns_emails_and_phones(self):
        csv_in = (
            "id,customer_name,Full Name,contact,email,phone,revenue,date\n"
            "1,Ana Silva,Ana M. Silva,Ana,ana@example.com,+351 912 345 678,1.234.567,2024-01-15\n"
            '2,"Doe, John",John Doe,J,john.doe@corp.co.uk,(415) 555-2671,12.50,2024-02-01\n'
        )
        res = pii.scrub_text(csv_in, kind="csv")
        self.assertEqual(res.counts, {"email": 2, "phone": 2, "name": 6})
        self.assertEqual(res.pii_redaction_count, 10)
        for leaked in ("Ana", "Doe", "ana@example.com", "555-2671", "912 345"):
            self.assertNotIn(leaked, res.text)
        for kept in ("1.234.567", "12.50", "2024-01-15", "revenue"):
            self.assertIn(kept, res.text)
        self.assertEqual(res.text.splitlines()[0], csv_in.splitlines()[0])

    def test_markdown_table_and_prose(self):
        md = (
            "Call 020 7946 0958 or mail ops@acme.io.\n\n"
            "| customer_name | region | sales |\n"
            "|---|---|---:|\n"
            "| Maria Rossi | EU | 1 200 |\n"
            "| Li Wei | APAC | 980 |\n\n"
            "Totals for 2024-03-31: 2180\n"
        )
        res = pii.scrub_text(md, kind="markdown")
        self.assertEqual(res.counts, {"email": 1, "phone": 1, "name": 2})
        self.assertNotIn("Maria", res.text)
        self.assertIn("| EU |", res.text)
        self.assertIn("2024-03-31", res.text)
        self.assertIn("1 200", res.text)

    def test_scrub_is_deterministic(self):
        text = "a@b.de +49 30 1234567 x"
        self.assertEqual(pii.scrub_text(text).text, pii.scrub_text(text).text)

    def test_outbound_prompt_is_scrubbed(self):
        client = FakeClient({EXEC: [_ok()]})
        sub, _ = _substrate(client)
        res = sub.chat("Email bob@example.com, phone +1 415 555 2671", system="admin@x.org")
        sent = client.calls[0]["messages"]
        self.assertEqual(sent[0], {"role": "system", "content": "admin@x.org"})
        self.assertNotIn("bob@example.com", sent[1]["content"])
        self.assertIn(pii.REDACTED_PHONE, sent[1]["content"])
        self.assertEqual(res.pii_redaction_count, 2)
        self.assertEqual(sub.telemetry.pii_redacted_count, 2)

    def test_context_build_scrubs_task_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            (src / "orders.csv").write_text("full_name,email\nAna Silva,ana@x.com\n")
            adapter = SimpleNamespace(
                spec=SimpleNamespace(
                    obs_trunc=1000, proposer_deliverables="contents", leak_globs=()
                ),
                task_prompt=lambda _tid: "Summarise orders; questions to ops@acme.io",
                task_files=lambda _tid: src,
            )
            tree = context.build(Path(tmp) / "ctx", adapter, "t1", scrub_pii=True)
            self.assertEqual(tree.pii_redaction_count, 3)
            body = (Path(tmp) / "ctx" / "source" / "orders.csv").read_text()
            self.assertNotIn("ana@x.com", body)
            self.assertNotIn("ops@acme.io", (Path(tmp) / "ctx" / "task.md").read_text())
            # Default (TACKLE_PII_SCRUB unset) leaves inputs untouched.
            with patch.object(config, "PII_SCRUB", False):
                tree = context.build(Path(tmp) / "ctx2", adapter, "t1")
            self.assertEqual(tree.pii_redaction_count, 0)


class KeyHygieneAndTelemetryTests(unittest.TestCase):
    def test_key_is_scrubbed_from_child_env(self):
        self.assertIn("NVIDIA_API_KEY", config.SCRUB_ENV)
        with patch.dict("os.environ", {"NVIDIA_API_KEY": SECRET}):
            self.assertNotIn("NVIDIA_API_KEY", config.scrub_env())
            # Only an OpenCode solver on NVIDIA's own provider keeps it.
            self.assertEqual(config.provider_keys("nvidia/x"), ("NVIDIA_API_KEY",))
            self.assertEqual(config.provider_keys("google-vertex/x"), ())

    def test_key_from_env_and_placeholder_rejected(self):
        with patch.dict("os.environ", {"NVIDIA_API_KEY": SECRET}):
            self.assertEqual(NIMSubstrate()._api_key(), SECRET)
        with patch.dict("os.environ", {"NVIDIA_API_KEY": config.NIM_API_KEY_PLACEHOLDER}):
            with self.assertRaises(config.ConfigError):
                NIMSubstrate()._api_key()
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(RuntimeError):
                NIMSubstrate().preflight()

    def test_run_artifacts_and_repr_never_carry_key(self):
        client = FakeClient({EXEC: [_ok("report text", pt=100, ct=40)]})
        sub, _ = _substrate(client)
        self.assertIsInstance(sub, BaseSubstrate)
        self.assertNotIn(SECRET, repr(sub))
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp) / "stage" / "_composed"
            staging.mkdir(parents=True)
            (staging / "system.md").write_text("You write reports.\n")
            run_dir = sub.run_once(
                "Report on jane@x.com",
                Install(staging_dir=staging.parent, fingerprint="fp"),
                Path(tmp) / "run1",
            )
            for f in run_dir.iterdir():
                self.assertNotIn(SECRET, f.read_text(), f.name)
                self.assertNotIn("jane@x.com", f.read_text(), f.name)
            meta = json.loads((run_dir / "metadata.json").read_text())
            self.assertFalse(meta["fallback_triggered"])
            tel = json.loads((run_dir / "telemetry.json").read_text())
            self.assertEqual(
                {
                    k: tel[k]
                    for k in (
                        "models_used",
                        "api_calls",
                        "prompt_tokens",
                        "completion_tokens",
                        "total_tokens",
                        "estimated_cost_eur",
                        "pii_redacted_count",
                    )
                },
                {
                    "models_used": [EXEC],
                    "api_calls": 1,
                    "prompt_tokens": 100,
                    "completion_tokens": 40,
                    "total_tokens": 140,
                    "estimated_cost_eur": 0.0,
                    "pii_redacted_count": 1,
                },
            )
            self.assertIsInstance(tel["elapsed_seconds"], float)
            traj = sub.read_trajectory(run_dir / "events.jsonl", obs_trunc=500, max_chars=5000)
            self.assertIn("[ASSISTANT] report text", traj)
        self.assertEqual(client.calls[0]["messages"][0]["content"], "You write reports.\n")

    def test_telemetry_write_is_complete(self):
        t = Telemetry()
        t.record_call("m", 3, 2)
        t.record_pii(4)
        with tempfile.TemporaryDirectory() as tmp:
            data = json.loads(t.write(tmp).read_text())
        self.assertTrue(
            {
                "models_used",
                "api_calls",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "estimated_cost_eur",
                "pii_redacted_count",
                "elapsed_seconds",
            }
            <= set(data)
        )
        self.assertEqual((data["total_tokens"], data["estimated_cost_eur"]), (5, 0.0))


if __name__ == "__main__":
    unittest.main()

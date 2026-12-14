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

"""NIMSubstrate: NVIDIA NIM's hosted OpenAI-compatible endpoints as a solver substrate.

No Docker, no GCP, no local agent framework: the c1..c8 tree's always-on text is composed
into a system prompt and sent through the official `openai` client to
https://integrate.api.nvidia.com/v1. Two roles route to two free open-weight models:

    executor   NIM_EXECUTOR_MODEL   fast probes and task execution
    proposer   NIM_PROPOSER_MODEL   trajectory critique and rule synthesis

HTTP 429/503 are retried with exponential backoff (honouring Retry-After). If the proposer
model still rate-limits, or times out, the call falls back to the executor model and the
result's metadata records `fallback_triggered: True`.

NVIDIA_API_KEY is read at call time (or passed as `api_key=`), held only in a private
attribute, never included in repr, logs, metadata or run artifacts, and is in
`config.SCRUB_ENV`, so no child process inherits it.
"""

from __future__ import annotations

import json
import logging
import os
import random
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Sequence

from .. import config
from ..core import pii
from ..core import runmark as RM
from ..core import tree as HT
from ..core.ledger import Telemetry
from ..core.tree import SurfaceSpec
from .base import BaseSubstrate, Install, Launcher, RunRequest
from .opencode import _JINJA_PLACEHOLDER, OPENCODE_SURFACE, compose_prompt, render_events

log = logging.getLogger(__name__)

API_KEY_ENV = "NVIDIA_API_KEY"
RETRY_STATUSES = frozenset({429, 503})
ROLES = ("executor", "proposer")
SYSTEM_PROMPT_REL = "_composed/system.md"


class NIMError(RuntimeError):
    """A NIM call could not be completed; the message never carries the API key."""


@dataclass(frozen=True)
class NIMResult:
    """One completed chat call. `metadata()` is safe to persist."""

    text: str
    role: str
    requested_model: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    attempts: int
    fallback_triggered: bool
    pii_redaction_count: int
    elapsed_seconds: float

    def metadata(self) -> dict:
        meta = asdict(self)
        meta.pop("text")
        return meta


def _status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def _is_timeout(exc: BaseException) -> bool:
    try:
        import openai

        if isinstance(exc, openai.APITimeoutError):
            return True
    except ImportError:
        pass
    return isinstance(exc, TimeoutError) or _status(exc) in (408, 504)


def _retry_after(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    raw = headers.get("retry-after") if headers is not None else None
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


class NIMSubstrate(BaseSubstrate):
    """NVIDIA NIM behind the one Substrate interface, plus direct dual-role chat calls."""

    name = "nim"

    def __init__(
        self,
        launcher: Launcher | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        executor_model: str | None = None,
        proposer_model: str | None = None,
        telemetry: Telemetry | None = None,
        max_retries: int = 4,
        backoff_base: float = 1.0,
        backoff_max: float = 30.0,
        timeout: float = 120.0,
        scrub_pii: bool = True,
        client: Any = None,
        async_client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        async_sleep: Callable[[float], Awaitable[None]] | None = None,
    ):
        self._launcher = launcher
        self.__api_key = api_key
        self.base_url: str = str(base_url or config.NIM_BASE_URL)
        self.executor_model: str = str(executor_model or config.NIM_EXECUTOR_MODEL)
        self.proposer_model: str = str(proposer_model or config.NIM_PROPOSER_MODEL)
        self.telemetry = telemetry if telemetry is not None else Telemetry()
        self.max_retries = max(0, int(max_retries))
        self.backoff_base = float(backoff_base)
        self.backoff_max = float(backoff_max)
        self.timeout = float(timeout)
        self.scrub_pii = scrub_pii
        self._client = client
        self._async_client = async_client
        self._sleep = sleep
        self._async_sleep = async_sleep

    def __repr__(self) -> str:
        return (
            f"NIMSubstrate(base_url={self.base_url!r}, executor_model={self.executor_model!r}, "
            f"proposer_model={self.proposer_model!r})"
        )

    # -- credentials and clients -------------------------------------------------------------

    def _api_key(self) -> str:
        key = self.__api_key or os.environ.get(API_KEY_ENV, "")
        if not key or key == config.NIM_API_KEY_PLACEHOLDER:
            raise config.ConfigError(
                f"{API_KEY_ENV} is required for the NIM substrate; set it in .env or the shell "
                f"(free key: https://build.nvidia.com, see .env.example)"
            )
        return key

    def _openai(self):
        try:
            import openai
        except ImportError as e:
            raise NIMError(
                "the NIM substrate needs the `openai` package: pip install 'tackle[nim]'"
            ) from e
        return openai

    def client(self) -> Any:
        if self._client is None:
            self._client = self._openai().OpenAI(
                api_key=self._api_key(),
                base_url=self.base_url,
                max_retries=0,
                timeout=self.timeout,
            )
        return self._client

    def async_client(self) -> Any:
        if self._async_client is None:
            self._async_client = self._openai().AsyncOpenAI(
                api_key=self._api_key(),
                base_url=self.base_url,
                max_retries=0,
                timeout=self.timeout,
            )
        return self._async_client

    def _async_sleeper(self) -> Callable[[float], Awaitable[None]]:
        # asyncio is imported lazily: importing it at module load breaks children that run
        # with a scrubbed environment on Windows (its socket layer needs SystemRoot).
        if self._async_sleep is None:
            import asyncio

            self._async_sleep = asyncio.sleep
        return self._async_sleep

    # -- routing, scrubbing, backoff ---------------------------------------------------------

    def model_for(self, role: str) -> str:
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}, got {role!r}")
        return self.proposer_model if role == "proposer" else self.executor_model

    def _route(self, role: str) -> list[str]:
        """Models to try, in order: the proposer falls back to the executor."""
        first = self.model_for(role)
        if role == "proposer" and self.executor_model != first:
            return [first, self.executor_model]
        return [first]

    def _prepare(
        self, prompt: str | None, messages: Sequence[Mapping[str, Any]] | None, system: str | None
    ) -> tuple[list[dict], int]:
        msgs = [dict(m) for m in messages] if messages else []
        if system:
            msgs.insert(0, {"role": "system", "content": system})
        if prompt is not None:
            msgs.append({"role": "user", "content": prompt})
        if not msgs:
            raise ValueError("chat() needs a prompt or messages")
        redacted = 0
        if self.scrub_pii:
            for m in msgs:
                if m.get("role") == "user" and isinstance(m.get("content"), str):
                    res = pii.scrub_text(m["content"], kind="markdown")
                    m["content"] = res.text
                    redacted += res.pii_redaction_count
            self.telemetry.record_pii(redacted)
        return msgs, redacted

    def _delay(self, attempt: int, exc: BaseException) -> float:
        hinted = _retry_after(exc)
        if hinted is not None:
            return min(self.backoff_max, max(0.0, hinted))
        expo = self.backoff_base * (2**attempt)
        return min(self.backoff_max, expo + random.uniform(0, self.backoff_base))

    def _on_error(self, exc: Exception, model: str, attempt: int, has_fallback: bool):
        """None: move to the next model (or give up); float: sleep, then retry this model.
        Any error that is neither 429/503 nor a timeout is re-raised unchanged."""
        timed_out = _is_timeout(exc)
        if not timed_out and _status(exc) not in RETRY_STATUSES:
            raise exc
        self.telemetry.record_call(model, failed=True)
        log.warning(
            "NIM %s on %s (attempt %d/%d)",
            "timeout" if timed_out else f"HTTP {_status(exc)}",
            model,
            attempt + 1,
            self.max_retries + 1,
        )
        if attempt >= self.max_retries or (timed_out and has_fallback):
            return None
        return self._delay(attempt, exc)

    def _finish(
        self, resp, *, role: str, model: str, idx: int, attempts: int, redacted: int, t0: float
    ) -> NIMResult:
        usage = getattr(resp, "usage", None)
        pt = int(getattr(usage, "prompt_tokens", 0) or 0)
        ct = int(getattr(usage, "completion_tokens", 0) or 0)
        tt = int(getattr(usage, "total_tokens", 0) or 0) or pt + ct
        choices = getattr(resp, "choices", None) or []
        text = (getattr(choices[0].message, "content", None) or "") if choices else ""
        fallback = idx > 0
        self.telemetry.record_call(model, pt, ct, fallback_triggered=fallback)
        return NIMResult(
            text=text,
            role=role,
            requested_model=self.model_for(role),
            model=model,
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=tt,
            attempts=attempts,
            fallback_triggered=fallback,
            pii_redaction_count=redacted,
            elapsed_seconds=round(time.monotonic() - t0, 3),
        )

    def _exhausted(self, role: str, models: list[str], last: Exception | None) -> NIMError:
        status = _status(last) if last is not None else None
        why = "timeout" if last is not None and _is_timeout(last) else f"HTTP {status}"
        return NIMError(f"NIM {role} call failed on {models} after retries ({why})")

    # -- chat --------------------------------------------------------------------------------

    def chat(
        self,
        prompt: str | None = None,
        *,
        role: str = "executor",
        messages: Sequence[Mapping[str, Any]] | None = None,
        system: str | None = None,
        **params: Any,
    ) -> NIMResult:
        """One chat completion, routed by `role`, with backoff and proposer fallback."""
        msgs, redacted = self._prepare(prompt, messages, system)
        models, t0, attempts = self._route(role), time.monotonic(), 0
        last: Exception | None = None
        for idx, model in enumerate(models):
            for attempt in range(self.max_retries + 1):
                attempts += 1
                try:
                    resp = self.client().chat.completions.create(
                        model=model, messages=msgs, **params
                    )
                except Exception as exc:
                    last = exc
                    delay = self._on_error(exc, model, attempt, idx + 1 < len(models))
                    if delay is None:
                        break
                    self._sleep(delay)
                    continue
                return self._finish(
                    resp,
                    role=role,
                    model=model,
                    idx=idx,
                    attempts=attempts,
                    redacted=redacted,
                    t0=t0,
                )
        raise self._exhausted(role, models, last) from last

    async def achat(
        self,
        prompt: str | None = None,
        *,
        role: str = "executor",
        messages: Sequence[Mapping[str, Any]] | None = None,
        system: str | None = None,
        **params: Any,
    ) -> NIMResult:
        """Async twin of `chat()` on `openai.AsyncOpenAI`."""
        msgs, redacted = self._prepare(prompt, messages, system)
        models, t0, attempts = self._route(role), time.monotonic(), 0
        last: Exception | None = None
        for idx, model in enumerate(models):
            for attempt in range(self.max_retries + 1):
                attempts += 1
                try:
                    resp = await self.async_client().chat.completions.create(
                        model=model, messages=msgs, **params
                    )
                except Exception as exc:
                    last = exc
                    delay = self._on_error(exc, model, attempt, idx + 1 < len(models))
                    if delay is None:
                        break
                    await self._async_sleeper()(delay)
                    continue
                return self._finish(
                    resp,
                    role=role,
                    model=model,
                    idx=idx,
                    attempts=attempts,
                    redacted=redacted,
                    t0=t0,
                )
        raise self._exhausted(role, models, last) from last

    # -- Substrate interface -----------------------------------------------------------------

    def surface(self) -> SurfaceSpec:
        """The shared c1..c8 tree schema; its always-on text becomes the system prompt."""
        return OPENCODE_SURFACE

    def materialise(self, tree_dir: Path, spec, ctx: Mapping[str, str]) -> Install:
        tree_dir = Path(tree_dir)
        if not HT.is_tree(OPENCODE_SURFACE, tree_dir):
            raise ValueError(f"{tree_dir} is not a harness tree (no always-on file present)")
        staged = Path(tempfile.mkdtemp(prefix="adapt-nim-"))
        try:
            shutil.copytree(tree_dir, staged, dirs_exist_ok=True)
            for key, body in ctx.items():
                if key.startswith("file:"):
                    p = staged / HT.normalize_rel(key[len("file:") :])
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(body, encoding="utf-8")
            composed = compose_prompt(staged).removesuffix(_JINJA_PLACEHOLDER).rstrip()
            composed = composed.removesuffix("---").rstrip()
            out = staged / SYSTEM_PROMPT_REL
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(composed + "\n", encoding="utf-8")
        except BaseException:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        return Install(
            staging_dir=staged,
            fingerprint=RM.fingerprint(tree_dir),
            extras={"install_mode": "nim_system_prompt", "executor_model": self.executor_model},
        )

    def run_once(
        self, task_prompt: str, install: Install, run_dir: Path, *, role: str = "executor"
    ) -> Path:
        """Reference launcher step: one completion for one run_id, written under `run_dir`.

        Writes events.jsonl (read by `read_trajectory`), output.md, metadata.json and
        telemetry.json. None of them carries the API key or the unscrubbed prompt.
        """
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        sys_path = Path(install.staging_dir) / SYSTEM_PROMPT_REL
        system = sys_path.read_text(encoding="utf-8") if sys_path.is_file() else None
        events = run_dir / "events.jsonl"
        try:
            res = self.chat(task_prompt, role=role, system=system)
        except Exception as exc:
            events.write_text(
                json.dumps({"error": {"message": f"{type(exc).__name__}: {exc}"}}) + "\n",
                encoding="utf-8",
            )
            (run_dir / "metadata.json").write_text(
                json.dumps({"role": role, "error": type(exc).__name__}, indent=2) + "\n",
                encoding="utf-8",
            )
            self.telemetry.write(run_dir)
            raise
        events.write_text(json.dumps({"type": "text", "text": res.text}) + "\n", encoding="utf-8")
        (run_dir / "output.md").write_text(res.text, encoding="utf-8")
        (run_dir / "metadata.json").write_text(
            json.dumps(res.metadata(), indent=2) + "\n", encoding="utf-8"
        )
        self.telemetry.write(run_dir)
        return run_dir

    def execute(
        self, task_ref: str, install: Install, run_ids: list[str], timeout: int
    ) -> list[Path]:
        if self._launcher is None:
            raise RuntimeError(
                "NIMSubstrate was constructed without a launcher body; the benchmark adapter "
                "must supply one (it owns the task prompt and run_dir locations) and may call "
                "NIMSubstrate.run_once for each run_id"
            )
        return self._launcher(
            RunRequest(task_ref=task_ref, run_ids=tuple(run_ids), timeout=int(timeout)), install
        )

    def read_trajectory(
        self, stream_path: Path, *, obs_trunc: int, max_chars: int, args_trunc: int = 400
    ) -> str:
        return render_events(
            Path(stream_path), obs_trunc=obs_trunc, max_chars=max_chars, args_trunc=args_trunc
        )

    def preflight(self) -> None:
        """Checks the `openai` package and NVIDIA_API_KEY; makes no network call."""
        self._openai()
        try:
            self._api_key()
        except config.ConfigError as e:
            raise RuntimeError(str(e)) from None


__all__ = ["NIMSubstrate", "NIMResult", "NIMError", "API_KEY_ENV", "RETRY_STATUSES"]

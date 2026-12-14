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

"""run_single_call.py: a frozen, founder-approved harness answering in ONE NVIDIA NIM call.

Copied verbatim into every exported_harness/ bundle; standard library only (plus the bundled
pii.py). Per input:

    1. system prompt = systemprompt.md + guardrails.md + LongTermMEMORY.md (this folder)
    2. user prompt   = the task text plus every input file, PII-scrubbed
    3. exactly one POST to {NIM_BASE_URL}/chat/completions -- no retries, no tools
    4. the answer is written to <out>/<output-name>
    5. scripts/check.py <out> <task-dir> runs locally when present; exit 1 if a check fails

    NVIDIA_API_KEY=nvapi-... python run_single_call.py --task TASK.md data.csv --out out/

NVIDIA_API_KEY is read from the environment only, sent only in the Authorization header,
and never printed or written to disk. The check subprocess runs without it.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ALWAYS_ON = ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md")
DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"


def system_prompt(root: Path | None = None) -> str:
    root = root or HERE
    parts = [
        (root / f).read_text(encoding="utf-8").strip() for f in ALWAYS_ON if (root / f).is_file()
    ]
    return "\n\n---\n\n".join(p for p in parts if p)


def user_prompt(task: Path, inputs: list[Path], *, scrub: bool = True) -> tuple[str, int]:
    blocks = [task.read_text(encoding="utf-8")]
    for p in inputs:
        blocks.append(f"\n\n## Input file: {p.name}\n\n{p.read_text(encoding='utf-8')}")
    text, redacted = "".join(blocks), 0
    if scrub:
        sys.path.insert(0, str(HERE))
        try:
            import pii  # type: ignore[import-not-found]  # bundled tackle/core/pii.py

            res = pii.scrub_text(text, kind="markdown")
            text, redacted = res.text, res.pii_redaction_count
        finally:
            sys.path.pop(0)
    return text, redacted


def call_nim(system: str, user: str, *, model: str, base_url: str, timeout: float) -> dict:
    """Exactly one chat completion. Raises RuntimeError (never echoing the key) on failure."""
    key = os.environ.get("NVIDIA_API_KEY", "")
    if not key or key == "nvapi-your-key-here":
        raise RuntimeError("set NVIDIA_API_KEY (free key: https://build.nvidia.com)")
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
        }
    ).encode()
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"NIM returned HTTP {exc.code}; nothing was retried") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"NIM unreachable: {exc.reason}") from None


def run_checks(out: Path, task_dir: Path, root: Path | None = None) -> dict | None:
    root = root or HERE
    check = root / "scripts" / "check.py"
    if not check.is_file():
        return None
    env = {k: v for k, v in os.environ.items() if k != "NVIDIA_API_KEY"}
    r = subprocess.run(
        [sys.executable, str(check), str(out), str(task_dir)],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    last = next((ln for ln in reversed(r.stdout.splitlines()) if ln.strip()), "")
    try:
        parsed = json.loads(last)
    except ValueError:
        parsed = None
    return {"returncode": r.returncode, "result": parsed, "stderr": r.stderr[-2000:]}


def checks_passed(report: dict | None) -> bool:
    if report is None:
        return True
    res = report.get("result")
    if report["returncode"] != 0 or res is None:
        return False
    if isinstance(res, dict) and "passed" in res:
        return res.get("passed") == res.get("total")
    crit = res.get("criteria", res) if isinstance(res, dict) else res
    return isinstance(crit, list) and all(bool(c.get("pass")) for c in crit)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Answer one task in a single NIM call.")
    p.add_argument("--task", type=Path, required=True, help="the task instructions (text file)")
    p.add_argument("inputs", nargs="*", type=Path, help="input files sent with the task")
    p.add_argument("--out", type=Path, required=True, help="output directory")
    p.add_argument("--output-name", default="output.md", help="answer file name in --out")
    p.add_argument("--model", default=os.environ.get("NIM_EXECUTOR_MODEL", DEFAULT_MODEL))
    p.add_argument("--base-url", default=os.environ.get("NIM_BASE_URL", DEFAULT_BASE_URL))
    p.add_argument("--timeout", type=float, default=180.0)
    p.add_argument("--no-scrub", action="store_true", help="send inputs without PII masking")
    args = p.parse_args(argv)

    user, redacted = user_prompt(args.task, args.inputs, scrub=not args.no_scrub)
    try:
        resp = call_nim(
            system_prompt(), user, model=args.model, base_url=args.base_url, timeout=args.timeout
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    answer = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / args.output_name).write_text(answer, encoding="utf-8")
    report = run_checks(args.out, args.task.parent)
    usage = resp.get("usage") or {}
    summary = {
        "api_calls": 1,
        "model": resp.get("model", args.model),
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
        "pii_redacted_count": redacted,
        "checks": report,
        "checks_passed": checks_passed(report),
    }
    (args.out / "run_summary.json").write_text(json.dumps(summary, indent=2) + "\n", "utf-8")
    print(json.dumps({k: summary[k] for k in ("api_calls", "model", "checks_passed")}))
    return 0 if summary["checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

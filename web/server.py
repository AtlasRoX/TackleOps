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

"""TackleOps workbench: task studio, human governance gate, 1-call production export.

    uvicorn web.server:app --port 8000

Replay mode makes zero API calls (demo_replays/). Live mode uses NIMSubstrate with the
server's NVIDIA_API_KEY or a browser-supplied key in the `X-NIM-API-Key` header. A
browser key is used for that request only: it is never logged, stored or returned.
Runs live under <TACKLE_RUNS_DIR>/web/<run_id>/.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tackle import config  # noqa: E402
from tackle.cli import export as EXPORT  # noqa: E402
from tackle.core import governance as GOV  # noqa: E402
from tackle.core import pii  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
TASKS = config.AGENT_DIR / "tasks"
REPLAYS = ROOT / "demo_replays"
WEB_RUNS = config.RUNS / "web"
GRADERS = {"check.py", "rubric.md", "TASK.md"}
ALWAYS_ON = ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md")
RUN_ID = re.compile(r"^[a-z0-9-]{6,64}$")
REPLAY_FOR = {
    "reports/01-sales-summary": "sales_summary_run",
    "reports/03-competitor-pricing": "competitor_pricing_run",
}
# Assumed founder effort to do each pack by hand; shown in the UI as an assumption.
MANUAL_MINUTES = {
    "reports/01-sales-summary": 45,
    "reports/02-expense-memo": 40,
    "reports/03-competitor-pricing": 120,
    "custom": 60,
}

app = FastAPI(title="TackleOps", docs_url="/api/docs", redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# -- helpers ---------------------------------------------------------------------------------


def _task_dir(task_id: str) -> Path:
    d = (TASKS / task_id).resolve()
    if not str(d).startswith(str(TASKS.resolve())) or not (d / "TASK.md").is_file():
        raise HTTPException(404, f"unknown task {task_id!r}")
    return d


def _run_dir(run_id: str) -> Path:
    if not RUN_ID.match(run_id):
        raise HTTPException(400, "bad run id")
    d = WEB_RUNS / run_id
    if not d.is_dir():
        raise HTTPException(404, f"unknown run {run_id!r}")
    return d


def _meta(run_dir: Path) -> dict:
    return json.loads((run_dir / "run.json").read_text(encoding="utf-8"))


def _save_meta(run_dir: Path, meta: dict) -> None:
    (run_dir / "run.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


def _output_name(task_text: str) -> str:
    m = re.search(r"`([\w.-]+\.md)`", task_text)
    return m.group(1) if m else "report.md"


def _inputs(task_dir: Path) -> dict[str, str]:
    return {
        p.name: p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(task_dir.iterdir())
        if p.is_file() and p.name not in GRADERS and "__pycache__" not in p.parts
    }


def _pii_preview(files: dict[str, str]) -> dict:
    out, total = [], 0
    for name, body in files.items():
        res = pii.scrub_text(body, kind=pii.kind_for(name))
        total += res.pii_redaction_count
        out.append(
            {
                "file": name,
                "pii_redaction_count": res.pii_redaction_count,
                "by_kind": res.counts,
                "masked_preview": res.text.splitlines()[:8],
            }
        )
    return {"pii_redaction_count": total, "files": out}


def _checks(task_dir: Path, output_name: str, body: str) -> dict:
    """The task's own check.py on `body`, run locally; unavailable for rubric-only tasks."""
    if not (task_dir / "check.py").is_file():
        return {"available": False, "n_passed": None, "n_criteria": None, "criteria": []}
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / output_name).write_text(body, encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(task_dir / "check.py"), tmp, str(task_dir)],
            capture_output=True,
            text=True,
            env=config.scrub_env(),
            timeout=120,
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


def _system(tree: dict[str, str]) -> str:
    parts = [tree.get(f, "").strip() for f in ALWAYS_ON]
    return "\n\n---\n\n".join(p for p in parts if p)


def _user_prompt(task_dir: Path) -> str:
    task = (task_dir / "TASK.md").read_text(encoding="utf-8")
    return task + "".join(f"\n\n## {n}\n\n{b}" for n, b in _inputs(task_dir).items())


def _nim(key: str | None):
    from tackle.substrate import NIMSubstrate

    nim = NIMSubstrate(api_key=key or None)
    try:
        nim.preflight()
    except RuntimeError as exc:
        raise HTTPException(
            401, "Live mode needs an NVIDIA NIM key: add one with 'NIM API Key (BYOK)'."
        ) from exc
    return nim


def _nim_error(exc: Exception) -> HTTPException:
    return HTTPException(502, f"NVIDIA NIM call failed: {type(exc).__name__}: {str(exc)[:200]}")


def _view(run_dir: Path) -> dict:
    """Everything the UI needs about a run; never includes a key."""
    meta = _meta(run_dir)
    record = GOV.load_checkpoint(run_dir / GOV.CHECKPOINT_FILE)
    preview = json.loads((run_dir / "input_preview.json").read_text(encoding="utf-8"))
    out = {
        "run_id": run_dir.name,
        **meta,
        "input_preview": preview,
        "checkpoint": record,
    }
    audit = run_dir / GOV.AUDIT_FILE
    if audit.is_file():
        out["audit"] = json.loads(audit.read_text(encoding="utf-8"))
    prod = run_dir / "production.json"
    if prod.is_file():
        out["production"] = json.loads(prod.read_text(encoding="utf-8"))
    return out


# -- models ----------------------------------------------------------------------------------


class PreviewIn(BaseModel):
    text: str = Field(max_length=2_000_000)
    filename: str = "data.csv"


class CalibrateIn(BaseModel):
    task_id: str | None = None
    replay: bool = True
    custom_csv: str | None = Field(default=None, max_length=2_000_000)
    custom_filename: str = "data.csv"
    custom_task: str | None = Field(default=None, max_length=20_000)


class ResolveIn(BaseModel):
    run_id: str
    decisions: dict[str, Any]
    reviewer: str = "founder"


class ProductionIn(BaseModel):
    run_id: str


# -- routes ----------------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/packs")
def packs() -> dict:
    out = []
    for task_dir in sorted(p for p in TASKS.glob("*/*") if (p / "TASK.md").is_file()):
        task_id = task_dir.relative_to(TASKS).as_posix()
        text = (task_dir / "TASK.md").read_text(encoding="utf-8")
        title = next(
            (ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), task_id
        )
        out.append(
            {
                "task_id": task_id,
                "title": title,
                "task_md": text,
                "output_name": _output_name(text),
                "grader": "check.py"
                if (task_dir / "check.py").is_file()
                else "rubric.md"
                if (task_dir / "rubric.md").is_file()
                else None,
                "replay_available": task_id in REPLAY_FOR,
                "inputs": list(_inputs(task_dir)),
                "pii_preview": _pii_preview(_inputs(task_dir)),
                "manual_minutes_assumed": MANUAL_MINUTES.get(task_id, MANUAL_MINUTES["custom"]),
            }
        )
    return {
        "packs": out,
        "server_key_configured": bool(config.env("NVIDIA_API_KEY"))
        and config.env("NVIDIA_API_KEY") != config.NIM_API_KEY_PLACEHOLDER,
        "models": {"executor": config.NIM_EXECUTOR_MODEL, "proposer": config.NIM_PROPOSER_MODEL},
    }


@app.post("/api/pii/preview")
def pii_preview(body: PreviewIn) -> dict:
    return _pii_preview({body.filename: body.text})


@app.post("/api/calibrate")
def calibrate(
    body: CalibrateIn, x_nim_api_key: str | None = Header(default=None, alias="X-NIM-API-Key")
) -> dict:
    run_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    run_dir = WEB_RUNS / run_id

    if body.custom_csv is not None:
        if body.replay:
            raise HTTPException(400, "A custom CSV has no recorded replay; calibrate it live.")
        task_dir = run_dir / "task"
        task_dir.mkdir(parents=True)
        fname = Path(body.custom_filename).name or "data.csv"
        task_text = body.custom_task or (
            f"# Custom report\n\n{fname} in this folder is the founder's data.\n\n"
            "Write `report.md` for the founder: a short table of the key figures computed "
            "exactly from the data, and three sentences on what they mean."
        )
        (task_dir / "TASK.md").write_text(task_text, encoding="utf-8")
        (task_dir / fname).write_text(body.custom_csv, encoding="utf-8")
        task_id = "custom"
    else:
        task_id = body.task_id or ""
        task_dir = _task_dir(task_id)

    if body.replay:
        name = REPLAY_FOR.get(task_id)
        if not name:
            raise HTTPException(400, f"No demo replay for {task_id}; calibrate it live.")
        shutil.copytree(REPLAYS / name, run_dir)  # fixtures are never mutated
        record = GOV.load_checkpoint(run_dir / GOV.CHECKPOINT_FILE)
        out_name = record["output_name"]
        # Re-check both drafts now, so the badges are computed rather than stored.
        record["baseline_checks"] = _checks(task_dir, out_name, record["baseline_output"])
        record["candidate_checks"] = _checks(task_dir, out_name, record["candidate_output"])
        (run_dir / GOV.CHECKPOINT_FILE).write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        _save_meta(
            run_dir,
            {
                "task_id": task_id,
                "mode": "replay",
                "output_name": out_name,
                "task_dir": str(task_dir),
                "calibration_seconds": 0.0,
                "manual_minutes_assumed": MANUAL_MINUTES.get(task_id, 60),
            },
        )
        return _view(run_dir)

    nim = _nim(x_nim_api_key)
    t0 = time.monotonic()
    run_dir.mkdir(parents=True, exist_ok=True)
    base_tree = GOV.read_files(REPLAYS / "sales_summary_run" / GOV.BASELINE_DIR)
    prompt = _user_prompt(task_dir)
    out_name = _output_name((task_dir / "TASK.md").read_text(encoding="utf-8"))
    try:
        baseline = nim.chat(prompt, role="executor", system=_system(base_tree), temperature=0)
        critique = nim.chat(
            "You improve an AI agent's harness. Below are the task, the agent's current harness "
            "and its output. Find what is wrong with the output and rewrite the harness so the "
            "next attempt is better. Reply with ONLY a JSON object with keys guardrails_md, "
            "longterm_memory_md, check_py (a standalone Python self-check script the agent "
            "can run) and rationale.\n\n# TASK\n\n"
            + prompt
            + "\n\n# HARNESS\n\n"
            + json.dumps(base_tree, indent=1)
            + "\n\n# OUTPUT\n\n"
            + baseline.text,
            role="proposer",
            temperature=0,
        )
        m = re.search(r"\{.*\}", critique.text, re.S)
        try:
            prop = json.loads(m.group(0) if m else "")
        except ValueError as exc:
            raise HTTPException(502, "The proposer model did not return JSON; try again.") from exc
        cand_tree = dict(base_tree)
        for key, rel in (
            ("guardrails_md", "guardrails.md"),
            ("longterm_memory_md", "LongTermMEMORY.md"),
            ("check_py", "scripts/check.py"),
        ):
            if isinstance(prop.get(key), str) and prop[key].strip():
                cand_tree[rel] = prop[key].rstrip() + "\n"
        candidate = nim.chat(prompt, role="executor", system=_system(cand_tree), temperature=0)
    except HTTPException:
        raise
    except Exception as exc:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise _nim_error(exc) from None

    preview = _pii_preview(_inputs(task_dir))
    (run_dir / "input_preview.json").write_text(
        json.dumps({"task_id": task_id, **preview}, indent=2) + "\n", encoding="utf-8"
    )
    GOV.write_checkpoint(
        run_dir,
        task_id=task_id,
        mode="seq",
        k=1,
        candidate_label="c1",
        baseline_tree=base_tree,
        candidate_tree=cand_tree,
        baseline_output=baseline.text,
        candidate_output=candidate.text,
        baseline_checks=_checks(task_dir, out_name, baseline.text),
        candidate_checks=_checks(task_dir, out_name, candidate.text),
        rationale=str(prop.get("rationale", ""))[:2000],
        telemetry=nim.telemetry.to_dict(),
    )
    nim.telemetry.write(run_dir)
    _save_meta(
        run_dir,
        {
            "task_id": task_id,
            "mode": "live",
            "output_name": out_name,
            "task_dir": str(task_dir),
            "calibration_seconds": round(time.monotonic() - t0, 1),
            "manual_minutes_assumed": MANUAL_MINUTES.get(task_id, 60),
        },
    )
    return _view(run_dir)


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict:
    return _view(_run_dir(run_id))


@app.post("/api/governance/resolve")
def resolve(body: ResolveIn) -> dict:
    run_dir = _run_dir(body.run_id)
    cp = run_dir / GOV.CHECKPOINT_FILE
    try:
        report = GOV.apply_governance_decisions(cp, body.decisions, reviewer=body.reviewer[:80])
        EXPORT.export_governed(cp, run_dir)
    except GOV.GovernanceError as exc:
        raise HTTPException(409, str(exc)) from None
    return {**_view(run_dir), "report": report}


@app.post("/api/production/run")
def production(
    body: ProductionIn,
    x_nim_api_key: str | None = Header(default=None, alias="X-NIM-API-Key"),
) -> dict:
    run_dir = _run_dir(body.run_id)
    meta = _meta(run_dir)
    cp = run_dir / GOV.CHECKPOINT_FILE
    if GOV.status(cp) != GOV.STATUS_RESOLVED:
        raise HTTPException(409, "Resolve every rule at the governance gate first.")
    task_dir = Path(meta["task_dir"])
    record = GOV.load_checkpoint(cp)
    cal = record.get("telemetry") or {}

    if meta["mode"] == "replay":
        single = json.loads((run_dir / "single_call_result.json").read_text(encoding="utf-8"))
        output, tel, seconds = single["output"], dict(single["telemetry"]), 0.0
        note = (
            "Replayed fixture: this output was authored for the all-approved harness, so it "
            "does not reflect edits or rejections made here. No API call was made."
        )
    else:
        nim = _nim(x_nim_api_key)
        t0 = time.monotonic()
        try:
            res = nim.chat(
                _user_prompt(task_dir),
                role="executor",
                system=_system(GOV.governed_tree(cp)),
                temperature=0,
            )
        except Exception as exc:
            raise _nim_error(exc) from None
        seconds = round(time.monotonic() - t0, 1)
        output, note = res.text, "Live: one NVIDIA NIM call with the approved frozen harness."
        tel = {
            "models_used": [res.model],
            "api_calls": 1,
            "prompt_tokens": res.prompt_tokens,
            "completion_tokens": res.completion_tokens,
            "total_tokens": res.total_tokens,
            "estimated_cost_eur": 0.0,
            "pii_redacted_count": res.pii_redaction_count,
        }

    checks = _checks(task_dir, meta["output_name"], output)
    manual = meta["manual_minutes_assumed"]
    machine = float(meta.get("calibration_seconds") or 0) + seconds
    result = {
        "output_name": meta["output_name"],
        "output": output,
        "checks": checks,
        "telemetry": tel,
        "note": note,
        "scorecard": {
            "baseline": record["baseline_checks"],
            "candidate": record["candidate_checks"],
            "production": checks,
            "calibration_api_calls": cal.get("api_calls"),
            "production_api_calls": tel.get("api_calls", 1),
            "calibration_tokens": cal.get("total_tokens"),
            "production_tokens": tel.get("total_tokens"),
            "estimated_cost_eur": 0.0,
            "manual_minutes_assumed": manual,
            "machine_seconds": machine,
            "minutes_saved_estimate": round(max(0.0, manual - machine / 60), 1),
            "token_counts": tel.get("token_counts", "reported by NVIDIA NIM"),
        },
    }
    (run_dir / meta["output_name"]).write_text(output, encoding="utf-8")
    (run_dir / "production.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return {**_view(run_dir), "production": result}


@app.get("/api/export/{run_id}")
def export_run(run_id: str, kind: str = Query("harness", pattern="^(report|harness|audit)$")):
    run_dir = _run_dir(run_id)
    meta = _meta(run_dir)
    if kind == "report":
        prod = run_dir / "production.json"
        if prod.is_file():
            body = json.loads(prod.read_text(encoding="utf-8"))["output"]
        else:
            body = GOV.load_checkpoint(run_dir / GOV.CHECKPOINT_FILE)["candidate_output"]
        return Response(
            body,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{meta["output_name"]}"'},
        )
    if kind == "audit":
        audit = run_dir / GOV.AUDIT_FILE
        if not audit.is_file():
            raise HTTPException(409, "No audit log yet: resolve the governance gate first.")
        return FileResponse(
            audit, media_type="application/json", filename=f"governance_audit-{run_id}.json"
        )
    bundle = run_dir / EXPORT.BUNDLE_DIR
    if not bundle.is_dir():
        raise HTTPException(409, "No exported harness yet: resolve the governance gate first.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(bundle.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                zf.write(p, f"exported_harness/{p.relative_to(bundle).as_posix()}")
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="exported_harness-{run_id}.zip"'},
    )

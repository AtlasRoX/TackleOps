# Handoff: NVIDIA NIM substrate, PII scrubber, telemetry
- `tackle/substrate/nim.py`: `class NIMSubstrate(BaseSubstrate)`; `__init__(launcher=None, *, api_key=None, base_url=None, executor_model=None, proposer_model=None, telemetry=None, max_retries=4, backoff_base=1.0, backoff_max=30.0, timeout=120.0, scrub_pii=True, client=None, async_client=None, sleep=time.sleep, async_sleep=None)`.
- `NIMSubstrate.chat(prompt=None, *, role="executor"|"proposer", messages=None, system=None, **params) -> NIMResult`; `async achat(...)` is the same on `AsyncOpenAI`.
- `NIMSubstrate.run_once(task_prompt, install, run_dir, *, role="executor") -> Path` writes `events.jsonl`, `output.md`, `metadata.json` and `telemetry.json`. Also: `surface()`, `materialise()` (writes `_composed/system.md`), `execute()`, `read_trajectory()`, `preflight()`.
- `NIMResult` (frozen dataclass) has text, role, requested_model, model, token counts, attempts, `fallback_triggered`, `pii_redaction_count` and `elapsed_seconds`; `.metadata()` returns it without the text. `NIMError` is raised once retries are exhausted.
- Retries: HTTP 429/503 back off exponentially (Retry-After is honoured). A proposer that still fails, or times out, falls back to the executor model. Other errors are re-raised unchanged.
- `tackle/core/pii.py`: `scrub_text(text, *, kind="text"|"csv"|"tsv"|"markdown") -> PIIResult(.text, .counts, .pii_redaction_count, .summary())`, `scrub_file(path) -> PIIResult`, `scrub_tree(root) -> {"pii_redaction_count", "by_kind", "files"}`.
- `context.build(..., scrub_pii: bool | None = None)` scrubs `task.md` and `source/`; `ContextTree.pii_redaction_count` holds the count.
- `tackle/core/ledger.py`: `Telemetry.record_call(model, prompt_tokens=0, completion_tokens=0, *, fallback_triggered=False, failed=False)`, `.record_pii(n)`, `.to_dict()`, `.write(run_dir) -> Path` (`telemetry.json`).
- `tackle/substrate/base.py`: `BaseSubstrate = Substrate`, an alias for explicit subclassing.
- Config keys (`tackle/config.py`, `.env.example`): `NVIDIA_API_KEY`, `NIM_EXECUTOR_MODEL`, `NIM_PROPOSER_MODEL`, `NIM_BASE_URL`, `TACKLE_PII_SCRUB` (default off), plus `NIM_API_KEY_PLACEHOLDER`.
- Key hygiene: `NVIDIA_API_KEY` is in `SCRUB_ENV`, and `provider_keys("nvidia/...")` keeps it only for an OpenCode solver on NVIDIA's own provider. The key is never in repr, logs or artifacts.
- `pyproject.toml`: new extra `nim = ["openai>=1.40,<3"]`. `my_agent/agent.toml` names the NIM keys in comments only; real values belong in `.env`.
- Not done: no `my_agent` adapter launcher wires `NIMSubstrate.run_once` yet (that adapter was outside the allowed file scope).
- Tests: `tests/test_nim_substrate.py` (429 fallback, 503 retry, timeout, async, PII, key hygiene, telemetry) and `tests/test_subprocess_env.py` both pass.

# Handoff: human governance checkpoint and single-call export
- Flag: `run_parallel(...)` and `run_sequential(...)` take `human_checkpoint: bool | None = None`. `None` resolves in `governance.enabled(adapter, flag)`: `TACKLE_HUMAN_CHECKPOINT` (1/0) wins if set; otherwise the checkpoint is on for `--bench my` and off for the published benchmarks. It applies at k=1 only.
- Pause: once the k=1 final has been rolled, `governance.checkpoint_mode(result, *, adapter, work_dir, base, base_tree, rationale="")` writes `<work_dir>/governance/<mode>1/checkpoint.json` and `baseline_harness/`. It sets `ModeResult.checkpoint` and `ModeResult.awaiting_review`.
- Halt: while the checkpoint is pending, `selection.run_selection` and `selection.trivial_selection` return `ok=False` with an `awaiting_human_review: ...` error and write no `selection.json`. As a result, `reflect_adoption` and `Library.add` do nothing.
- Resume: on a resumed run whose checkpoint is resolved, the governed tree replaces `result.trees[final]` and `harnesses/<final>/`. Limitation: the final deliverable still comes from the probe rollout, which used the ungoverned candidate; it is not re-rolled.

`checkpoint.json` schema (version 1):
```
{ "schema_version": 1, "task_id": str, "status": "awaiting_human_review" | "resolved",
  "mode": "seq" | "agg", "k": 1, "candidate_label": str, "created_at": ISO-8601 UTC,
  "baseline_fingerprint": sha256, "candidate_fingerprint": sha256,
  "baseline_output": markdown str, "candidate_output": markdown str,
  "baseline_checks" / "candidate_checks": { "available": bool, "n_passed": int|null,
      "n_criteria": int|null, "criteria": [{"criterion": str, "pass": bool}], "error"?: str },
  "proposed_diffs": [{ "id": "d1"..., "file_path": rel, "change_type": "added"|"modified"|"removed",
      "rationale": str, "unified_diff": str, "new_content": str|null,
      "decision": "pending"|"approved"|"edited"|"rejected", "founder_content"?: str }],
  "telemetry": { "ledger": Ledger.to_dict() },
  # added on resolve: "resolved_at", "reviewer", "governed_fingerprint" }
```

- Signature: `apply_governance_decisions(checkpoint: Path | str, decisions: Mapping[str, str | Mapping[str, Any]], *, target_harness: Path | str | None = None, reviewer: str = "founder") -> dict`. A decision is `"approved"`, `"rejected"` or `{"decision": "edited", "new_content": str}`.
- Rules: every diff id must have a decision; nothing is approved by default. The resulting tree is validated before anything is written: no grader-verdict markers, and every `.py` file must compile. If validation fails, `GovernanceError` is raised and the checkpoint stays pending. Resolving twice raises.
- On success it writes `governed_harness/` (and `target_harness`, if given), sets the checkpoint to `"resolved"`, and appends one row per diff to `governance_audit.json` with fields `at, reviewer, task_id, diff_id, file_path, change_type, decision, sha256_before, sha256_after`.
- Return value: `{task_id, status, approved, edited, rejected, changed_files, governed_harness, governed_fingerprint, validation: {ok, errors}, baseline_checks, candidate_checks, telemetry, audit}`.
- Export: `tackle-export --checkpoint <checkpoint.json> --out DIR`, or `export.export_governed(checkpoint, out) -> Path`. It needs a resolved checkpoint. `DIR/exported_harness/` contains `systemprompt.md`, `guardrails.md`, `LongTermMEMORY.md`, `scripts/check.py` (each only if present in the governed tree), `run_single_call.py`, `pii.py` and `manifest.json`.
- Runner: `run_single_call.py --task TASK.md [inputs...] --out OUT [--output-name output.md] [--model] [--base-url] [--no-scrub]`. It makes exactly one NIM chat call through stdlib `urllib`, PII-scrubs the inputs, then runs `scripts/check.py OUT TASK_DIR` locally without `NVIDIA_API_KEY`. It writes `run_summary.json` and exits 1 if a check fails.
- Tests: `pytest tests/test_my_agent.py tests/test_governance_gate.py` passes (26 tests).

# Handoff: Founder Ops pack 3 and demo replays
- New task: `reports/03-competitor-pricing` (`my_agent/tasks/reports/03-competitor-pricing/`), containing `TASK.md`, `competitors.csv` and `check.py`. The agent writes `battlecard.md`. The competitors (Framecast, Relaybook, Clipnote) are fictional: a synthetic snapshot, not real vendor prices.
- `check.py` passes a battlecard only if:
  - every competitor `$` price matches the CSV (the founder's own `$14` and `$25` are allowed),
  - every paid plan price is shown,
  - claims 2 and 4 are marked Unsupported and claim 3 Unverifiable,
  - every Battlecard line naming a competitor cites a real `[competitors.csv: <Competitor> <Tier>]` row,
  - there are at least 3 risks and at least 5 non-leading questions with no `$` anchoring,
  - no vendor contact details were copied.
- Replay `demo_replays/sales_summary_run/`: task `reports/01-sales-summary`. Baseline passes 4/8 checks and the candidate 8/8.
- Replay `demo_replays/competitor_pricing_run/`: task `reports/03-competitor-pricing`. Baseline passes 2/14 checks and the candidate 14/14.
- Each replay folder holds `input_preview.json`, `checkpoint.json` (pending, 3 diffs: `guardrails.md`, `LongTermMEMORY.md`, `scripts/check.py`), `baseline_harness/` and `single_call_result.json`.
- The replay outputs are hand-authored fixtures, and every file says so. Check results come from running the real `check.py`. Token counts are estimates (characters / 4); no NIM call was recorded. Rebuild them with `python scripts/build_demo_replays.py`.
- `scripts/run_my_agent.sh --mode replay` makes 0 API calls. It copies the replays to `runs/demo_replay/`, re-checks the outputs locally, applies the "mixed" founder decisions (approve `guardrails.md`, edit memory, reject `scripts/check.py`), exports `exported_harness/` and shows the single-call result. Options: `--run NAME`, `--decisions approve-all`, `--out DIR`.
- `scripts/run_my_agent.sh --mode live [--task reports/03-competitor-pricing]` makes 3 NIM calls through `NIMSubstrate` (baseline, proposer critique, candidate), runs the real `check.py`, and writes a pending checkpoint under `runs/demo_live/`. It needs `NVIDIA_API_KEY` and exits 2 without it.
- `python scripts/founder_demo.py resolve --checkpoint <cp> --decide d1=approved d2=edited:<file> d3=rejected` applies the decisions and exports the bundle.
- `parallel` and `sequential` modes are unchanged.
- Tests: `tests/test_my_agent.py` now expects 3 bundled tasks and adds `FounderOpsPackTests`.

# Handoff: web workbench (`web/`)
- Run: `pip install -e '.[web]'`, then `uvicorn web.server:app --port 8000` and open http://127.0.0.1:8000. Runs are stored in `<TACKLE_RUNS_DIR>/web/<run_id>/`.
- Files:
  - `web/server.py`: the FastAPI app.
  - `web/static/index.html`, `app.css` and `app.js`: React 18, `htm`, `marked` and DOMPurify loaded from the esm.sh CDN; no build step.
- `GET /` serves the UI. `GET /api/docs` serves the OpenAPI docs.
- `GET /api/packs` returns `{packs: [{task_id, title, task_md, output_name, grader, replay_available, inputs, pii_preview, manual_minutes_assumed}], server_key_configured, models}`.
- `POST /api/pii/preview {text, filename}` returns `{pii_redaction_count, files: [{file, by_kind, masked_preview}]}`.
- `POST /api/calibrate {task_id, replay: bool, custom_csv?, custom_filename?, custom_task?}`, with an optional `X-NIM-API-Key` header, returns a run view: `{run_id, task_id, mode, output_name, input_preview, checkpoint, ...}`.
  - Replay copies `demo_replays/<run>` and re-runs `check.py`, making 0 calls. It is available for `reports/01-sales-summary` and `reports/03-competitor-pricing`.
  - Live makes 3 NIM calls (executor baseline, proposer critique, executor candidate) and writes a pending `checkpoint.json`.
  - Errors: 400 for a replay on a pack without one or on a custom CSV; 401 with no key; 502 when NIM fails.
- `POST /api/governance/resolve {run_id, decisions: {id: {decision, new_content?}}}` runs `apply_governance_decisions` and `export_governed`. It returns the run view plus `report`, or 409 on a validation or state error.
- `POST /api/production/run {run_id}` (optional `X-NIM-API-Key`) runs the frozen harness. In live mode that is 1 NIM call; in replay it returns the fixture result and says it was authored for the all-approved harness. It returns a `production` object with `output`, `checks`, `telemetry` and `scorecard`.
- `GET /api/export/{run_id}?kind=report|harness|audit` returns the Markdown report, `exported_harness-<run_id>.zip` or `governance_audit-<run_id>.json`.
- Also `GET /api/runs/{run_id}`, which returns the run view.
- Key handling: the browser key lives in `sessionStorage` only and is sent as `X-NIM-API-Key`. The server passes it to `NIMSubstrate(api_key=...)` for that request and never stores, logs or returns it. If the header is absent, the server's own `NVIDIA_API_KEY` is used.
- Time saved is an estimate: it subtracts machine time from an assumed manual effort per pack (`MANUAL_MINUTES` in `server.py`), and the UI labels it as an assumption.

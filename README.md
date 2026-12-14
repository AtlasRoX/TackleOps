<p align="center"><img src="assets/banner.png" alt="Tackle: describe your work, get an agent that keeps getting better" width="100%"></p>

# Tackle

Tackle improves an AI agent's *harness*: the instructions, skills, sub-agents, plugins
and memory files around a task executor. For each task it runs the executor several
times, has an improver agent propose harness edits, keeps the edits that the blind
selection prefers, and carries what it learned to the next task in the same domain.

Each task spends a fixed budget set by the scale `k`: R = 4k executor rollouts and
P = 3k improver sessions. Two recursion modes are supported:

- `parallel` (stored on disk as `agg`): improver stages branch from the same parent and
  the best result is selected.
- `sequential` (stored as `seq`): each stage refines the previous stage's harness.

Supported benchmarks are JobBench (`jb`), LAB (`lab`) and WorkBuddy-Bench (`wb`), plus
your own tasks (`my`; see [Build your own agent](#build-your-own-agent)).
Supported executors ("substrates") are OpenCode (`oc`) and the Codex CLI (`cx`).

## Install

Tackle needs Python 3.12 or 3.13 on Linux or macOS. Benchmark setup also needs `git`,
`uv` and `npm`; WorkBuddy-Bench also needs `docker` and `curl`. The improver runs through
the `claude` CLI or OpenCode.

Install from a source checkout. Setup reads the bundled runners in `third_party/`, which
are not part of the Python wheel.

```
uv venv && . .venv/bin/activate
uv pip install -e '.[render]'
cp .env.example .env
```

Try the workflow offline before spending money. The demo uses local, deterministic
editors, so it needs no model or benchmark:

```
tackle-demo --k 2 --mode both
```

## Build your own agent

Fork this repository, describe your work in [`my_agent/`](my_agent/README.md), and let
Tackle improve an agent for it:

The [user guide](docs/GUIDE.md) walks through every step, explains the results, and lists
fixes for common problems.

1. Edit `my_agent/agent.toml`: one paragraph on what the agent does.
2. Replace the example tasks in `my_agent/tasks/<area>/<task>/` with real examples of your
   work: a `TASK.md` request, the input files, and a `check.py` or `rubric.md` to grade the
   result. The agent and the improver never see the graders.
3. Set your models and provider key in `.env`, for example
   `TACKLE_SOLVER_MODEL=anthropic/<model>` and `ANTHROPIC_API_KEY=...`.
4. Run it:

   ```
   tackle-setup my
   scripts/run_my_agent.sh --k 1
   ```

The script improves the harness task by task, grades the chosen runs, prints a report, and
exports the newest adopted harness to `exported-agent/`: `AGENTS.md`, `.opencode/skills/`,
`.opencode/agent/` and `scripts/`. Copy those into any project where you run OpenCode. Run
`tackle-export --bench my --k 1 --mode parallel --list --out x` to see every adopted harness,
and `--task <area>/<task>` to export a specific one.

The result is only as good as the tasks: use several realistic tasks per area, with graders
that check what you actually care about.

## Configuration

Tackle reads `.env` in the deployment root. Values already set in the shell win.

| Variable | Purpose |
|---|---|
| `TACKLE_SOLVER_MODEL` | Executor model, OpenCode `provider/model` syntax. Required. |
| `TACKLE_JUDGE_MODEL` | Judge model, bare model ID; for `--bench my` rubrics, a `provider/model` ID (default: the improver model). Required for benchmark judging. |
| `TACKLE_IMPROVER_MODEL` | Improver model; empty means the executor model. |
| `TACKLE_RUNS_DIR` | Output root; default `runs/`. |
| `TACKLE_AGENT_DIR` | Your agent folder for `--bench my`; default `my_agent/`. |
| `TACKLE_CODEX_*` | Codex executor endpoint, key, container URL and model. |
| `TACKLE_JUDGE_BASE_URL`, `TACKLE_JUDGE_API_KEY` | Optional JobBench judge endpoint. |
| `TACKLE_HOME` | Deployment root (holds `.env`, `dependencies/`, `runs/`, `third_party/`). Default: the source checkout, else the working directory. |
| `TACKLE_DOTENV` | Another `.env` file to read; `0` or `none` reads no file. |

`.env` values may be quoted. A `#` starts a comment only after whitespace, so a value
such as `key#1` is kept whole; quote a value that must contain ` #`.

### Vertex AI backend

Vertex AI is optional. Set `GOOGLE_CLOUD_PROJECT` (or `TACKLE_VERTEX_PROJECT`) and,
if needed, `GOOGLE_CLOUD_LOCATION` (default `global`). Authenticate with Application
Default Credentials before setup.

### Codex executor

The Codex CLI calls an OpenAI Responses endpoint. To serve a Vertex model through one,
install the `bridge` extra and start the local proxy:

```
uv pip install -e '.[bridge]'
tackle-bridge --model <model-id>
```

The bridge writes its settings, including a generated access key, to
`dependencies/codex/bridge.env` with owner-only permissions, and does not print the
key. Append that file to `.env`, then run setup with `--substrate cx`.

The bridge listens on loopback by default. For Docker-based WorkBuddy runs, bind it
to the Docker bridge address (for example `--host 172.17.0.1`) rather than
`0.0.0.0`: binding every interface exposes the proxy to the network.

## Benchmarks

Install one benchmark's pinned tools, runner overlays, dependencies and data:

```
tackle-setup jb                    # or lab, or wb [--subset office|web|code]
tackle-check --bench jb            # verify the installation and model settings
```

Setup verifies the bundled runners and patches against `dependencies/ASSETS.json` and
refuses changed copies. After an intended change, record the new hashes with
`python scripts/check_provenance.py --update` and review the manifest diff.
Pins and patch purposes are in [`dependencies/PINNED.md`](dependencies/PINNED.md).

Each wrapper script runs a sweep, then judges and reports the same run:

```
scripts/run_jobbench.sh --k 1 --mode parallel
scripts/run_lab.sh --k 1 --mode sequential --seed 7
scripts/run_workbuddy.sh --subset web --k 1
```

The steps can also run separately:

```
tackle --bench jb --k 1 --mode parallel --dry-run    # print the stream; spend nothing
tackle --bench jb --k 1 --mode parallel
tackle-judge --bench jb --k 1 --mode parallel
tackle-report --bench jb --k 1
```

### JobBench

Tasks come from the public JobBench dataset on Hugging Face. The resolved revision is
recorded in `dependencies/job-bench-eval/dataset/main/.tackle-download.json`. The
dataset is public, so an executor with web access could retrieve reference material.
Professions are grouped into broader occupation families, and each family keeps one
experience library.

### LAB

LAB task files come from the pinned `harvey-labs` checkout. Rendering problems in the
judging environment stop the run as infrastructure errors; they are not reported to the
improver as harness faults.

### WorkBuddy-Bench

WorkBuddy runs tasks in Docker through Harbor. The patched dataset fetcher verifies each
archive against the dataset's `SHA256SUMS` and refuses one it cannot verify. The
WorkBuddy license includes a territorial limitation concerning use within the European
Union; read it before use.

## Experiments

A run lives under `runs/<bench>-<substrate>-<mode><k>[-s<seed>][-<tag>]/`. Reruns resume:
a rollout is reused only when its harness, its inputs and its executor identity (model,
substrate, pinned executor version and settings) all match. Changing the model in the
same namespace is refused.

Public runs use the pinned inputs above. Historical runs may have used different tasks,
model deployments and local tooling, so results are not directly comparable.

## Development

```
uv pip install -e '.[dev]'
ruff check tackle scripts tests
mypy tackle
TACKLE_DOTENV=0 python -m unittest discover -s tests -p "test_*.py"
```

`TACKLE_DOTENV=0` keeps a local `.env` out of the tests.

The README banner is generated: edit `scripts/render_banner.py` (or the logo and wordmark
SVGs it reuses) and run `python scripts/render_banner.py`, which needs Playwright.

## License

Apache-2.0; see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). Bundled third-party runners keep
their own licenses; see
[`third_party/README.md`](third_party/README.md) and
[`dependencies/README.md`](dependencies/README.md).

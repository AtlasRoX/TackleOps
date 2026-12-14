# Tackle user guide

This guide explains how to use Tackle to build an agent for your own work, how to read what
it produces, and how to use the result. For installation details and the research
benchmarks, see the [README](../README.md).

- [How Tackle works](#how-tackle-works)
- [Before you start](#before-you-start)
- [Quick start](#quick-start)
- [Build your own agent, step by step](#build-your-own-agent-step-by-step)
- [Choosing settings](#choosing-settings)
- [Command reference](#command-reference)
- [Troubleshooting](#troubleshooting)
- [Safety](#safety)

## How Tackle works

An agent is a model plus a *harness*: the system prompt, guardrails, memory file, skills,
sub-agents and helper scripts that shape how the model works. Tackle keeps the model fixed
and improves the harness.

For each task, in order:

1. **Base runs.** The executor (OpenCode or Codex) does the task with the current harness.
2. **Edits.** An improver model studies what happened and rewrites the harness, several
   times. One editor focuses on how the agent investigates, one on knowledge of the area,
   and one combines the best ideas.
3. **Runs with the edits.** The executor does the task again with each new harness.
4. **Blind selection.** A selector compares the outputs without knowing which harness made
   them and without seeing your graders, and picks the best one.
5. **Reflection.** The improver writes down what the chosen harness did and the lesson that
   transfers.
6. **Library.** The chosen harness and its lesson go into the area's library, which the
   improver reads before the next task in the same area.

Your graders (`check.py`, `rubric.md`) are never shown to the agent, the improver or the
selector. They run afterwards and only measure the result, so the agent cannot learn to
game them.

The amount of work per task is set by the scale `k`: 4k executor runs and 3k improver
sessions.

## Before you start

You need:

- Linux or macOS with Python 3.12 or 3.13, `git` and `npm`.
- Access to at least one model that OpenCode supports, for example through an Anthropic,
  OpenAI or Google API key, or Vertex AI.
- A handful of real examples of the work you want the agent to do.

Every run calls your models and costs money. With `--k 1`, each task uses 4 executor runs
and 3 improver sessions, plus selection, reflection and grading. Start with two or three
small tasks and look at the bill before scaling up.

## Quick start

```
git clone <your fork> tackle && cd tackle
uv venv && . .venv/bin/activate
uv pip install -e '.[render]'
cp .env.example .env
tackle-demo --k 2 --mode both
```

The demo runs the whole loop on a toy ledger task with scripted editors. It needs no model
and costs nothing; it shows the folders and reports a real run produces.

## Build your own agent, step by step

### 1. Fork and install

Fork the repository so you can keep your agent folder under version control, then install
as in the quick start. Install the executor once:

```
tackle-setup my
```

This clones and patches the pinned OpenCode and installs Bun under `dependencies/`. Add
`--substrate cx` to use the Codex CLI instead.

### 2. Configure your models

Edit `.env`. The executor and improver use OpenCode's `provider/model` IDs.

| Setting | What it is | Example |
|---|---|---|
| `TACKLE_SOLVER_MODEL` | The model your agent runs on. Required. | `anthropic/<model>` |
| `TACKLE_IMPROVER_MODEL` | The model that rewrites the harness. Empty: same as the solver. | `anthropic/<model>` |
| `TACKLE_JUDGE_MODEL` | The model that checks `rubric.md` criteria. Empty or a bare ID: the improver model. | `openai/<model>` |
| Provider key | The key the provider reads. | `ANTHROPIC_API_KEY=...` |

A stronger improver than solver often pays off: the improver's work is small, and the
solver's harness is what you keep.

### 3. Describe the agent

Edit `my_agent/agent.toml`:

| Field | Meaning |
|---|---|
| `name` | A short name. Runs are stored under `runs/my/<name>/`. |
| `work` | What the agent does, written the way you would brief a new colleague. Required. |
| `domain_word` | What you call a group of related tasks, such as "area", "client" or "project". |
| `timeout` | Seconds one attempt at one task may take. Default 1800. |
| `[guidance]` | Optional advice per area, keyed by the folder name under `tasks/`. |

Describe the work, not how it is checked. Tackle refuses a `work` or `guidance` text that
mentions scores, rubrics, graders, evaluation or benchmarks, because the improver would
otherwise optimise for the measurement instead of the work.

### 4. Write tasks

Each task is a folder `my_agent/tasks/<area>/<task>/`:

```
my_agent/tasks/reports/01-sales-summary/
  TASK.md        the request, exactly as the agent receives it
  sales.csv      input files the agent may read (any number, any format)
  check.py       grader (hidden from the agent)
  rubric.md      grader (hidden from the agent)
  expected/      reference data for check.py (hidden from the agent)
```

The agent works in a fresh folder with your input files in `task_folder/`. It writes the
files it delivers to `output/`.

Write good tasks:

- **Use real work.** Copy real requests and real input files, with private data removed.
- **Name the deliverables.** Say which files you want back and what goes in them.
- **Group by area.** Lessons carry forward only within an area. Put three or more related
  tasks in each area.
- **Order them.** Tasks in an area run in name order. Number the folders (`01-`, `02-`)
  and put simpler tasks first.
- **Pick tasks the agent gets partly wrong.** A task it already does perfectly teaches
  nothing.

### 5. Write graders

Graders decide how you measure the agent. Each criterion counts as one point. A task can
have `check.py`, `rubric.md`, or both.

**`check.py`** checks the output with code. Tackle runs it as

```
python check.py <output dir> <task folder>
```

from the task's own folder, so it can read `expected/`. It must print, as the last thing on
standard output, either a list of criteria:

```json
{"criteria": [
  {"criterion": "totals.csv exists", "pass": true},
  {"criterion": "grand total is 13552.00", "pass": false, "reason": "found 13500"}
]}
```

or a count: `{"passed": 3, "total": 4}`. A non-zero exit means the grader itself failed.
Tackle records that as "not graded", never as zero. See the example in
`my_agent/tasks/reports/01-sales-summary/check.py`.

**`rubric.md`** lists criteria for a model judge, one per list item (`- `, `* ` or `1. `).
Other lines are notes and are ignored:

```markdown
Notes for myself: the memo must explain the March increase.

- States the February total (1,025.50) and the March total (1,781.00).
- Names Travel as the largest driver of the increase.
- Gives two concrete suggestions tied to Travel or Meals.
```

Write rubric items that a careful reader can check from the delivered files alone, one
fact or property per item. Put exact values in the item when they matter.

Use `check.py` for anything exact (numbers, file names, formats) and `rubric.md` for
judgement (clarity, reasoning, tone).

### 6. Check and preview

```
tackle-check --bench my
tackle --bench my --k 1 --dry-run
```

`tackle-check` confirms OpenCode is installed, the models are set and every task loads.
The dry run prints the task order and where results will go, and spends nothing.

### 7. Run

```
scripts/run_my_agent.sh --k 1
```

The script runs four steps on the same run, which you can also run yourself:

```
tackle --bench my --k 1 --mode parallel          # improve, task by task
tackle-judge --bench my --k 1 --mode parallel    # grade the chosen outputs
tackle-report --bench my --k 1 --mode parallel   # summarise the grades
tackle-export --bench my --k 1 --mode parallel --out exported-agent
```

A run can be stopped and started again with the same command: finished work is reused.

### 8. Read the results

`tackle-report` prints one line per mode, for example:

```
  parallel k=1: n=  2 | score  87.50% | picked output: final 1 / candidate 1 / base 0
```

- `score` is the share of criteria passed by the outputs that selection chose.
- `picked output` counts what selection chose: a combined `final` harness, a single
  `candidate` edit, or the unchanged `base`. Mostly `base` means the edits did not help.

To compare against the unchanged agent, grade the base runs too:

```
tackle-judge --bench my --k 1 --mode parallel --bases
```

Everything is kept under `runs/my/<name>/`:

| Path | Contents |
|---|---|
| `adapt/my-oc-agg1/<task>/summary.json` | What happened on each task, including errors. |
| `adapt/my-oc-agg1/<task>/harnesses/` | Every harness version tried. |
| `adapt/my-oc-agg1/judged.json` | Grades of the chosen outputs. |
| `library/my/k1-oc/agg/<area>/` | Adopted harnesses and their lessons (`EXPERIENCE.md`). |
| `store/<area>/<task>/model_output/` | Every output the agent delivered. |
| `store/<area>/<task>/eval_result/` | Grader results per output. |

### 9. Export and use the agent

```
tackle-export --bench my --k 1 --mode parallel --out exported-agent
```

This writes the most recently adopted harness:

- `AGENTS.md`: the system prompt, guardrails and memory.
- `.opencode/skills/`: skills the agent can load when needed.
- `.opencode/agent/`: sub-agents.
- `scripts/`: helper scripts the instructions refer to.
- `TACKLE_EXPERIENCE.md`: why this harness was adopted.

Copy these into the root of the project where you run OpenCode, then run OpenCode there with
the same model. These are the files the pinned OpenCode 1.14 loads. With `--substrate cx`,
you get `AGENTS.md` and Codex configuration instead.

Other export options:

- `--list` shows every adopted harness.
- `--task <area>/<task>` exports the harness adopted on that task.
- `--domain <area>` limits the choice to one area.

The newest harness has learned from every earlier task in its area. To use the agent for
several areas, export each area separately.

### 10. Improve it further

- **Add tasks** where the exported agent still makes mistakes, then run again. Existing
  work is reused; only new tasks cost money.
- **Change the model** by starting a new run folder: set `TACKLE_RUNS_DIR` to a new path.
  Tackle refuses to mix models in one run.
- **Start from your best harness:** copy an exported harness tree (from the library's
  `harness/` folder, not the rendered export) into `my_agent/base/`. New runs start from it.

## Choosing settings

| Option | Default | When to change |
|---|---|---|
| `--k N` | 1 | Higher tries more edits per task. Cost grows linearly. |
| `--mode parallel` | parallel | `parallel` tries independent edits and picks the best. `sequential` refines one harness step by step. `parallel,sequential` runs both for comparison. |
| `--seed N` | none | Shuffles task order. Each seed is a separate run. |
| `--workers N` | 1 | Runs N areas at the same time. Tasks within an area always run in order. |
| `--max-tasks N` | all | Runs only the first N tasks of each area. Good for a cheap first try. |
| `--only-domains a,b` | all | Runs only these areas. |
| `--substrate cx` | oc | Uses the Codex CLI as the executor. |

## Command reference

| Command | Purpose |
|---|---|
| `tackle-setup my` | Install the executor for your own agent. |
| `tackle-check --bench my` | Check that everything is ready, without calling a model. |
| `tackle --bench my ...` | Run the improvement loop. |
| `tackle-judge --bench my ...` | Grade the outputs selection chose (`--bases` for the base runs). |
| `tackle-report --bench my ...` | Print the summary. |
| `tackle-export --bench my ... --out DIR` | Write the adopted harness for use elsewhere. |
| `scripts/run_my_agent.sh` | All of the above in order. |
| `tackle-demo` | The offline demonstration. |

Every command takes `--help`.

## Troubleshooting

| Message | Fix |
|---|---|
| `Setup incomplete` | Read the listed issues. Usually `tackle-setup my` has not run or a model is not set. |
| `No tasks found` | Add `my_agent/tasks/<area>/<task>/TASK.md`, or point `TACKLE_AGENT_DIR` at your folder. |
| `... must describe the WORK, not its measurement` | Remove words like "score" or "rubric" from `work` and `[guidance]` in `agent.toml`. |
| `rubric.md grading needs a provider/model judge` | Set `TACKLE_JUDGE_MODEL` or `TACKLE_IMPROVER_MODEL` to a `provider/model` ID. |
| `This run directory belongs to different models or tasks` | You changed a model or the task list. Set a new `TACKLE_RUNS_DIR` for the new experiment. |
| `check.py failed for ...` | Run the grader by hand: `python check.py <output dir> <task folder>`. |
| `No adopted harness under ...` | Run a sweep first, with the same `--k`, `--seed`, `--mode` and `--substrate` as the export. |
| `bundled runner assets differ` | A file in `third_party/` changed. Restore it, or run `python scripts/check_provenance.py --update` if the change is intended. |
| Score stays the same as base | Tasks may be too easy or graders too coarse. Add harder tasks and more specific criteria. |

## Safety

- The agent runs shell commands as your user, in a temporary workspace. OpenCode's
  permission settings keep its file tools inside that workspace and `/tmp`, but shell
  commands and network access are not sandboxed. Run Tackle on a machine or container where
  that is acceptable.
- Do not put passwords, keys or personal data in task files: the agent, the improver and
  the model providers all read them.
- Keep keys in `.env`, which is ignored by git. Tackle removes known secrets from the
  environment it gives the agent, except the provider key the model needs.
- Review an exported harness before you use it. It is model-written text and scripts.

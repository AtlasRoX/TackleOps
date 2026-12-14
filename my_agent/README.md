# Your agent

This folder describes the agent you want. Tackle runs it on your tasks, lets an improver
rewrite its harness (instructions, skills, sub-agents, scripts), keeps the versions that do
the work better, and exports the result for your own projects.

## Layout

```
my_agent/
  agent.toml                        what the agent does
  base/                             optional starting harness (default: stock OpenCode)
  tasks/<area>/<task>/TASK.md       the request, exactly as the agent receives it
  tasks/<area>/<task>/<files>       inputs the agent may read
  tasks/<area>/<task>/check.py      optional: grades the output with code
  tasks/<area>/<task>/rubric.md     optional: criteria a model judge checks
  tasks/<area>/<task>/expected/     optional: reference data for check.py
```

The agent and the improver never see `check.py`, `rubric.md` or `expected/`. They are used
only to measure the result after the fact.

Tasks run in name order within an area, and what the improver learns on one task carries
to the next task in the same area. Prefix task folders with numbers (`01-…`, `02-…`) to set
the order. Use several tasks per area: a single task teaches nothing to carry forward.

## Writing tasks

- Write `TASK.md` as you would brief a colleague. Name the files you want back; the agent
  saves them in its output folder.
- Use real examples of your work. Tasks the agent can already do perfectly teach nothing.

## Grading

Give each task a `check.py`, a `rubric.md`, or both. Each criterion is one point.

`check.py` runs as `python check.py <output dir> <task folder>` and prints, as the last thing
on stdout, either:

```json
{"criteria": [{"criterion": "totals are correct", "pass": true}, ...]}
```

or `{"passed": 3, "total": 4}`. A non-zero exit means "could not grade", not zero.

`rubric.md` holds one criterion per list item (`- `, `* ` or `1. `). Other lines are notes.
A model judge checks each one. The judge is `TACKLE_JUDGE_MODEL` if it is a
`provider/model` ID, otherwise the improver model.

## Run

From the repository root:

```
tackle-setup my                    # once: installs the OpenCode executor
scripts/run_my_agent.sh --k 1      # improve, measure, and export to exported-agent/
```

`--k` sets the effort per task: 4k agent runs and 3k improver sessions. Start with
`--k 1` and a few tasks; every run calls your models and costs money.

Use another folder with `TACKLE_AGENT_DIR=/path/to/agent`.

The full walkthrough is in [docs/GUIDE.md](../docs/GUIDE.md).

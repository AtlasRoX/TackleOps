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

"""Export an adopted harness as files you can drop into your own project.

Picks the experience-library entry a sweep adopted most recently (or the one --task names)
and renders it the way the executor loads it:

  OpenCode (--substrate oc): AGENTS.md, .opencode/skills/, .opencode/agent/, scripts/
  Codex    (--substrate cx): AGENTS.md and .codex/ (or .agents/) entries

    tackle-export --bench my --k 1 --mode parallel --out ./my-agent

A run resolved at its human governance checkpoint exports instead as a frozen single-call
production bundle, `<out>/exported_harness/`:

    tackle-export --checkpoint runs/.../governance/seq1/checkpoint.json --out ./prod
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from ..benchmarks import jobbench as JB
from ..core import governance as GOV
from ..core import library as LIB
from ..core import tree as HT
from . import _common as C


def adopted_entries(root: Path, domain: str | None) -> list[Path]:
    """Library entries under one mode's root, oldest first by when they were adopted."""
    domains = [root / LIB.domain_dir(domain)] if domain else sorted(root.glob("*"))
    found = [
        entry
        for d in domains
        for entry in (d / "harnesses").glob("*")
        if (entry / "harness").is_dir() and (entry / "EXPERIENCE.md").is_file()
    ]
    return sorted(found, key=lambda e: (e / "EXPERIENCE.md").stat().st_mtime)


def render(adapter, harness: Path, out: Path, domain: str) -> list[str]:
    """Write the executor-ready form of `harness` into `out`; returns the top-level names."""
    install = adapter.substrate.materialise(harness, adapter.spec, {})
    try:
        out.mkdir(parents=True, exist_ok=True)
        if adapter.substrate.name == "oc":
            rendered = Path(tempfile.mkdtemp(prefix="tackle-export-")) / "render"
            JB.render_opencode_tree(install.staging_dir, rendered, JB._render_ctx(domain))
            src = rendered
        else:
            rendered = None
            src = install.staging_dir
        names = []
        for item in sorted(src.iterdir()):
            target = out / item.name
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            shutil.move(str(item), str(target))
            names.append(item.name)
        if rendered is not None:
            shutil.rmtree(rendered.parent, ignore_errors=True)
        return names
    finally:
        shutil.rmtree(install.staging_dir, ignore_errors=True)


BUNDLE_DIR = "exported_harness"
BUNDLE_FILES = ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md", "scripts/check.py")
_CORE = Path(__file__).resolve().parents[1] / "core"


def export_governed(checkpoint: Path | str, out: Path | str) -> Path:
    """Write `<out>/exported_harness/` from a RESOLVED checkpoint's governed harness.

    Carries only founder-approved content: the always-on files and scripts/check.py from
    governed_harness/, run_single_call.py (one NIM call + local checks), the bundled PII
    scrubber, and manifest.json. Raises GovernanceError while the checkpoint is pending.
    """
    cp = Path(checkpoint)
    tree = GOV.governed_tree(cp)
    record = GOV.load_checkpoint(cp)
    dest = Path(out) / BUNDLE_DIR
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    written = []
    for rel in BUNDLE_FILES:
        if rel in tree:
            t = dest / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_text(tree[rel], encoding="utf-8")
            written.append(rel)
    shutil.copy(Path(__file__).with_name("single_call_runner.py"), dest / "run_single_call.py")
    shutil.copy(_CORE / "pii.py", dest / "pii.py")
    manifest = {
        "task_id": record["task_id"],
        "checkpoint": str(cp),
        "governed_fingerprint": record.get("governed_fingerprint"),
        "resolved_at": record.get("resolved_at"),
        "reviewer": record.get("reviewer"),
        "decisions": {d["id"]: d["decision"] for d in record["proposed_diffs"]},
        "files": written,
        "runner": "run_single_call.py",
        "api_calls_per_input": 1,
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return dest


def _main_governed(argv) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=C.HelpFormatter)
    p.add_argument("--checkpoint", type=Path, required=True, help="a resolved checkpoint.json")
    p.add_argument("--out", type=Path, required=True, help="directory to write into")
    args = p.parse_args(argv)
    try:
        dest = export_governed(args.checkpoint, args.out)
    except (GOV.GovernanceError, OSError, ValueError, KeyError) as exc:
        print(f"Cannot export {args.checkpoint}: {exc}", file=sys.stderr)
        return 1
    print(f"Exported the governed harness to {dest}")
    print(f"Run it: python {dest / 'run_single_call.py'} --task TASK.md <inputs...> --out out/")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if any(a == "--checkpoint" or a.startswith("--checkpoint=") for a in argv):
        return _main_governed(argv)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=C.HelpFormatter)
    C.add_cell_args(p.add_argument_group("cell"))
    C.add_run_identity_args(p.add_argument_group("run identity (names the sweep)"))
    p.add_argument("--domain", help="export from this area/domain only")
    p.add_argument("--task", help="export the harness adopted on this task (<area>/<task>)")
    p.add_argument("--out", type=Path, required=True, help="directory to write into")
    p.add_argument("--list", action="store_true", help="list the adopted harnesses and stop")
    args = p.parse_args(argv)

    if args.bench not in ("my", "jb"):
        p.error("export renders JobBench-style workspaces: use --bench my or --bench jb")
    modes = C.parse_modes(args.modes)
    if len(modes) != 1:
        p.error("--mode names one mode to export from: parallel or sequential")
    adapter = C.make_adapter(args.bench, args.subset, args.substrate)
    root = C.library_root_for(adapter, args.k, seed=args.seed) / modes[0]
    domain = args.domain or (adapter.domain_of(args.task) if args.task else None)
    entries = adopted_entries(root, domain)
    if args.task:
        entries = [e for e in entries if e.name == LIB.slug(args.task)]
    if not entries:
        print(
            f"No adopted harness under {root}"
            + (f" for {args.task or domain}" if (args.task or domain) else "")
            + ". Run a sweep with the same --bench, --substrate, --k, --seed and --mode first.",
            file=sys.stderr,
        )
        return 1
    if args.list:
        for e in entries:
            print(f"{e.parent.parent.name}/{e.name}")
        return 0
    entry = entries[-1]
    harness = entry / "harness"
    if not HT.is_tree(adapter.substrate.surface(), harness):
        print(f"{harness} is not a {adapter.substrate.name} harness tree", file=sys.stderr)
        return 1
    names = render(adapter, harness, args.out, entry.parent.parent.name)
    shutil.copy(entry / "EXPERIENCE.md", args.out / "TACKLE_EXPERIENCE.md")
    print(f"Exported {entry.parent.parent.name}/{entry.name} to {args.out}: {', '.join(names)}")
    print("Copy these into your project's root; TACKLE_EXPERIENCE.md says why it was adopted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

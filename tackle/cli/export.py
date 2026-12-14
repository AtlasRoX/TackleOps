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
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

from ..benchmarks import jobbench as JB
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


def main(argv=None) -> int:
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

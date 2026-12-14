# Bundled third-party code

This package contains the derived benchmark runners, compatibility patches, and
upstream license notices distributed with Tackle. It is not part of
the Python wheel: run setup from a source checkout, or point TACKLE_HOME at one.

| Directory | Source |
|---|---|
| `jb_runner/` | Job-Bench/job-bench-eval |
| `lab_runner/` | harveyai/harvey-labs |
| `wb_runner/` | Tencent/workbuddy-bench |
| `patches/` | Compatibility changes applied to the pinned upstream repositories |
| `licenses/` | License copies covering those patches |

Each runner retains its `LICENSE` and `PROVENANCE.md`. Research logic belongs in
`tackle/core/`; benchmark interfaces belong in `tackle/benchmarks/`.
Setup downloads upstream checkouts and data into the invocation's `dependencies/`
directory. Those downloads are excluded from version control.

The repository's `dependencies/ASSETS.json` records bundled asset hashes.
Run `python scripts/check_provenance.py` after changing these files.

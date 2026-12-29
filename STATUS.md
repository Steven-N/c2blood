# c2blood 0.1.0-rc.2

**Isolation is permanent.** Resume in this independent sibling only. The one permitted export is complete. Do not visit or run any command against Vampire Tap, its caches or another project. Use only the ignored copy in `.local/stage/export`. Never run copied scripts. All temp files, logs, caches, builds and downloads stay under `.local` here. No global installs, publishing or remotes.

Goal: an MIT-licensed, tested standalone C-to-Blood compiler, five reusable upstream library packages, a four-package composed application, and a reproducible v0.1 release candidate. See [REPORT.md](REPORT.md) for the milestone ledger, measured evidence and release procedure, [PROVENANCE.md](PROVENANCE.md) for licensing and provenance, and [docs/checkpoints.md](docs/checkpoints.md) for the chronological record.

## Current state

- **v0.1.0-rc.1 (`f71ad7c`):** All six milestones passed and rehearsed offline (`dist/c2blood-0.1.0-rc.1.tar.gz`).
- **v0.1.0-rc.2:** Relicensed `c2blood` to MIT ([LICENSE](LICENSE), `notices/MIT.txt`, automatic `notices/BSD-3-Clause-UCB.txt` for `sort`/`scan`); inlined private C constants, static global addresses, and static callback slots (`1,336` → `540` catalog `const`s); wired generalized C ABI layout constant generation (`"layouts"` in `recipe.json` -> `<ns>.code.layout`) and eliminated hardcoded struct sizes, field offsets, and enum constants across `lz4`, `qoi`, `cjson`, and `atlas` wrappers; added layout ABI test (8 ABI tests) and negative layout CLI checks (83 negative checks); added Linux `ldd`/`/usr/bin/time -v`/typed `renameat2` paths in driver tools (untested on Linux). Full CI and build profile refreshed.
- **Blockers:** None. Linux host testing remains unexecuted on this macOS host.

# c2blood 0.1.0-rc.1

**Isolation is permanent.** Resume in this independent sibling only. The one permitted export is complete. Do not visit or run any command against Vampire Tap, its caches or another project. Use only the ignored copy in `.local/stage/export`. Never run copied scripts. All temp files, logs, caches, builds and downloads stay under `.local` here. No global installs, publishing or remotes.

Goal: a tested standalone C-to-Blood compiler, five reusable upstream library packages, a four-package composed application, and a private, reproducible v0.1 release candidate. See [REPORT.md](REPORT.md) for the milestone ledger, measured evidence and release procedure, [docs/checkpoints.md](docs/checkpoints.md) for the chronological record, and [evidence/snapshot.json](evidence/snapshot.json) for source provenance.

## Current state

- **Milestones 1–5:** Complete and verified (`answer`, `lz4` blocks+frames, `qoi`, `cjson`, `lua`, `atlas`, four-package `job`, frozen fifth-port `stb_rect_pack` with zero patches or compiler edits).
- **Milestone 6:** Compiler conformance (20 standalone, 201/220 public `c-testsuite`, 2,048 generated programs × 3 salts = 6,144 comparisons, 7 ABI, 8 compiler unit tests), strict CLI failures (81 negative checks + recovery/patch/wildcard checks), robustness (27,372 primary + 17,667 alternate-release = 45,039 differential cases, 0 mismatches; 16,384-cycle five-library stress test), performance optimizations (parallel largest-first translation, non-escaping 4-byte record promotion, rejected 4-byte copy shortcut), maintainer review ([docs/review.md](docs/review.md)), post-review initializer fixes (`truth.c`, `lifetime.c`), and trap-UBSan native oracle verification all complete.
- **Release finalization:** `REPORT.md`, `PROVENANCE.md`, `docs/troubleshooting.md`, and final `evidence/full.json` prepared for clean commit, final `./ci full` verification, clean-room offline archive rehearsal via `python3 -B tools/release.py --rehearse`, and local candidate tag `v0.1.0-rc.1`.
- **Blockers:** None. Distribution licensing review remains flagged for the owner before any external publication.

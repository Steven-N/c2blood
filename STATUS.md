# c2blood 0.1.0-rc.2

**Isolation is permanent.** Resume in this independent sibling only. The one permitted export is complete. Do not visit or run any command against Vampire Tap, its caches or another project. Use only the ignored copy in `.local/stage/export`. Never run copied scripts. All temp files, logs, caches, builds and downloads stay under `.local` here. No global installs, publishing or remotes.

Goal: an MIT-licensed, tested standalone C-to-Blood compiler, five reusable upstream library packages, a four-package composed application, and a reproducible v0.1 release candidate. See [REPORT.md](REPORT.md) for the milestone ledger, measured evidence and release procedure, [PROVENANCE.md](PROVENANCE.md) for licensing and provenance, and [docs/checkpoints.md](docs/checkpoints.md) for the chronological record.

## Current state

- **v0.1.0-rc.1 (`f71ad7c`):** All six milestones passed and rehearsed offline (`dist/c2blood-0.1.0-rc.1.tar.gz`).
- **v0.1.0-rc.2 (`8a099b4`):** Relicensed to MIT, inlined private constants, added C ABI layout generation, passed full rehearsal, pushed to `origin`.
- **External adoption & CI (`003cfe3`):** Added `c2blood init`, external recipe paths (with sibling `sources.lock.json`), `--dest PATH` builds with cross-filesystem atomic swap, complete Linux tool portability (`tools/harness.py`, `tools/common.py`, `tools/standalone.py`, `tools/conformance.py`, `tools/negative.py`, `tools/rehearse.py`), and `.github/workflows/ci.yml` (`macos-15` + `ubuntu-latest` with SHA-256-pinned Blood 0.0.24).
- **Native Blood CLI & stdlib refactor:** Replaced the Python CLI driver with a zero-dependency Blood CLI in `compiler/src/` (`cli.blood`, `driver.blood`, `recipe.blood`, `env.blood`, `json.blood`, `tar.blood`, `cli_tests.blood`) using Blood `std` (`@derive(cli.Command)`, `@derive(cli.Value)`, `std.json`, `std.crypto.sha256` + `std.enc.hex_32`, `std.path`, `std.url.parse`, `std.bytes`, `std.sys.Fs.write_atomic`/`with_lock`/`temp_seed`, `std.sys.which`, `std.compress.gzip`). Passed `19/19` compiler/CLI tests (0 lint warnings in the CLI files), `91` negative checks, `14+7` release self-tests, and `./ci full`.
- **Blockers:** None.

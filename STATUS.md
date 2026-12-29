# c2blood 0.1.0-rc.1

**Isolation is permanent.** Resume in this independent sibling only. The one permitted export is complete. Do not visit or run any command against Vampire Tap, its caches or another project. Use only the ignored copy in .local/stage/export. Never run copied scripts. All temp files, logs, caches, builds and downloads stay under .local here. No global installs, publishing or remotes. Recheck the physical directory, local Git state and any running command before resuming.

Goal is a tested standalone compiler, five reusable packages and a private, reproducible RC. See [checkpoints](docs/checkpoints.md) for paths, original trials, milestones 1–5 and early M6 work. Source revision and import mapping are in [snapshot.json](evidence/snapshot.json).

- 06:18 UTC. M6 strictness, independent oracles and robustness verified. `./c2blood build answer lz4 qoi cjson lua atlas && ./ci full` passed (.local/logs/full6e). See [full.json](evidence/full.json). Prior combined version comparisons are superseded by runs checking all three version strings. Source notices and provenance are documented.
- 06:35 UTC. Addressed the [maintainer review](docs/review.md) and passed the same rebuild and full suite (.local/logs/full6f), catalog check and 29 tests, archive scanner and publication self-tests. Recorded final paired QOI and Lua build measurements. All 70 imported file records were checked against the private export. No external blockers.
- Next finish the release documentation and audit, rerun the final CI, then execute `python3 -B tools/release.py --rehearse` from the clean committed candidate. Only a successful offline rehearsal and digest check authorize a local candidate tag. Never hand-edit generated code.

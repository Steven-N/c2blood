# c2blood Agent Guide

Follow this checklist for every change in this repository so GitHub Actions stays green and never wastes runner minutes on broken pushes.

## Toolchain and Generated Artifacts

- Pin Blood `0.0.26` when building, testing, or refreshing catalog provenance:
  ```sh
  export C2BLOOD_BLOOD="${C2BLOOD_BLOOD:-$HOME/.blood/toolchains/v0.0.26/blood}"
  export C2BLOOD_CLANG="${C2BLOOD_CLANG:-/usr/bin/clang}"
  ```
- After editing files in `runtime/`, `include/`, `notices/`, `tools/wrappers/`, or `tests/harness/`: run `./dev bundle-assets` so `compiler/src/assets_*.blood` and `compiler/src/oracle_assets.blood` match on-disk files.
- After editing `compiler/src/*.blood`: remove `.local/bin/c2blood` so the next build recompiles it, then refresh catalog provenance with:
  ```sh
  ./c2blood build answer atlas cjson lua lz4 qoi sqlite sqlite_fs
  ```
- Keep tracked files free of host-specific absolute paths and library-specific compiler branches; `tools/release.py --self-test` and `tools/audit_genericity.py` enforce both.
- When adding a new top-level file, add it to `TOP` in `tools/release.py`.

## Pre-Push Verification Gates

Run every applicable gate locally and confirm exit code `0` before pushing to `origin/main`:

1. **Compiler check, lint, genericity, and unit tests** (every change):
   ```sh
   (cd compiler && "$C2BLOOD_BLOOD" check --all-errors && "$C2BLOOD_BLOOD" lint && "$C2BLOOD_BLOOD" test .)
   python3 -B tools/audit_genericity.py
   python3 -B tools/release.py --self-test
   ```
2. **Core CI suites** (every code or recipe change):
   ```sh
   ./ci smoke
   ./ci negative
   ```
3. **Newer-Clang AST and Linux verification** (required whenever touching `compiler/src/tree.blood`, `expr.blood`, `stmt.blood`, `unit.blood`, `frontend.blood`, `driver.blood`, `env.blood`, or `runtime/`):
   ```sh
   python3 -B tools/ci_local.py clang-latest
   python3 -B tools/ci_local.py linux --suite smoke
   ```
4. **Release rehearsal** (required before pushing CLI, asset, workflow, or packaging changes):
   ```sh
   python3 -B tools/ci_local.py release
   ```
5. **Sanitizers and SQLite suites** (required whenever touching `runtime/`, `recipes/sqlite*`, or `tools/check_*.py`):
   ```sh
   python3 -B tools/ci_local.py sanitizers
   ```

## Running CI Jobs Standalone

- Locally via `tools/ci_local.py`: `verify [--suite smoke|full]`, `sanitizers`, `release`, `linux [--suite smoke|full] [--arch auto|arm64|x86_64]`, `clang-latest`.
- On GitHub Actions without running the full matrix: trigger `.github/workflows/ci.yml` via `workflow_dispatch` and select a single `job` (`verify` or `slt-and-sanitizers`), `platform` (`linux-x86_64`, `linux-arm64`, `macos-arm64`), and `suite` (`smoke` or `full`), or trigger `.github/workflows/release.yml` with `dry_run: true` and a single `target`.

## Reference Pointers

- Frozen `v1.0` support contract, capabilities, and fault codes: `docs/compatibility.md`.
- Recipe schema, porting workflow, and oracle authoring: `docs/porting.md`.
- CI and release job definitions: `.github/workflows/ci.yml` and `.github/workflows/release.yml`.

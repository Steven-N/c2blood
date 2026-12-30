# c2blood Agent Guide

Follow this checklist before every push so GitHub Actions stays green and never burns runner minutes on broken pushes.

## Toolchain and Generated Artifacts

- Pin Blood `0.0.28` when building, testing, or refreshing catalog provenance:
  ```sh
  export C2BLOOD_BLOOD="${C2BLOOD_BLOOD:-$HOME/.blood/toolchains/v0.0.28/blood}"
  export C2BLOOD_CLANG="${C2BLOOD_CLANG:-/usr/bin/clang}"
  ```
- After editing files in `runtime/`, `include/`, `notices/`, `tools/wrappers/`, or `tests/harness/`: run `./dev bundle-assets` so `compiler/src/assets_*.blood` and `compiler/src/oracle_assets.blood` match on-disk files.
- After editing `compiler/src/*.blood`: remove `.local/bin/c2blood` so the next build recompiles it, then refresh catalog provenance with:
  ```sh
  ./c2blood build answer atlas cjson lua lz4 qoi sqlite sqlite_fs
  ```
- Keep tracked files free of host-specific absolute paths and library-specific compiler branches; `tools/release.py --self-test` and `tools/audit_genericity.py` enforce both.
- **Fix `c2blood` generically—never spot-patch ported examples:** Every bug fix, compatibility improvement, and performance optimization must live in `c2blood` itself (`compiler/`, `runtime/`, `include/`, or starter scaffolding) so **any** C library translated by any user gets it automatically. Never work around a compiler/runtime limitation or performance bottleneck by hand-patching `catalog/packages/*`, `catalog/examples/*`, or `recipes/*` (those are verification testbeds, not places to hide fixes).
- When adding a new top-level file, add it to `TOP` in `tools/release.py`.

## Pre-Push Verification Gates

Match the exact suite GitHub Actions will run on the target branch before pushing—pushes to `main` run `./ci full` and `slt-and-sanitizers` across macOS and Linux, so never rely on `smoke` alone for code changes pushed to `main`.

1. **Compiler check, lint, genericity, and unit tests** (every change):
   ```sh
   (cd compiler && "$C2BLOOD_BLOOD" check --all-errors && "$C2BLOOD_BLOOD" lint && "$C2BLOOD_BLOOD" test .)
   python3 -B tools/audit_genericity.py
   python3 -B tools/release.py --self-test
   ```
2. **Full local `verify` job** (required before pushing any change under `compiler/`, `runtime/`, `tools/`, `ci`, `include/`, or `recipes/` to `main`):
   ```sh
   python3 -B tools/ci_local.py verify --suite full
   ```
   *(For docs-only edits, `python3 -B tools/release.py --self-test` and `python3 -B tools/audit_genericity.py` suffice; for PR branches that only trigger `smoke`, `verify --suite smoke` matches PR CI.)*
3. **Full `slt-and-sanitizers` job** (required before pushing changes under `compiler/`, `runtime/`, `recipes/`, or `tools/check_*.py` to `main`):
   ```sh
   python3 -B tools/ci_local.py sanitizers
   ```
4. **Newer-Clang AST and Linux Docker verification** (required before pushing changes under `compiler/`, `runtime/`, `tools/`, `include/`, or `ci`):
   ```sh
   python3 -B tools/ci_local.py clang-latest
   python3 -B tools/ci_local.py linux --suite full --job all
   ```
5. **Release rehearsal** (required before pushing CLI, asset, workflow, or packaging changes):
   ```sh
   python3 -B tools/ci_local.py release
   ```

Confirm exit code `0` on every applicable gate before running `git push`.

## Running CI Jobs Standalone

- Locally via `tools/ci_local.py` (zero GitHub Actions cost): `verify [--suite smoke|full]`, `sanitizers`, `release`, `linux [--suite smoke|full] [--job verify|sanitizers|all] [--arch auto|arm64|x86_64]`, `clang-latest`.
- On GitHub Actions without running the full matrix: trigger `.github/workflows/ci.yml` via `workflow_dispatch` and select a single `job` (`verify` or `slt-and-sanitizers`), `platform` (`linux-x86_64`, `linux-arm64`, `macos-arm64`), and `suite` (`smoke` or `full`), or trigger `.github/workflows/release.yml` with `dry_run: true` and a single `target`.

## Reference Pointers

- Frozen `v1.0` support contract, capabilities, and fault codes: `docs/compatibility.md`.
- Recipe schema, porting workflow, and oracle authoring: `docs/porting.md`.
- CI and release job definitions: `.github/workflows/ci.yml` and `.github/workflows/release.yml`.

# c2blood

Compile C11 and GNU11 libraries into pure [Blood](https://github.com/anomalyco/blood) packages—with no foreign function interface (FFI), no `unsafe` code, and no C libraries to link or ship.

## What `c2blood` does

`c2blood` translates real C source files into self-contained Blood packages that you import and call like any normal Blood dependency. Every translated package runs inside Blood's safe memory model and permission system: pure C libraries need zero OS permissions (`caps: []`), while libraries that read files, use the network, or run commands request only the exact Blood capabilities they need.

From calling Blood code, a translated C library behaves like a normal module returning owned values and typed errors (from [catalog/examples/image/main.blood](catalog/examples/image/main.blood)):

```blood
let image = qoi.encode(desc, rgb)?
let compressed = lz4.compress(image)?
let restored = lz4.decompress(compressed, image.len())?
let decoded = qoi.decode(restored)?
```

Several real-world C libraries are already ported and verified in [catalog/packages](catalog/packages) as working examples and regression tests:

| Package | Upstream C Library | What It Provides |
| --- | --- | --- |
| [lz4](catalog/packages/lz4) | LZ4 1.10.0 (4 files) | Raw block and checksummed streaming compression |
| [qoi](catalog/packages/qoi) | QOI (`ffb2d2c`) | Lossless RGB/RGBA image encoding and decoding |
| [cjson](catalog/packages/cjson) | cJSON 1.7.19 | JSON parser and serializer |
| [lua](catalog/packages/lua) | Lua 5.5.1 (20 files) | Embedded Lua VM, coroutines, and pure Blood callbacks |
| [atlas](catalog/packages/atlas) | `stb_rect_pack` 1.02 | 2D rectangle packing |
| [sqlite](catalog/packages/sqlite) | SQLite 3.55.0 (276K lines) | Zero-permission (`caps: []`) in-memory SQL engine (FTS5, R-Tree, JSON, windows) |
| [sqlite_fs](catalog/packages/sqlite_fs) | SQLite 3.55.0 (276K lines) | Disk-backed SQL engine with real `.db` files and crash recovery (`caps: [.Clock, .Fs, .Random]`) |

## How to use it

**Requirements:** [Blood](https://github.com/anomalyco/blood) `0.0.26`, Clang (tested with Apple Clang 17 on macOS arm64 and Linux x86_64/arm64), and `otool` (macOS) or `ldd` (Linux). Standard-library Python 3.9+ is only needed for build-capture wrappers (`c2blood-cc`, `c2blood-ar`) and native C comparison tests.

### 1. Install `c2blood`

Install a prebuilt standalone binary (macOS arm64, Linux x86_64, Linux arm64 — verifies `SHA256SUMS` and installs `c2blood`, `c2blood-cc`, and `c2blood-ar` into `~/.local/bin`; pass `--from-dir DIR` for offline installs):

```sh
curl -fsSL https://raw.githubusercontent.com/Steven-N/c2blood/main/install.sh | sh
```

Or build and install from a cloned checkout with `./dev install` (use `--dir DIR` to choose another destination).

### 2. Follow the linear porting workflow

Every end-user `c2blood` command runs in order from setup through testing (every subcommand also supports `--json` for machine-readable output):

1. **`c2blood doctor`** — confirm `blood 0.0.26`, `clang`, and bundled assets are ready.
2. **`c2blood import`** *(existing C project)* **or `c2blood init <name>`** *(new small test)* — create a `recipe.json` describing which C files and flags to translate.
3. **`c2blood fetch`** *(only if your recipe downloads a remote archive)* — download and SHA-256-verify pinned upstream tarballs.
4. **`c2blood analyze <recipe>`** — dry-run check before writing files; flags unresolved symbols and suggests which runtime modules (`text`, `math`, `os_fs`, etc.) to enable.
5. **`c2blood build <recipe> --dest <pkg>`** — translate the C files and atomically update `<pkg>/generated/` without touching your handwritten Blood files.
6. **`c2blood scaffold <recipe> --dest <pkg>`** *(once, optional)* — generate a starter Blood wrapper (`api.scaffold.blood`) from the exported C functions.
7. **`c2blood verify`** / **`c2blood test`** — check that `generated/` is up to date, run `blood test`, and run native C comparison tests if configured.

### Example: importing an existing C library

`c2blood-cc` and `c2blood-ar` are thin wrappers around `clang` and `ar`. When `C2BLOOD_CAPTURE_DIR` is set, they run the real build untouched while recording every source file, header directory, flag, and generated file so `c2blood import` can generate an exact recipe automatically:

```sh
c2blood doctor
C2BLOOD_CAPTURE_DIR=./cap CC=c2blood-cc AR=c2blood-ar make
c2blood import --capture ./cap --name mylib --target libmylib.a --dest ./packages/mylib
c2blood analyze ./ports/mylib --suggest
c2blood build ./ports/mylib --dest ./packages/mylib
c2blood scaffold ./ports/mylib --dest ./packages/mylib
c2blood test ./ports/mylib --dest ./packages/mylib
```

You can also pass an existing `compile_commands.json` directly (`c2blood import build/compile_commands.json --name mylib --dest ./packages/mylib`). `import` is strict by default so flags or generated headers never silently change C behavior; pass `--allow-unverified` during exploratory ports to inspect differences without blocking.

### Using a generated package in Blood

Add the built package directory as a path dependency in your `package.blood` (keeping `generated/`, your wrapper files, and `notices/` together):

```blood
Package {
    name: "image"
    entry: "image.main"
    caps: [.Stdio]
    deps: [
        Dep { name: "qoi", source: .Path { path: "../../packages/qoi" }, caps: [] }
        Dep { name: "lz4", source: .Path { path: "../../packages/lz4" }, caps: [] }
    ]
}
```

A recipe is a small `recipe.json` file (see [recipes/qoi/recipe.json](recipes/qoi/recipe.json) or [docs/porting.md](docs/porting.md) for all `schema: 1` and `schema: 2` options). Shell completions are available via `c2blood --completions bash|zsh|fish`.

## How it works

The CLI, C-to-Blood compiler ([compiler/](compiler)), and modular C runtime ([runtime/](runtime)) are all written in Blood.

When building a recipe, `c2blood` stages the C files and runs Clang against freestanding [include/](include) headers under one consistent 32-bit little-endian target layout (32-bit `int`, `long`, and pointers; 64-bit `long long`; 8-byte IEEE-754 `long double`). Clang is used only to parse C into a syntax tree—it never emits machine code or WebAssembly. Each C file lowers to readable Blood source with incremental per-file caching, and the linker resolves strong and weak symbols, aliases, priority-ordered startup/shutdown functions, and cross-file C type checks before checking the result with `blood` and atomically swapping `generated/` into place.

At runtime, each translated C instance lives inside its own flat byte-array memory space with a shadow stack (8 MiB default, configurable via `stack_size`), heap allocator, always-on WebAssembly-style calling-shape checks on indirect function pointers, and 21 opt-in runtime modules. Pure libraries run with zero OS permissions (`caps: []`), while opt-in OS modules map C calls directly onto Blood `0.0.26`'s capability-checked `std.sys` services (clock, randomness, environment, filesystem, networking, stdio, and basic process execution).

For safety and debugging, opt-in `debug_safety`, `alloc_canary`, and `alloc_quarantine` trap null-page writes, writes to `const` read-only data, heap buffer overruns, and use-after-free bugs with structured fault codes (`Context.fault()`). Open OS file descriptors and sockets are stored strictly in protected host-side tables (`HostResources`), so buggy C code inside guest memory cannot forge or leak system handles.

## How to develop on it

Repository-only demos, benchmarks, catalog maintenance, and asset bundling live in `./dev` (kept separate from the end-user `c2blood` CLI) and `./ci`:

```sh
./dev demo                                # single-library LZ4 compression example
./dev job                                 # 4-library example (cJSON + Lua + QOI + LZ4)
./dev consumer sql sqlite                 # run a catalog example in an isolated workspace
./dev update lz4 lz4-1.9.4 --full         # trial an upstream version change safely
./dev bench blocks                        # native C vs. translated Blood benchmarks
./dev bundle-assets                       # refresh embedded compiler/src/assets_*.blood files
./dev install                             # build and install standalone c2blood from checkout
```

Run the test and verification suites from the repository root:

```sh
./ci smoke                                # compiler tests, ABI checks, catalog builds, and examples
./ci negative                             # strict error-handling and security-boundary tests
./ci sanitized                            # native ASan/UBSan C comparison tests across all catalog libraries
./ci full                                 # adds conformance suite (2,048 generated + 201 public C), stress, upgrades
./ci slt                                  # pinned 113,008-query SQLite sqllogictest suite (5.9M result cells)
python3 -B tools/check_musl.py            # native ASan/UBSan comparison for vendored fnmatch & getopt
python3 -B tools/audit_genericity.py      # verify zero library-specific compiler/runtime branches
python3 -B tools/release.py --rehearse    # 4-gate offline install.sh rehearsal and parity check
```

If a differential comparison ever fails, the test runner shrinks the failure down to a minimal bundle you can replay with `python3 -B tools/repro.py <bundle>`. Declarative test harnesses (`oracle.json`) are validated and generated by `python3 -B tools/oracle_gen.py`.

**Observed performance** (Apple Silicon, native `clang -O3` vs. translated `blood --opt 3`, full tables in [REPORT.md](REPORT.md)): SQLite 3.55.0 compute suite runs in 61.7 ms vs. 35.4 ms native (1.74×, and 1.39× across 113,008 `sqllogictest` queries); LZ4 guest-buffer throughput ranges from 0.51× to 1.54× of native depending on compressibility; the 4-library `job` pipeline runs in 0.78 ms steady-state at 6.4 MiB peak RSS; and rebuilding 21-file Lua after a 1-file edit takes 0.61 s with caching enabled.

## What `c2blood` v1.0 can and cannot do

The frozen `v1.0` contract is summarized below and documented in full in [docs/compatibility.md](docs/compatibility.md). Unsupported features fail closed with explicit error codes instead of silently miscompiling.

| Area | Supported in `v1.0` | Not Supported in `v1.0` |
| --- | --- | --- |
| C language & linking | C99/C11/C17 and GNU99/GNU11/GNU17; full 8-byte `long double`; weak/strong symbols, aliases, priority constructors/destructors, and cross-file C type checking; WebAssembly-style indirect function-pointer checks; `__attribute__((cleanup))`; full-function `setjmp`/`longjmp`; scoped variable-length arrays and `alloca`; compiler memory barriers (`asm volatile("" ::: "memory")`); single-threaded C11 atomics. | C++, `_Complex`, `__int128`, SIMD vector intrinsics, computed `goto`, `weakref`, hardware-specific inline assembly, multidimensional variable-length arrays, `sigsetjmp`/`siglongjmp`, and ABI-changing compiler flags (`-funsigned-char`, `-fshort-enums`, `-fpack-struct*`). |
| Runtime & OS | 21 modular units: zero-permission core, text/printf, scanf, math, sort, `setjmp`/`exit`, stdio, UTC time, wchar, single-threaded `st_pthread`, static compile-time `dl`, vendored `musl 1.2.6` `fnmatch` and `getopt`, plus capability-gated clock, random, env, filesystem (`flock` + non-blocking open-file byte-range locks), networking, stdio, and basic process (`getpid`, `system`). | Real multi-threaded OS `pthreads` and shared memory (waiting on upstream Blood primitives), writable shared `mmap` (so no multi-process SQLite WAL), `fork`/`exec`/`posix_spawn`, `popen` pipes, live OS signals, loading native `.so`/`.dylib` plugins from disk, and classic POSIX process-scoped `fcntl` locks. |
| Safety & platforms | Null-page and `const` read-only write protection (`debug_safety`), heap overrun canaries (`alloc_canary`), delayed-reuse quarantine (`alloc_quarantine`), structured fault reporting (`Context.fault()`), host-owned file/socket handle isolation (`HostResources`), and macOS arm64 + Linux x86_64/arm64 hosts. | Per-object bounds proofs against hostile C code, 64-bit guest address spaces (each instance has up to ~4 GiB of 32-bit guest memory; use `compact_memory: true` to start at 16 MiB), and Windows host support (deferred post-`v1.0`). |

## Documentation and license

- [docs/porting.md](docs/porting.md) — complete porting walkthrough (`c2blood-cc`/`c2blood-ar`, `import`, `schema: 2` manifests, `oracle.json`, and `tools/repro.py`)
- [docs/compatibility.md](docs/compatibility.md) — frozen `v1.0` compatibility contract, capability matrix, fault codes, and exclusion list
- [docs/production-spec.md](docs/production-spec.md) — canonical engineering specification across milestones `v0.2` through `v1.0` and post-`v1.0` plans
- [docs/upstream-blood-watch.md](docs/upstream-blood-watch.md) — upstream Blood feature requests (shared atomic memory, range locks, SIMD, Blood-Clang)
- [docs/frontend-ir.md](docs/frontend-ir.md) — Clang frontend seam and normalized syntax-tree representation
- [docs/troubleshooting.md](docs/troubleshooting.md) — common error diagnostics and fixes
- [REPORT.md](REPORT.md) — detailed verification ledger, benchmarks, and release procedure
- [PROVENANCE.md](PROVENANCE.md) — source provenance, licensing details, and upstream notices

`c2blood` itself (compiler, runtime, freestanding headers, driver, and fixtures) is [MIT licensed](LICENSE). The optional `sort` and `scan` modules retain their [BSD-3-Clause notice](notices/BSD-3-Clause-UCB.txt), and the optional `fnmatch` and `getopt` modules retain their [musl 1.2.6 notice](notices/musl.txt). Translated upstream C libraries keep their own licenses copied into each package's `generated/` directory.

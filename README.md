# c2blood

Compile C11 and GNU11 libraries into pure [Blood](https://github.com/anomalyco/blood) packages, with no foreign function interface (FFI) and no C libraries to link or ship.

## Try it

The translated catalog packages are already checked in, so the examples build and run offline without downloading any C source:

```sh
./c2blood job
```

This builds [catalog/examples/job](catalog/examples/job/main.blood), combining four translated C libraries in one Blood binary: `cjson` parses a job specification, `lua` runs a script with a pure Blood callback, `qoi` encodes a generated RGBA image, and `lz4` streams it through checksummed frames before decoding and checking every pixel:

```text
320x192 RGBA, Lua seed 131. 245760 bytes -> QOI 92886 -> LZ4 frame 34336. Pixels and metadata verified.
```

For a smaller single-library example (raw LZ4 blocks), run `./c2blood demo`. To build `job` in an isolated temporary workspace, run its tests, and confirm the final binary links only standard OS runtime libraries (`/usr/lib/libSystem.B.dylib` on macOS):

```sh
./c2blood consumer job cjson lua qoi lz4
```

**Requirements:** [Blood](https://github.com/anomalyco/blood) `0.0.26`, Clang (tested with Apple Clang 17.0.0 on macOS arm64; Linux x86_64 and Linux arm64 run in [CI](.github/workflows/ci.yml)), and system `otool` (macOS) or `ldd` (Linux). Python 3.9+ (standard library only) is needed only for build capture wrappers (`c2blood-cc`, `c2blood-ar`), native differential oracle tests, failure-bundle replay (`tools/repro.py`), declarative oracle generation (`tools/oracle_gen.py`), and benchmarks. On first run inside a checkout, `./c2blood` compiles the Blood CLI into `.local/bin/c2blood`. Both checkout and standalone installs find `blood` on `PATH` or `~/.blood/bin` (override with `C2BLOOD_BLOOD` and `C2BLOOD_CLANG`); state defaults to `.local/` in a checkout or `$XDG_CACHE_HOME/c2blood` (`~/.cache/c2blood`) in standalone mode, overridable via `C2BLOOD_STATE`.

## Included packages

Each package in [catalog/packages](catalog/packages) is self-contained with generated Blood code, relocated static data, selected runtime modules, notices, and a handwritten Blood wrapper:

| Package | Upstream | Provides | Example |
| --- | --- | --- | --- |
| [lz4](catalog/packages/lz4) | LZ4 1.10.0 (4 C files, incl. xxHash) | Raw blocks and checksummed streaming frames | [blocks](catalog/examples/blocks), [image](catalog/examples/image) |
| [qoi](catalog/packages/qoi) | QOI (`ffb2d2c`) | Lossless RGB/RGBA image encode and decode | [image](catalog/examples/image) |
| [cjson](catalog/packages/cjson) | cJSON 1.7.19 | Ordered JSON tree parser and serializer | [tree](catalog/examples/tree) |
| [lua](catalog/packages/lua) | Lua 5.5.1 (20 C files + adapter) | Embedded VM, coroutines, and pure Blood callbacks | [script](catalog/examples/script) |
| [atlas](catalog/packages/atlas) | `stb_rect_pack` 1.02 | 2D skyline rectangle packing (`BottomLeft`, `BestFit`) | [sprites](catalog/examples/sprites) |
| [sqlite](catalog/packages/sqlite) | SQLite 3.55.0 (276K-line source + in-memory adapter) | Zero-permission (`caps: []`) in-memory SQL engine (FTS5, R-Tree, math, JSON/JSONB, window functions, `serialize`/`from_bytes`, streaming `Stmt`, memory caps) | [sql](catalog/examples/sql) |
| [sqlite_fs](catalog/packages/sqlite_fs) | SQLite 3.55.0 (276K-line source + disk VFS) | Disk-backed SQL engine with real `.db` files, real system clock/randomness, FTS5/R-Tree/math, streaming `Stmt`, and rollback-journal crash recovery (`caps: [.Clock, .Fs, .Random]`) | [sql_disk](catalog/examples/sql_disk) |

To use a package in your own Blood workspace, copy its directory from [catalog/packages](catalog/packages) (keeping `generated/`, the wrapper files, and notices together) and declare a path dependency in `package.blood`:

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

From calling Blood code, translated libraries behave like normal modules returning owned values and typed errors (from [catalog/examples/image/main.blood](catalog/examples/image/main.blood)):

```blood
let image = qoi.encode(desc, rgb)?
let compressed = lz4.compress(image)?
let restored = lz4.decompress(compressed, image.len())?
let decoded = qoi.decode(restored)?
```

## How `c2blood` v1.0 works

The CLI, C-to-Blood compiler ([compiler/](compiler)), and modular C runtime ([runtime/](runtime)) are all written in Blood.

When building a recipe, `c2blood` stages the listed C files (extracting and SHA-256-verifying upstream `.tar.gz` archives directly in Blood) and invokes Clang against freestanding [include/](include) headers under the frozen **`wasm32-ilp32-ld64-v1`** target profile (`-target wasm32-unknown-unknown -Xclang -mlong-double-64`). That synthetic target provides one predictable 32-bit little-endian layout (32-bit `int`, `long`, and pointers; 64-bit `long long`; full 8-byte IEEE-754 binary64 `long double`) across all POSIX hosts; Clang dumps a JSON abstract syntax tree and never emits WebAssembly.

Each translation unit lowers to readable Blood source (`generated/code_unit_*.blood`) backed by strict **`unit-cache-v2`** incremental caching (including post-staging virtual file system inventories and pruning pass keys). The **`link-v2`** linker resolves strong and weak definitions, function and variable aliases, priority-ordered static constructors and destructors, and cross-file structural C types, packs read-only and writable static data into `generated/image.blood`, emits `<namespace>.code.layout` (and optional `c2gen.macros`) constants, checks the candidate package with `blood`, and atomically swaps `generated/` into place.

Every live guest instance runs inside its own 32-bit flat byte-vector address space (`Cx`) with a configurable shadow stack (8 MiB default via `stack_size` in `recipe.json` `schema: 2`), a segregated-fit (TLSF) and slab heap allocator, package-scoped function-pointer dispatch with always-on WebAssembly-style calling-shape checks, and a curated subset of 21 runtime modules. Pure packages default to zero OS permissions (`caps: []`) and include optional pure modules (`text`, `scan`, `math`, `sort`, `control`, `capture`, `stdio`, `time`, `wchar`, `st_pthread`), a zero-cap static `dl` registry, and qualified `musl 1.2.6` `fnmatch` and `getopt` units. Opt-in OS modules wire standard C calls directly onto Blood `0.0.26`'s capability-checked `std.sys` services (`os_clock`, `os_random`, `os_env`, `os_fs` with POSIX.1-2024 Open File Description `F_OFD_SETLK` byte-range locks, `os_net`, `os_stdio`, and `.Process`-only `os_process`).

For memory and lifecycle safety, `v1.0` provides opt-in `debug_safety` (trapping writes to the null guard page and semantic `const` read-only static data before modifying any byte), `alloc_canary` (authoritative host-side `AllocMeta` tracking with 24-byte redzone and guard trailers), `alloc_quarantine` (host-owned first-in, first-out quarantine delaying freed-memory reuse), structured `FaultInfo` inspection via `Context.fault()` across 13 `FAULT_*` codes (`0..12`), host-controlled terminal state (`Cx.is_terminal()` / `Cx.finalize()`), and host-owned `HostResources` on `Cx` separating per-descriptor slots from shared Open File Descriptions so guest memory corruption cannot forge or leak host OS handles.

## Install and port your own libraries

Install a prebuilt standalone binary (macOS arm64, Linux x86_64, Linux arm64 — verifies `SHA256SUMS` and installs `c2blood`, `c2blood-cc`, and `c2blood-ar` into `~/.local/bin`; pass `--from-dir DIR` for air-gapped installs):

```sh
curl -fsSL https://raw.githubusercontent.com/Steven-N/c2blood/main/install.sh | sh
```

Or build and install from a repository checkout (embeds the split runtime, header, musl, wrapper, and oracle harness assets into one standalone executable; override destination with `--dir DIR`):

```sh
./c2blood install
```

From any Blood workspace, capture an existing C build with `c2blood-cc` and `c2blood-ar`, import it strictly into a `schema: 2` recipe, and build, scaffold, verify, and test the resulting package. Every subcommand accepts `--json` for machine-readable single-line JSON envelopes:

```sh
c2blood doctor --json                                   # verify blood 0.0.26, clang, target profile, and bundled assets
C2BLOOD_CAPTURE_DIR=./cap CC=c2blood-cc AR=c2blood-ar make
c2blood import --capture ./cap --name mylib --target libmylib.a --json
c2blood analyze ./ports/mylib --suggest --json          # classify unresolved symbols and suggest runtime modules
c2blood build ./ports/mylib --dest ./packages/mylib --json
c2blood scaffold ./ports/mylib --dest ./packages/mylib  # generate starter Blood wrapper (api.scaffold.blood)
c2blood verify ./ports/mylib --dest ./packages/mylib
c2blood test ./ports/mylib --dest ./packages/mylib
```

`c2blood import` also accepts a `compile_commands.json` database when a capture session is unavailable, validates target ABI assumptions across every distinct preprocessing context, isolates captured build-generated files under `src/__generated/`, and supports opt-in Clang integer-constant macro recovery (`--macro-recovery explicit --recover NAME,...`). Subsequent `build --dest` runs preserve your handwritten Blood files and atomically swap only `generated/`. Shell completions are available via `c2blood --completions bash|zsh|fish`.

To exercise the local loop inside this repository without network access, run it on [recipes/answer/recipe.json](recipes/answer/recipe.json):

```sh
./c2blood analyze answer   # translate, link, and print symbol and static-data summary
./c2blood build answer     # check a fresh candidate and atomically swap generated/
./c2blood test answer      # verify freshness and run Blood + native differential tests
./c2blood verify answer    # check installed generated/ against a fresh build byte-for-byte
```

A port is driven by a `recipe.json` manifest (`schema: 1` remains supported alongside `schema: 2`). Here is [recipes/qoi/recipe.json](recipes/qoi/recipe.json) in full:

```json
{
  "package": "qoi",
  "namespace": "qoi",
  "source": "qoi-ffb2d2cb74a1de60819b21b939f7209aa53e91c1",
  "files": ["qoi.h", "LICENSE"],
  "notices": ["LICENSE"],
  "defines": {"QOI_NO_STDIO": 1},
  "layouts": ["qoi.h"],
  "units": [{"path": "qoi.h", "flags": ["-std=c99"], "defines": {"QOI_IMPLEMENTATION": 1}}],
  "exports": ["qoi_encode", "qoi_decode"],
  "runtime": ["core"]
}
```

See [docs/porting.md](docs/porting.md) for the complete `v1.0` capture, import, `schema: 2` manifest, `oracle.json`, and `tools/repro.py` debugging guide.

### Upstream catalog and version trials

`fetch` is the only command that touches the network. It downloads missing archives from [sources.lock.json](sources.lock.json) over HTTPS and verifies SHA-256 digests. For offline builds, place each archive at `.local/inputs/<lock-key>.tar.gz` first; existing files are always rehashed.

```sh
./c2blood fetch --all
./c2blood build answer lz4 qoi cjson lua atlas sqlite
./c2blood verify answer lz4 qoi cjson lua atlas sqlite
./c2blood test lz4 qoi sqlite  # pass --full for the larger differential corpus
```

To test a different pinned upstream version in an isolated trial without modifying installed packages:

```sh
./c2blood update lz4 lz4-1.9.4 --full
./c2blood update cjson cjson-1.7.18 --full
```

## Verification and performance

All upstream catalog packages are compared against native Clang (`-O3` and isolated AddressSanitizer and UndefinedBehaviorSanitizer `-O1 -fsanitize=address,undefined` builds) over the little-endian **`C2R2`** binary wire protocol with **0 mismatches**, including **113,008 official `sqllogictest` queries** (5,905,378 typed cells across 28 test suites) for SQLite 3.55.0. Differential failures automatically capture reproducible `c2blood-failure-bundle-v1` bundles with determinism verification and bounded stateful delta debugging (`ddmin`), validated and replayed via `python3 -B tools/repro.py <bundle>`. Declarative `oracle.json` boundary harnesses are validated and generated by `python3 -B tools/oracle_gen.py`. Conformance coverage is gated by a non-shrinking ledger (`tests/corpus_ledger.json`), compiler and runtime genericity is verified by `python3 -B tools/audit_genericity.py`, and offline standalone installation parity is rehearsed by `python3 -B tools/release.py --rehearse`.

Measured on Apple Silicon (macOS 15.4.1, native `clang -O3` vs `blood --opt 3`, medians of 7–9 trials):

| Benchmark | Native (`clang -O3`) | Translated (`blood --opt 3`) | Notes |
| --- | --- | --- | --- |
| LZ4 `pattern64k` (enc / dec) | 17,836 / 20,299 MiB/s | 15,184 / 31,139 MiB/s | Guest buffers (public API: 12,111 / 24,075) |
| LZ4 `records64k` (enc / dec) | 2,273 / 8,749 MiB/s | 1,518 / 8,061 MiB/s | Guest buffers (public API: 1,502 / 7,335) |
| LZ4 `random64k` (enc / dec) | 34,009 / 61,381 MiB/s | 18,364 / 94,395 MiB/s | Guest buffers (public API: 11,295 / 16,966) |
| LZ4 `mixed256k` (enc / dec) | 27,561 / 53,665 MiB/s | 14,139 / 31,033 MiB/s | Guest buffers (public API: 11,655 / 20,645) |
| SQLite 3.55.0 compute suite (20k rows, indexes, joins, windows, CTE, JSON, `VACUUM`, with FTS5/R-Tree/math) | 35.4 ms | 61.7 ms (1.74×) | 3.82 MiB pure Blood binary (`caps: []`); `1.39×` across 113,008 `sqllogictest` queries |
| 4-library `job` (320×192 RGBA) | — | 0.78 ms steady-state | 6.4 MiB peak RSS across 5 guests, 884 KiB binary |
| Lua (21 C files) rebuild | — | 1.23 s cold / 0.61 s 1-unit edit | 4-worker parallel + per-unit cache (`47.7 ms` units wall on 1-unit edit; `--no-cache` bypasses) |

Throughput ratios vary widely with workload compressibility and buffer-copy overhead (roughly 0.51×–1.54× of native on preallocated LZ4 guest buffers), so treat codec benchmarks as data points rather than a universal speed ratio. Full tables and procedures are in [REPORT.md](REPORT.md).

```sh
./ci smoke                                 # compiler, ABI, catalog packages, and isolated example builds
./ci full                                  # adds conformance, negative checks, full corpora, stress, and update trials
./ci sanitized                             # catalog + sqlite_fs native oracles under UBSan/ASan (C2BLOOD_UBSAN=1)
./ci slt                                   # pinned 113,008-query sqllogictest differential corpus
python3 -B tools/audit_genericity.py       # verify zero library-specific compiler/runtime branches and doc hygiene
python3 -B tools/release.py --rehearse     # offline standalone install.sh --from-dir rehearsal and parity gate
```

## What `c2blood` v1.0 can and cannot do

The frozen boundary between supported `v1.0` capabilities and explicit exclusions is summarized below and specified completely in [docs/compatibility.md](docs/compatibility.md).

| Area | Supported in `v1.0` | Not Supported in `v1.0` (Fails Closed) |
| --- | --- | --- |
| C language & linking | C99/C11/C17 and GNU99/GNU11/GNU17; full 8-byte IEEE-754 binary64 `long double`; `link-v2` weak/strong symbols, aliases, priority constructors/destructors, and cross-file structural type checks; always-on indirect call-shape checks; `__attribute__((cleanup))`; activation-scoped `setjmp`/`longjmp`; generation-checked scoped variable-length arrays (VLAs) and `alloca`; `R1` compiler memory barrier (`asm [volatile]("" ::: "memory")`); opt-in `single_threaded_atomics`. | C++, `_Complex`, `__int128`, SIMD vector types/intrinsics, computed `goto` (`&&label`), `weakref`, `R2`–`R15` inline assembly, multidimensional VLAs, `sigsetjmp`/`siglongjmp`, and unsound ABI flags (`-funsigned-char`, `-fshort-enums`, `-fpack-struct*`). |
| Runtime & OS modules | 21 modular units: zero-cap pure core, text, scan, math, sort, control, in-memory stdio, UTC time, wchar, single-threaded `st_pthread`, compile-time static `dl`, qualified `musl 1.2.6` `fnmatch` and `getopt`, plus capability-gated `os_clock`, `os_random`, `os_env`, `os_fs` (`flock` + `F_OFD_SETLK`), `os_net`, `os_stdio`, and `.Process`-only `os_process` (`getpid`, `system`). | Multi-threaded OS `pthreads` and shared memory (tracked in RFC #1), writable shared host `mmap`, `fork`/`vfork`/`exec*`/`posix_spawn`, streaming `popen` (deferred post-v1.0), live host OS signals, native `.so`/`.dylib`/`.dll` loading, classic POSIX `F_GETLK`/`F_SETLK`/`F_SETLKW`, and blocking/query/to-EOF OFD locks (tracked in RFC #2). |
| Safety, isolation & platforms | Semantic `const` read-only protection and null-page trapping (`debug_safety`), authoritative `AllocMeta` canaries (`alloc_canary`) and FIFO quarantine (`alloc_quarantine`), `FaultInfo` / `Context.fault()`, host-controlled terminal state, host-owned `HostResources` FD/OFD isolation on `Cx`, and Tier-1 POSIX hosts (macOS arm64, Linux x86_64, Linux arm64). | Per-object memory bounds proofs (not a hostile-code sandbox), 64-bit guest address spaces (guest is 32-bit ILP32 — 32-bit `int`, `long`, and pointers — up to ~4 GiB per instance; use `compact_memory: true` to start at 16 MiB), and Windows host CLI/tooling preview (deferred post-v1.0). |

## Documentation and license

- [docs/compatibility.md](docs/compatibility.md) — frozen `v1.0` compatibility contract, capability matrix, fault codes, and published exclusion ledger
- [docs/porting.md](docs/porting.md) — full `v1.0` porting walkthrough (`c2blood-cc`/`c2blood-ar`, Importer v2, `schema: 2` manifests, `oracle.json`, and `tools/repro.py`)
- [docs/production-spec.md](docs/production-spec.md) — canonical engineering specification across milestones `v0.2` through `v1.0` and post-v1.0 plans
- [docs/upstream-blood-watch.md](docs/upstream-blood-watch.md) — permanent upstream Blood tracking lane (RFCs #1–#3 and compiler scaling watch entries)
- [docs/frontend-ir.md](docs/frontend-ir.md) — `Frontend` seam contract and normalized `Tree` IR specification
- [docs/troubleshooting.md](docs/troubleshooting.md) — common diagnostics and recovery steps
- [REPORT.md](REPORT.md) — verification ledger, benchmarks, and release procedure
- [PROVENANCE.md](PROVENANCE.md) — source provenance, licensing details, and upstream notices

`c2blood` itself (compiler, runtime, freestanding headers, driver, and fixtures) is [MIT licensed](LICENSE). The optional `sort` and `scan` modules retain their [BSD-3-Clause notice](notices/BSD-3-Clause-UCB.txt), and the optional `fnmatch` and `getopt` modules retain their [musl 1.2.6 notice](notices/musl.txt). Translated upstream C libraries keep their own licenses copied into each package's `generated/` directory.

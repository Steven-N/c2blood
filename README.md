# c2blood

Compile C libraries into pure [Blood](https://github.com/anomalyco/blood) packages, with no FFI and no C libraries to link or ship.

## Try it

The translated packages are already checked in, so the examples build and run offline without downloading any C source:

```sh
./c2blood job
```

This builds [catalog/examples/job](catalog/examples/job/main.blood), which uses four translated libraries together in one binary: `cjson` parses a job spec, `lua` runs a script with a Blood callback, `qoi` encodes a generated RGBA image, and `lz4` streams it through checksummed frames before decoding and checking every pixel:

```text
320x192 RGBA, Lua seed 131. 245760 bytes -> QOI 92886 -> LZ4 frame 34336. Pixels and metadata verified.
```

For a smaller single-library example (raw LZ4 blocks), run `./c2blood demo`. To build `job` in a clean temporary workspace, run its tests, and verify that the binary links only standard OS runtime libraries (`/usr/lib/libSystem.B.dylib` on macOS):

```sh
./c2blood consumer job cjson lua qoi lz4
```

Requires [Blood](https://github.com/anomalyco/blood) 0.0.24, Clang (tested with Apple Clang 17.0.0 on macOS 15.4.1 Apple Silicon; Linux x86_64 is also configured in [CI](.github/workflows/ci.yml)), and system `otool` (macOS) or `ldd` (Linux). On first run inside a checkout, `./c2blood` compiles the Blood CLI into `.local/bin/c2blood`; run `./c2blood install` (or `--dir DIR`) to install a self-contained standalone `c2blood` binary with embedded runtime, headers, and notices onto `PATH`. Both modes find `blood` on `PATH` or `~/.blood/bin` (override with `C2BLOOD_BLOOD` and `C2BLOOD_CLANG`); checkout runs store state under `.local/` while standalone binaries store state under your cache dir (`$XDG_CACHE_HOME/c2blood`, `~/.cache/c2blood`, or `$C2BLOOD_STATE`). Python 3.9+ (stdlib only) and `time` are only needed for the repo's differential test and benchmark scripts in [tools/](tools).

## Included packages

Each package in [catalog/packages](catalog/packages) is self-contained — generated Blood code, global data, runtime, and a handwritten wrapper:

| Package | Upstream | Provides | Example |
| --- | --- | --- | --- |
| [lz4](catalog/packages/lz4) | LZ4 1.10.0 (4 C files, incl. xxHash) | Raw blocks and checksummed streaming frames | [blocks](catalog/examples/blocks), [image](catalog/examples/image) |
| [qoi](catalog/packages/qoi) | QOI (`ffb2d2c`) | Lossless RGB/RGBA image encode and decode | [image](catalog/examples/image) |
| [cjson](catalog/packages/cjson) | cJSON 1.7.19 | Ordered JSON tree parser and serializer | [tree](catalog/examples/tree) |
| [lua](catalog/packages/lua) | Lua 5.5.1 (20 C files + adapter) | Embedded VM, coroutines, and pure Blood callbacks | [script](catalog/examples/script) |
| [atlas](catalog/packages/atlas) | `stb_rect_pack` 1.02 | 2D skyline rectangle packing (`BottomLeft`, `BestFit`) | [sprites](catalog/examples/sprites) |
| [sqlite](catalog/packages/sqlite) | SQLite 3.55.0 (276K-line source + minimal in-memory filesystem adapter, all translated to Blood) | Single-threaded, in-memory SQL engine (recursive queries, window functions, JSON/JSONB, `STRICT`, `UPSERT`, memory caps); no disk files yet | [sql](catalog/examples/sql) |

To use one in your own Blood workspace, copy its directory from [catalog/packages](catalog/packages) (keeping `generated/`, the wrapper files, and the notices together) and add a path dependency in `package.blood`:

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

From calling code, translated libraries behave like normal Blood modules with owned values and typed errors (from [catalog/examples/image/main.blood](catalog/examples/image/main.blood)):

```blood
let image = qoi.encode(desc, rgb)?
let compressed = lz4.compress(image)?
let restored = lz4.decompress(compressed, image.len())?
let decoded = qoi.decode(restored)?
```

## How it works

The CLI, C-to-Blood compiler ([compiler/](compiler)), and in-memory C runtime ([runtime/](runtime)) are all written in Blood.

When you build a recipe, `c2blood` stages the listed C files (extracting and SHA-256-verifying upstream `.tar.gz` archives directly in Blood) and invokes Clang with `c2blood`'s freestanding [include/](include) headers and a `wasm32-unknown-unknown` target. That target is only used to get a predictable 32-bit little-endian ABI independent of the host OS; Clang dumps a JSON AST and never emits WebAssembly.

The compiler reads the JSON AST, translates each C file into readable Blood source (`generated/code_unit_*.blood`), checks cross-file types and signatures, packs global data and relocations into an embedded byte image (`generated/image.blood`), and emits `<namespace>.code.layout` constants for C struct sizes, alignments, field offsets, and enums declared in the recipe. `c2blood` then type-checks the candidate package with `blood` before atomically swapping `generated/` into place.

Because translated C code still expects pointers, a stack, `malloc`/`free`, and a subset of libc, each generated package bundles the [runtime](runtime) modules it selects (`core`, plus optional `text`, `scan`, `math`, `sort`, and `control`). Every live instance gets its own 32-bit flat byte-vector address space with an 8 MiB stack, a fresh copy of its global data, a slab/TLSF allocator, and a package-scoped function-pointer dispatch table. Multiple translated libraries coexist in one binary without colliding, and mixing one package's context or dispatch table with another's is a compile-time error. Handwritten Blood files sit at the package root (outside `generated/`) to validate inputs, copy bytes across the guest boundary, and turn C-side failures into typed Blood errors.

## Install and port your own libraries

Install a standalone `c2blood` binary (bundles the compiler, runtime, freestanding C headers, and notices into one executable; defaults to `~/.local/bin/c2blood`, override with `--dir DIR`):

```sh
./c2blood install
```

Then, from any Blood workspace (no `c2blood` checkout required):

```sh
c2blood init mylib
c2blood analyze ./ports/mylib
c2blood build ./ports/mylib --dest ./packages/mylib
c2blood test ./ports/mylib --dest ./packages/mylib
c2blood verify ./ports/mylib --dest ./packages/mylib
```

`init` creates a starter recipe under `./ports/mylib` and a Blood package wrapper under `./packages/mylib` (override either path with `--recipe` and `--dest`). External recipes can include a sibling `sources.lock.json` for pinned upstream tarballs (downloaded via `c2blood fetch`). Subsequent `build --dest` runs preserve your handwritten files and atomically swap only `generated/`. Shell completions are available via `c2blood --completions bash|zsh|fish`.

To exercise the same loop inside this repository with no downloads, run it on the tiny local [answer](recipes/answer/recipe.json) recipe:

```sh
./c2blood analyze answer   # translate, link, and print symbol and static-data summary
./c2blood build answer     # check a fresh candidate and atomically swap generated/
./c2blood test answer      # verify freshness and run Blood + native differential tests
./c2blood verify answer    # check installed generated/ against a fresh build byte-for-byte
```

A port is driven by a `recipe.json` manifest. Here is [recipes/qoi/recipe.json](recipes/qoi/recipe.json) in full:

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

See [docs/porting.md](docs/porting.md) for the full porting walkthrough, manifest reference, and native test oracle setup.

### Upstream catalog and version trials

`fetch` is the only command that touches the network. It downloads missing archives from [sources.lock.json](sources.lock.json) over HTTPS and checks their SHA-256 digests. For an offline build, place each archive at `.local/inputs/<lock-key>.tar.gz` first; existing files are always rehashed.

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

All six upstream catalog packages are compared against native Clang (`-O3` and `-O1 -fsanitize=undefined,float-cast-overflow`) with **0 mismatches**, including **113,008 official `sqllogictest` queries** (5,905,378 typed cells across 28 test suites) for SQLite 3.55.0 (`python3 -B tools/check_sqlite.py --slt-dir <dir>`). The suite also checks 201/220 public `c-testsuite` programs (19 documented exclusions), 2,048 generated C programs on 3 inputs each, 20 standalone fixtures, 11 ABI checks, 97 strict CLI/compiler negative checks, and a 16,384-cycle five-library stress test.

Measured on Apple Silicon (macOS 15.4.1, native `clang -O3` vs `blood --opt 3`, medians of 7–9 trials):

| Benchmark | Native (`clang -O3`) | Translated (`blood --opt 3`) | Notes |
| --- | --- | --- | --- |
| LZ4 `pattern64k` (enc / dec) | 17,836 / 20,299 MiB/s | 15,184 / 31,139 MiB/s | Guest buffers (public API: 12,111 / 24,075) |
| LZ4 `records64k` (enc / dec) | 2,273 / 8,749 MiB/s | 1,518 / 8,061 MiB/s | Guest buffers (public API: 1,502 / 7,335) |
| LZ4 `random64k` (enc / dec) | 34,009 / 61,381 MiB/s | 18,364 / 94,395 MiB/s | Guest buffers (public API: 11,295 / 16,966) |
| LZ4 `mixed256k` (enc / dec) | 27,561 / 53,665 MiB/s | 14,139 / 31,033 MiB/s | Guest buffers (public API: 11,655 / 20,645) |
| SQLite 3.55.0 compute suite (20k rows, indexes, joins, windows, CTE, JSON, `VACUUM`) | 34.7 ms | 53.9 ms (1.55×) | 2.91 MiB pure Blood binary (zero OS permissions); `1.39×` across 113,008 `sqllogictest` queries |
| 4-library `job` (320×192 RGBA) | — | 0.78 ms steady-state | 6.4 MiB peak RSS across 5 guests, 884 KiB binary |
| Lua (21 C files) rebuild | — | 1.23 s cold / 0.61 s 1-unit edit | 4-worker parallel + per-unit cache (`47.7 ms` units wall on 1-unit edit; pass `--no-cache` to bypass) |

Throughput ratios depend heavily on compressibility and buffer-copy overhead (roughly 0.51×–1.54× of native on preallocated LZ4 guest buffers), so don't extrapolate one codec benchmark to general C code. Full tables, optimization notes, and the offline release rehearsal procedure are in [REPORT.md](REPORT.md).

```sh
./ci smoke                # compiler, ABI, catalog packages, and isolated example builds (.local/smoke.json)
./ci full                 # adds conformance, negative checks, full corpora, stress, and update trials
./c2blood bench blocks    # native vs Blood LZ4 block throughput
./c2blood bench job       # four-package composed job timings and RSS
./c2blood bench build     # 21-unit Lua regeneration timing
```

## What c2blood can and cannot do today

### What works well today
- **Pure computation C libraries (C99/C11/C17):** Parsers, codecs, compression, image/audio processing, layout engines, scripting VMs, and embedded query engines translate into 100% pure Blood source with no C libraries linked into the final binary.
- **Zero OS permissions by default:** Generated packages request an empty Blood capability list (`caps: []`), meaning they cannot touch the filesystem, network, clock, or processes unless a wrapper explicitly wires in Blood callbacks.
- **Real-world C features:** Multi-file projects, pointers, structs, unions, bit-fields, function pointers, variadic functions (`va_arg`), `setjmp`/`longjmp` error recovery, heap allocation (`malloc`/`free` with optional memory caps), and core in-memory C standard library routines (string, formatting, `sscanf`, math, sorting).
- **Multiple libraries side-by-side:** Each translated package gets its own isolated memory space and function table, so several ported C libraries can run in the same Blood program without symbol or state collisions.

### What does not work today
- **No direct OS access from C:** Standard C/POSIX calls for files (`fopen`/`read`/`write`), sockets, processes, environment variables, signals, real system time, and dynamic library loading (`dlopen`) are not provided by the bundled C runtime. Libraries like SQLite can still be ported in-memory (or bridged to Blood's own file/clock APIs via callbacks), but they are not automatic drop-in replacements for OS-backed C builds.
- **Single-threaded only:** No OS threads (`pthreads`), thread-local storage, or real multi-threaded atomic operations (compare-and-swap / read-modify-write). Recipes may opt into single-threaded scalar atomic loads/stores (`"single_threaded_atomics": true`), which is not safe for concurrent access.
- **Unsupported language and hardware features:** No C++, inline assembly, CPU SIMD intrinsics, computed `goto`, weak symbols, `long double` arithmetic, or arbitrary build systems (`configure`/CMake). Unsupported constructs that are reachable from your exported functions fail strictly at compile time; see [docs/compatibility.md](docs/compatibility.md).
- **32-bit guest memory model:** Each live instance runs in a 32-bit flat byte vector reserving ~4 GiB (`0x100000010` bytes) of virtual address space. Real RAM usage stays small (around 5–6 MiB for five simultaneous instances in `job`), so reuse or close instances rather than keeping hundreds open at once, and note that a single instance cannot exceed ~4 GiB.
- **Not a hostile-code sandbox:** Translated C memory is a flat array without per-object bounds enforcement, null-pointer trap guarantees, or instruction budgets. Only translate reviewed C code and bound untrusted inputs in your Blood wrapper.
- **Included SQLite package scope:** [catalog/packages/sqlite](catalog/packages/sqlite) translates the full unmodified SQLite 3.55.0 engine into Blood, but currently runs single-threaded and in-memory only (no `.db` disk files, no write-ahead log, fixed clock/random seed, and a compact 26-function Blood wrapper).
- **Platform coverage:** Local verification and benchmarks were run on macOS 15.4.1 (Apple Silicon). Linux x86_64 is wired into [CI](.github/workflows/ci.yml); Windows runtime code exists in the tree but is untested.

## Documentation and license

- [docs/porting.md](docs/porting.md) — porting a new C library, manifest reference, and native differential tests
- [docs/compatibility.md](docs/compatibility.md) — public package interfaces, target ABI, and C language boundaries
- [docs/troubleshooting.md](docs/troubleshooting.md) — diagnostics and recovery
- [REPORT.md](REPORT.md) — full verification ledger, benchmarks, and release procedure
- [PROVENANCE.md](PROVENANCE.md) — source provenance, licensing details, and upstream notices

`c2blood` itself (compiler, runtime, headers, driver, and fixtures) is [MIT licensed](LICENSE). The optional `sort` and `scan` runtime modules retain their [BSD-3-Clause notices](notices/BSD-3-Clause-UCB.txt). Translated upstream C libraries keep their own licenses, which are copied into each package's `generated/` directory.

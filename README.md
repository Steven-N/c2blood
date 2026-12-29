# c2blood

Compile C libraries into self-contained [Blood](https://github.com/anomalyco/blood) packages, with no FFI and no native libraries to link or ship.

`c2blood` translates unmodified C source into pure Blood with `caps: []`. The compiler and in-memory C runtime are written in Blood; a small Python driver (standard library only) stages pinned source archives, runs Clang's JSON AST frontend, verifies the result, and installs the package.

Five upstream C libraries are already translated and checked into [catalog/packages](catalog/packages) with zero source patches: LZ4, QOI, cJSON, Lua 5.5.1, and `stb_rect_pack`.

## Try it

The generated packages and static data images are checked in, so the examples build and run offline without downloading any C archives:

```sh
./c2blood job
```

This builds [catalog/examples/job](catalog/examples/job/main.blood), which composes four translated libraries in a single binary: `cjson` parses a job spec, `lua` runs a script with a Blood callback, `qoi` encodes a generated RGBA image, and `lz4` streams it through checksummed frames before decoding and checking every pixel:

```text
320x192 RGBA, Lua seed 131. 245760 bytes -> QOI 92886 -> LZ4 frame 34336. Pixels and metadata verified.
```

For a smaller single-library example (raw LZ4 blocks), run `./c2blood demo`. To build `job` in a clean temporary workspace, run its tests, and verify that the binary links only standard OS runtime libraries (`/usr/lib/libSystem.B.dylib` on macOS):

```sh
./c2blood consumer job cjson lua qoi lz4
```

Requires [Blood](https://github.com/anomalyco/blood) 0.0.24, Clang (tested with Apple Clang 17.0.0 on macOS 15.4.1 Apple Silicon; Linux x86_64 is also configured in [CI](.github/workflows/ci.yml)), Python 3.9+ (stdlib only), and system `time` plus `otool` (macOS) or `ldd` (Linux). The CLI checks `PATH` and `~/.blood/bin` for `blood`; set `C2BLOOD_BLOOD` and `C2BLOOD_CLANG` to absolute paths to override. Caches, downloads, and build scratch space stay under `.local/`.

## Included packages

Every package in [catalog/packages](catalog/packages) is built from unmodified upstream source (`patches: []`), embeds its static data and runtime, and declares `caps: []`.

| Package | Upstream | Provides | Example |
| --- | --- | --- | --- |
| [lz4](catalog/packages/lz4) | LZ4 1.10.0 (4 units, incl. xxHash) | Raw blocks and checksummed streaming frames | [blocks](catalog/examples/blocks), [image](catalog/examples/image) |
| [qoi](catalog/packages/qoi) | QOI (`ffb2d2c`) | Lossless RGB/RGBA image encode and decode | [image](catalog/examples/image) |
| [cjson](catalog/packages/cjson) | cJSON 1.7.19 | Ordered JSON tree parser and serializer | [tree](catalog/examples/tree) |
| [lua](catalog/packages/lua) | Lua 5.5.1 (20 core units + adapter) | Embedded VM, coroutines, and pure Blood callbacks | [script](catalog/examples/script) |
| [atlas](catalog/packages/atlas) | `stb_rect_pack` 1.02 | 2D skyline rectangle packing (`BottomLeft`, `BestFit`) | [sprites](catalog/examples/sprites) |

To drop a package into your own Blood workspace, copy its directory from [catalog/packages](catalog/packages) (keeping `generated/`, the wrapper files, and the notices together) and add a path dependency with `caps: []`:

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

Clang parses the staged C files against a synthetic `wasm32-unknown-unknown` target using `c2blood`'s freestanding [include/](include) headers and dumps a JSON AST (no WebAssembly is emitted). The [compiler](compiler), itself written in Blood, lowers each translation unit into readable Blood source (`generated/code_unit_*.blood`), checks cross-unit types and signatures, resolves relocations into an embedded static image (`generated/image.blood`), and emits `<namespace>.code.layout` constants for C struct sizes, alignments, field offsets, and enums listed in the recipe.

Each generated package bundles only the [runtime](runtime) modules it selects (`core`, plus optional `text`, `scan`, `math`, `sort`, and `control`). At runtime, every guest instance owns a 32-bit flat byte-vector address space with an 8 MiB stack, a fresh copy of its static image, a slab/TLSF heap allocator, and a package-scoped function-pointer dispatch table. Because each package has its own memory and callback types, multiple translated libraries coexist in the same binary and wiring the wrong package's callback layer fails at compile time.

Handwritten Blood files sit at the package root (outside `generated/`) to validate inputs, copy bytes across the guest boundary, and turn guest traps into typed Blood errors.

## Porting and regenerating libraries

To scaffold a new port inside your own Blood workspace (outside this repository):

```sh
/path/to/c2blood/c2blood init mylib
/path/to/c2blood/c2blood analyze ./ports/mylib
/path/to/c2blood/c2blood build ./ports/mylib --dest ./packages/mylib
/path/to/c2blood/c2blood test ./ports/mylib --dest ./packages/mylib
/path/to/c2blood/c2blood verify ./ports/mylib --dest ./packages/mylib
```

`init` creates a starter recipe under `./ports/mylib` and a Blood package wrapper under `./packages/mylib` (override either path with `--recipe` and `--dest`). External recipes can include a sibling `sources.lock.json` for pinned upstream tarballs. Subsequent `build --dest` runs preserve your handwritten files and atomically swap only `generated/`.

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
./c2blood build answer lz4 qoi cjson lua atlas
./c2blood verify answer lz4 qoi cjson lua atlas
./c2blood test lz4 qoi       # pass --full for the larger differential corpus
```

To test a different pinned upstream version in an isolated trial without modifying installed packages:

```sh
./c2blood update lz4 lz4-1.9.4 --full
./c2blood update cjson cjson-1.7.18 --full
```

## Verification and performance

All five catalog packages are differentially tested against native Clang (`-O3`, and re-checked under `-O1 -fsanitize=undefined,float-cast-overflow`) with **45,039 cases** (27,372 primary catalog plus 17,667 across the `lz4-1.9.4` and `cjson-1.7.18` trials) and **0 mismatches**. Compiler and CLI checks add 201/220 public `c-testsuite` programs (19 documented exclusions), 2,048 generated defined-behavior C programs across 3 input salts, 20 standalone C fixtures, 8 target-ABI probes, a strict CLI negative suite, and a 16,384-cycle five-library stress test that holds steady at 7.47 MiB peak RSS (+128 KiB from 4,096 to 16,384 cycles).

Measured on Apple Silicon (macOS 15.4.1, native `clang -O3` vs `blood --opt 3`, medians of 7 trials):

| Benchmark | Native (`clang -O3`) | Translated (`blood --opt 3`) | Notes |
| --- | --- | --- | --- |
| LZ4 `pattern64k` (enc / dec) | 17,742 / 18,930 MiB/s | 11,616 / 14,933 MiB/s | Guest buffers (public API: 9,134 / 13,332) |
| LZ4 `records64k` (enc / dec) | 2,142 / 8,972 MiB/s | 1,128 / 2,444 MiB/s | Guest buffers (public API: 1,094 / 2,304) |
| LZ4 `random64k` (enc / dec) | 36,813 / 68,867 MiB/s | 18,678 / 72,893 MiB/s | Guest buffers (public API: 11,664 / 16,376) |
| LZ4 `mixed256k` (enc / dec) | 29,448 / 55,375 MiB/s | 14,714 / 26,156 MiB/s | Guest buffers (public API: 11,917 / 18,252) |
| 4-library `job` (320×192 RGBA) | — | 1.19 ms steady-state | 4.75 MiB peak RSS across 5 guests, 750 KiB binary |
| Lua 21-unit rebuild | — | 1.99 s wall | 4-worker parallel parse/lower + link + Blood check |

Throughput ratios depend heavily on compressibility and buffer-copy overhead (roughly 0.27×–1.06× of native on preallocated LZ4 guest buffers), so don't extrapolate one codec benchmark to general C code. Full tables, optimization notes, and the offline release rehearsal procedure are in [REPORT.md](REPORT.md).

```sh
./ci smoke                # compiler, ABI, catalog packages, and isolated consumers (.local/smoke.json)
./ci full                 # adds conformance, negative checks, full corpora, stress, and update trials
./c2blood bench blocks    # native vs Blood LZ4 block throughput
./c2blood bench job       # four-package composed job timings and RSS
./c2blood bench build     # 21-unit Lua regeneration timing
```

## Limitations

- Not a hostile-code sandbox. Guest memory is an indexed 4 GiB flat byte vector with no object-level bounds enforcement, null-trap guarantee, instruction quota, or memory quota. Only translate reviewed C and run trusted, bounded inputs and scripts.
- Each live guest reserves ~4 GiB (`0x100000010` bytes) of demand-backed virtual address space. Resident memory stays small (4.75 MiB for five simultaneous guests in `job`), but reuse or close instances rather than keeping hundreds open at once.
- Portable C99/C11/C17 only: no C++, threads, atomics, inline assembly, computed goto, weak symbols, `long double` arithmetic, or full POSIX/OS libc. Unsupported reachable constructs fail strictly at compile time; see [docs/compatibility.md](docs/compatibility.md).
- Release measurements and local verification were run on macOS 15.4.1 (Apple Silicon). Linux x86_64 driver paths (`ldd`, `/usr/bin/time -v`, `renameat2`) are wired into [CI](.github/workflows/ci.yml); Windows growable-memory paths exist in the runtime but are untested.

## Documentation and license

- [docs/porting.md](docs/porting.md) — porting a new C library, manifest reference, and native differential tests
- [docs/compatibility.md](docs/compatibility.md) — public package interfaces, target ABI, and C language boundaries
- [docs/troubleshooting.md](docs/troubleshooting.md) — diagnostics and recovery
- [REPORT.md](REPORT.md) — full verification ledger, benchmarks, and release procedure
- [PROVENANCE.md](PROVENANCE.md) — source provenance, licensing details, and upstream notices

`c2blood` itself (compiler, runtime, headers, driver, and fixtures) is [MIT licensed](LICENSE). The optional `sort` and `scan` runtime modules retain their [BSD-3-Clause notices](notices/BSD-3-Clause-UCB.txt). Translated upstream C libraries keep their own licenses, which are copied into each package's `generated/` directory.

# c2blood

Compile C11 and GNU11 libraries into pure [Blood](https://github.com/anomalyco/blood) packages—with no foreign function interface (FFI), no `unsafe` code, and no C libraries to link or ship.

## What c2blood does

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

## Using with your coding agent

`c2blood` pairs well with a coding agent (Claude Code, Codex, Cursor, etc.). `c2blood` handles the heavy mechanical translation of the C codebase—memory layout, bounds checks, pointer dispatch, and runtime support—while your agent handles the small human-facing parts around it: resolving any upstream build flags or feature macros that `c2blood import` flags, writing thin C shims if a library needs a custom hook or VFS, and turning the generated starter `api.blood` into a clean Blood API with tests.

Because every `c2blood` command prints structured diagnostics (and supports `--json`), and `c2blood build` generates a tailored `README.md` and commented starter `api.blood` inside the output package, you can hand an entire port to your agent with a single prompt:

> Port the C library in `./upstream/<lib>` into a Blood package at `./packages/<lib>` using `c2blood` (https://github.com/Steven-N/c2blood).
> 1. If `c2blood` is not installed yet, install it using the instructions in that repo and verify `c2blood doctor` passes.
> 2. Run `c2blood import` (or `c2blood import --run "<build cmd>"` if it uses Make/CMake/Meson/configure) and inspect any reported blockers or `#if` guards. Do not add fake stubs or silently disable features—ask before opting into OS permissions (`--runtime os_*`).
> 3. Run `c2blood build` and verify `blood check --all-errors` passes.
> 4. Read the generated `packages/<lib>/README.md` and edit `packages/<lib>/api.blood` to expose a clean Blood API (taking `str`/`[u8]` and returning owned values and typed errors) with roundtrip tests.
> 5. Verify everything passes with `c2blood test`.

## How to use it

**Requirements:** [Blood](https://github.com/anomalyco/blood) `0.0.28`, Clang (tested with Apple Clang 17 on macOS arm64 and Linux x86_64/arm64), and `otool` (macOS) or `ldd` (Linux). Standard-library Python 3.9+ is only needed for recording build commands (`c2blood import --run`) and running native C comparison tests.

### 1. Install c2blood

Install a prebuilt standalone binary (macOS arm64, Linux x86_64, Linux arm64 — verifies `SHA256SUMS` and installs into `~/.local/bin`; pass `--from-dir DIR` for offline installs):

```sh
curl -fsSL https://raw.githubusercontent.com/Steven-N/c2blood/main/install.sh | sh
```

Or build and install from a cloned checkout with `./dev install` (use `--dir DIR` to choose another destination).

### 2. Follow the linear porting workflow

Every end-user `c2blood` command runs in order from setup through testing (every subcommand also supports `--json` for machine-readable output):

1. **c2blood doctor** — confirm `blood 0.0.28`, `clang`, and bundled assets are ready.
2. **c2blood import** *(existing C project, header-only `.h` file, `.c` folder, or `compile_commands.json`)* — generates `ports/<name>/recipe.json` and `packages/<name>/package.blood` automatically, including pure runtime modules (`text`, `math`, `scan`, etc.) and any upstream `LICENSE` file. Pass `--run "<build cmd>"` to record a `Makefile`, `./configure`, CMake, or Meson build automatically. *(Or run `c2blood init <name>` to create a tiny self-contained starter project from scratch.)*
3. **c2blood fetch** *(only if your recipe downloads a remote archive)* — download and SHA-256-verify pinned upstream tarballs.
4. **c2blood analyze <recipe> --suggest** *(optional)* — dry-run check before writing files; flags unresolved symbols and suggests runtime modules (add `--apply` to apply pure runtime modules directly to `recipe.json`).
5. **c2blood build <recipe> --dest <pkg>** — translate the C files and atomically update `<pkg>/generated/`. On the first build, `c2blood` also creates a compiling starter `<pkg>/api.blood` wrapper (with plain-English `TODO:` notes on any functions that pass C pointers), a `<pkg>/README.md` guide, and prints exact next steps. Rebuilds never overwrite your `api.blood` or `README.md`.
6. **c2blood scaffold <recipe> --dest <pkg>** *(optional, for later updates)* — write a fresh copy of the starter wrapper to `api.scaffold.blood` if you later add new C exports and want to copy their signatures into `api.blood`.
7. **c2blood verify** / **c2blood test** — check that `generated/` is up to date, run `blood test`, and run native C comparison tests if configured.

### 3. What c2blood outputs

When you run `c2blood build`, it prints a plain-English summary of what it translated, what permissions the package needs, what files it wrote, and what to do next. For example, running `c2blood build ./ports/qoi --dest ./packages/qoi` outputs:

```text
Built Blood package `qoi` in ./packages/qoi:
  Translated:   1 C file (2 exported functions; 2 take/return C pointers)
  Permissions:  none (caps: [] — runs only on data in memory)
  Files:
    ./packages/qoi/generated/     translated C code (do not edit)
    ./packages/qoi/package.blood  Blood package manifest
    ./packages/qoi/api.blood      created starter wrapper — edit this file
    ./packages/qoi/README.md      created step-by-step guide

What to do next:
  1. Read ./packages/qoi/README.md for the list of exported functions and how to use `qoi` in your Blood app.
  2. Open ./packages/qoi/api.blood and wrap the C functions you want your app to call
     (follow the TODO comments on functions that take or return C pointers).
  3. Run tests whenever you make changes:
       c2blood test ./ports/qoi --dest ./packages/qoi
```

Here is what each of the four outputs inside `./packages/<name>/` does—both in general and using QOI as a concrete example:

- **generated/**
  - **In general:** Holds all machine-generated Blood files for the C library: translated C source files (`code_unit_*.blood`), runtime support (`runtime_*.blood`), C struct sizes and field offsets (`code_layout.blood`), initial static data (`image.blood`), build metadata (`provenance.json`), and copied license notices. Do not edit files here—every `c2blood build` refreshes this folder automatically.
  - **QOI example (`./packages/qoi/generated/`):** Contains 24 generated files, including `code_unit_qoi_impl.blood` (the translated `qoi.h` code), `code_layout.blood` (sizes and field offsets for `qoi_desc`), `runtime_*.blood` (the memory runtime), `provenance.json`, and `upstream-0-LICENSE.txt` (QOI's MIT license).

- **package.blood**
  - **In general:** The standard Blood package manifest declaring the library's name, version, and exact OS permissions (`caps`). Memory-only libraries get `caps: []`; libraries that opted into OS modules list only the permissions they requested (such as `caps: [.Fs]` for disk access).
  - **QOI example (`./packages/qoi/package.blood`):**

    ```blood
    Package {
        name: "qoi"
        version: "0.1.0"
        caps: []
    }
    ```

- **api.blood**
  - **In general:** The Blood-facing wrapper your app actually calls. On the first build, `c2blood` generates a compiling starter file containing one method per exported C function, plain-English `TODO:` notes on functions that pass C pointers or structs, a list of struct sizes and offsets at the bottom, and a passing starter smoke test. Edit this file freely to turn raw C pointer functions into normal Blood functions taking `str` or `[u8]` and returning owned values; `c2blood build` never overwrites it.
  - **QOI example (`./packages/qoi/api.blood`, excerpt):**

    ```blood
    /// C symbol: `qoi_encode`
    // TODO: `data` is a C byte pointer — copy a Blood `[u8]` in with `qoi.mem.alloc_bytes(mut ctx.vm, bytes)`...
    // TODO: `desc` is a pointer to a C struct — allocate its size (`qoi.code.layout.size_*`)...
    // TODO: `out_len` is a C output/value pointer — allocate a slot with `qoi.mem.alloc_zeroed(...)`...
    // TODO: returns a C byte pointer (`0u32` means NULL) — copy bytes out with `qoi.mem.read_bytes(...)`...
    pub fn Context.qoi_encode(mut ctx: Context, data: u32, desc: u32, out_len: u32) -> u32 fails { Error } { ... }
    ```

    From there, you replace or wrap those methods with clean Blood functions like `qoi.encode(desc, pixels)` and `qoi.decode(bytes)` (see the finished wrapper in [catalog/packages/qoi/api.blood](catalog/packages/qoi/api.blood)).

- **README.md**
  - **In general:** A tailored plain-English guide generated inside the package folder on the first build (and never overwritten afterward). It summarizes the folder layout and OS permissions, explains how to copy Blood strings/bytes in and out and run tests, gives a copy-pasteable `workspace.blood` and `Dep` snippet for importing the package, and lists every exported C function along with whether it needs pointer wrapping.
  - **QOI example (`./packages/qoi/README.md`, excerpt):**

    ```markdown
    ## Exported C functions

    | C Function | Wrapper Status in `api.blood` |
    | --- | --- |
    | `qoi_encode` | Takes/returns C pointers — see `TODO` comments in `api.blood` |
    | `qoi_decode` | Takes/returns C pointers — see `TODO` comments in `api.blood` |
    ```

### 4. Use the generated package from your Blood app

Once `c2blood build ./ports/qoi --dest ./packages/qoi` finishes, `./packages/qoi/` is a normal, self-contained Blood library package. Your Blood application no longer needs `c2blood`, `ports/`, or the original C source files.

Put both the generated package and your app in a Blood workspace:

```text
workspace/
  workspace.blood      <- lists the packages in this workspace
  packages/
    qoi/               <- generated by c2blood (keep this folder intact)
      package.blood
      api.blood        <- starter wrapper created on first build; edit freely
      README.md        <- guide to the exported functions and next steps
      generated/       <- translated C code (do not edit)
  my_app/              <- your Blood application
    package.blood
    main.blood
```

Declare both directories in `workspace.blood`:

```blood
Workspace { members: ["packages/*", "my_app"] }
```

In `my_app/package.blood`, add a `Dep` pointing to `../packages/qoi` and list what OS permissions you grant it (`caps: []` for pure libraries, or e.g. `caps: [.Fs]` for a disk-reading library):

```blood
Package {
    name: "my_app"
    entry: "my_app.main"
    caps: [.Stdio]
    deps: [
        Dep { name: "qoi", source: .Path { path: "../packages/qoi" }, caps: [] }
    ]
}
```

Then call the library directly from `my_app/main.blood` and run `blood run my_app.main` inside `my_app/`:

```blood
namespace my_app

pub fn main() -> u8 needs { std.sys.Stdio } fails { qoi.Error, std.sys.IoError } {
    let pixels: Vec<u8> = [255u8, 0u8, 0u8, 0u8, 255u8, 0u8, 0u8, 0u8, 255u8, 255u8, 255u8, 255u8]
    let encoded = qoi.encode_rgb(2u32, 2u32, pixels.view_of())?
    std.sys.Stdio.write_out("Encoded ${encoded.len()} bytes\n")?
    0u8
}
```

A recipe is a small `recipe.json` file (see [recipes/qoi/recipe.json](recipes/qoi/recipe.json) or [docs/porting.md](docs/porting.md) for all `schema: 1` and `schema: 2` options). Shell completions are available via `c2blood --completions bash|zsh|fish`.

## How it works

The CLI, C-to-Blood compiler ([compiler/](compiler)), and modular C runtime ([runtime/](runtime)) are all written in Blood.

When building a recipe, `c2blood` stages the C files and runs Clang against freestanding [include/](include) headers under one consistent 32-bit little-endian layout (32-bit `int`, `long`, and pointers; 64-bit `long long`; 8-byte IEEE-754 `long double`). Clang is used only to parse C into a syntax tree—it never compiles C to native binaries; all executable code is compiled by `blood` from the generated Blood source. Each C file lowers to readable Blood source with incremental per-file caching, and the linker resolves strong and weak symbols, aliases, priority-ordered startup/shutdown functions, and cross-file C type checks before checking the result with `blood` and atomically swapping `generated/` into place.

At runtime, each translated C instance lives inside its own flat byte-array memory space with a shadow stack (8 MiB default, configurable via `stack_size`), heap allocator, runtime signature checks on indirect function-pointer calls, and 21 opt-in runtime modules. Pure libraries run with zero OS permissions (`caps: []`), while opt-in OS modules map C calls directly onto Blood `0.0.28`'s capability-checked `std.sys` services (clock, randomness, environment, filesystem, networking, stdio, and basic process execution).

For safety and debugging, opt-in `debug_safety`, `alloc_canary`, and `alloc_quarantine` catch null-pointer writes, writes to `const` read-only data, heap buffer overruns, and use-after-free bugs with structured error codes (`Context.fault()`). Open OS file descriptors and sockets are stored strictly in protected host-side tables (`HostResources`), so buggy C code inside guest memory cannot forge or leak system handles.

## What c2blood v1.0 can and cannot do

The frozen `v1.0` contract is summarized below and documented in full in [docs/compatibility.md](docs/compatibility.md). Unsupported features fail closed with explicit error codes instead of silently miscompiling.

| Area | Supported in `v1.0` | Not Supported in `v1.0` |
| --- | --- | --- |
| C language & linking | C89/C99/C11/C17 and GNU89/GNU99/GNU11/GNU17; full 8-byte `long double`; weak/strong symbols, aliases, priority constructors/destructors, and cross-file C type checking; runtime signature checks on indirect function-pointer calls; `__attribute__((cleanup))`; full-function `setjmp`/`longjmp`; scoped variable-length arrays and `alloca`; compiler memory barriers (`asm volatile("" ::: "memory")`); single-threaded C11 atomics. | C++, `_Complex`, `__int128`, SIMD vector intrinsics, computed `goto`, `weakref`, hardware-specific inline assembly, multidimensional variable-length arrays, `sigsetjmp`/`siglongjmp`, and ABI-changing compiler flags (`-funsigned-char`, `-fshort-enums`, `-fpack-struct*`). |
| Runtime & OS | 21 modular units: zero-permission core, text/printf, scanf, math, sort, `setjmp`/`exit`, stdio, UTC time, wchar, single-threaded `st_pthread`, static compile-time `dl`, vendored `musl 1.2.6` `fnmatch` and `getopt`, plus capability-gated clock, random, env, filesystem (`flock` + non-blocking open-file byte-range locks), networking, stdio, and basic process (`getpid`, `system`). | Real multi-threaded OS `pthreads` and shared memory (waiting on upstream Blood primitives), writable shared `mmap` (so no multi-process SQLite WAL), `fork`/`exec`/`posix_spawn`, `popen` pipes, live OS signals, loading native `.so`/`.dylib` plugins from disk, and classic POSIX process-scoped `fcntl` locks. |
| Safety & platforms | Null-page and `const` read-only write protection (`debug_safety`), heap overrun canaries (`alloc_canary`), delayed-reuse quarantine (`alloc_quarantine`), structured fault reporting (`Context.fault()`), host-owned file/socket handle isolation (`HostResources`), and macOS arm64 + Linux x86_64/arm64 hosts. | Per-object bounds proofs against hostile C code, 64-bit guest address spaces (each instance has up to ~4 GiB of 32-bit guest memory; use `compact_memory: true` to start at 16 MiB), and Windows host support (deferred post-`v1.0`). |

## End-to-end porting examples

Real C libraries do not all look the same, so the flags you pass to `c2blood import` depend on how the upstream project is packaged and whether it touches the operating system. Five complete command sequences are shown below—each starting from the real upstream source—because together they cover the five situations you will actually run into:

| # | Library | Why this variation is included | Permissions |
| --- | --- | --- | --- |
| 1 | **QOI** (single-header image codec) | Header-only library with no `.c` files and no build system; points `c2blood import` directly at a `.h` file with `-D` macros so `c2blood` generates the `.c` stub, struct layouts, license notice, and `recipe.json` automatically. | `caps: []` |
| 2 | **cJSON** (Makefile JSON library) | Uses `c2blood import --run "make ..."` to record an existing `Makefile` build automatically, passes `--allow-unverified` for upstream optimization/PIC flags, and auto-enables pure runtime modules (`math`, `scan`). | `caps: []` |
| 3 | **zlib** (multi-file configure library) | Captures a 15-file C library whose `./configure` script generates `zconf.h` before `make`, and uses `--exclude` to drop optional file-I/O files (`gz*.c`) so pure compression keeps `caps: []`. | `caps: []` |
| 4 | **zlib .gz files** (OS disk I/O) | Contrasts directly with #3: keeps `gz*.c` and opts into real filesystem permissions with `--runtime os_fs`, which writes `caps: [.Fs]` into `package.blood`. | `caps: [.Fs]` |
| 5 | **SQLite 3.55.0** (276K-line SQL engine) | Large single-file C library using single-threaded atomics (`--single-threaded-atomics`) and a small storage adapter (`vfs.c` for zero-permission in-memory SQL, or `vfs_disk.c` for real `.db` files on disk). | `caps: []` (or `[.Clock, .Fs, .Random]`) |

All five can be run one after another in the same empty directory without colliding. On the first `c2blood build`, `c2blood` writes the translated C code into `packages/<name>/generated/`, creates a starter `packages/<name>/api.blood` and a step-by-step `packages/<name>/README.md`, and prints what to do next in your terminal. See [catalog/packages](catalog/packages) for finished wrapper examples such as [catalog/packages/qoi/api.blood](catalog/packages/qoi/api.blood), [catalog/packages/cjson/api.blood](catalog/packages/cjson/api.blood), and [catalog/packages/sqlite/api.blood](catalog/packages/sqlite/api.blood).

### 1. Single-header C library with no build system (QOI)

Many small C libraries (`qoi`, `stb_*`, `miniz`, `yyjson`) ship as a single `.h` file with no `.c` files and no `Makefile`. Point `c2blood import` directly at `qoi.h` with the macro that enables its implementation (`-D QOI_IMPLEMENTATION`, plus `-D QOI_NO_STDIO` to leave out optional file I/O):

```sh
git clone --depth 1 https://github.com/phoboslab/qoi.git upstream/qoi

c2blood import ./upstream/qoi/qoi.h \
  --name qoi \
  -D QOI_IMPLEMENTATION \
  -D QOI_NO_STDIO \
  --exports qoi_encode,qoi_decode \
  --dest ./packages/qoi

c2blood build ./ports/qoi --dest ./packages/qoi
c2blood test ./ports/qoi --dest ./packages/qoi
```

*(For a plain folder of `.c` files with no build system, pass the folder directly: `c2blood import ./upstream/mylib --name mylib --dest ./packages/mylib`.)*

### 2. Makefile C library with automatic build recording and runtime discovery (cJSON)

When an upstream repository already has a `Makefile`, pass `--run "make ..."` so `c2blood` runs the build and records which `.c` files and flags go into `libcjson.a`. Upstream `Makefile`s often pass flags like `-fPIC` or `-fstack-protector-strong`, which strict import flags unless you pass `--allow-unverified`. Missing pure runtime modules (`math` and `scan`) are detected and enabled automatically while keeping `caps: []`:

```sh
git clone --depth 1 https://github.com/DaveGamble/cJSON.git upstream/cjson

c2blood import ./upstream/cjson \
  --name cjson \
  --run "make libcjson.a" \
  --target libcjson.a \
  --exports cJSON_Parse,cJSON_PrintUnformatted,cJSON_Delete \
  --allow-unverified \
  --dest ./packages/cjson

c2blood build ./ports/cjson --dest ./packages/cjson
c2blood test ./ports/cjson --dest ./packages/cjson
```

### 3. Multi-file configure library with a generated header, kept zero-permission (zlib)

Larger C libraries run `./configure` (or CMake/Meson) to generate platform headers before compiling many `.c` files into one static library. Here, `./configure --static` generates `zconf.h` and `make libz.a` compiles 15 `.c` files; `--exclude "gz*.c"` drops the 4 optional file-I/O files so in-memory compression stays zero-permission (`caps: []`):

```sh
git clone --depth 1 https://github.com/madler/zlib.git upstream/zlib

c2blood import ./upstream/zlib \
  --name zlib \
  --run "./configure --static && make libz.a" \
  --target libz.a \
  --exclude "gz*.c" \
  --exports compress2,uncompress,compressBound \
  --allow-unverified \
  --dest ./packages/zlib

c2blood build ./ports/zlib --dest ./packages/zlib
c2blood test ./ports/zlib --dest ./packages/zlib
```

*Using CMake or Meson instead of `./configure`?* Pass the build command to `--run` the same way: `c2blood import ./upstream/foo --name foo --run "cmake -S . -B build -DBUILD_SHARED_LIBS=OFF && cmake --build build" --target libfoo.a --dest ./packages/foo`. If you already have a `compile_commands.json` file, pass it directly: `c2blood import build/compile_commands.json --name foo --dest ./packages/foo`.

### 4. Opting into real OS permissions for disk I/O (zlib .gz files)

Examples 1–3 all produced `caps: []` packages that can only touch memory buffers. `c2blood` never turns on OS permissions automatically: when you want a translated C library to open real files on disk (or use the clock, randomness, environment, sockets, or stdio), pass `--runtime <module>` explicitly (here `--runtime os_fs`), which writes `caps: [.Fs]` into `packages/zlib_fs/package.blood`.

Using the already-configured `upstream/zlib` checkout from Example 3—this time keeping all 15 files including `gz*.c` and passing `--runtime os_fs` and `-D NO_STRERROR`:

```sh
c2blood import ./upstream/zlib \
  --name zlib_fs \
  --run "make -B libz.a" \
  --target libz.a \
  --runtime os_fs \
  -D NO_STRERROR \
  --exports gzopen,gzwrite,gzread,gzclose \
  --allow-unverified \
  --dest ./packages/zlib_fs

c2blood build ./ports/zlib_fs --dest ./packages/zlib_fs
c2blood test ./ports/zlib_fs --dest ./packages/zlib_fs
```

Any downstream Blood package that imports `zlib_fs` must explicitly grant `.Fs` in its `Dep { name: "zlib_fs", ..., caps: [.Fs] }` entry—otherwise Blood refuses to compile the caller.

### 5. Large C library with single-threaded atomics (SQLite 3.55.0)

SQLite ships as one 276,609-line C amalgamation (`sqlite3.c` + `sqlite3.h`). It demonstrates two features you will see in larger C libraries:

1. Even with threading disabled (`SQLITE_THREADSAFE=0`), SQLite still uses atomic load/store operations internally, so pass `--single-threaded-atomics` to lower them safely for single-threaded execution.
2. SQLite's built-in Unix layer calls low-level OS functions (`fchown`, `readlink`, `utimes`) that sandboxed targets do not expose. To keep the package portable and sandboxed, you compile with `-D SQLITE_OS_OTHER=1` and include a small SQLite storage adapter file—either [recipes/sqlite/src/vfs.c](recipes/sqlite/src/vfs.c) for zero-permission in-memory databases (`caps: []`), or [recipes/sqlite_fs/src/vfs_disk.c](recipes/sqlite_fs/src/vfs_disk.c) for real `.db` files on disk (`caps: [.Clock, .Fs, .Random]`).

Download the official SQLite 3.55.0 amalgamation, add `vfs.c`, and run `import`, `build`, and `test` (`c2blood` automatically detects and enables the `math` and `text` runtime modules):

```sh
curl -fsSL https://sqlite.org/2026/sqlite-autoconf-3550000.tar.gz | tar -xz
mkdir -p upstream/sqlite
cp sqlite-autoconf-3550000/sqlite3.c sqlite-autoconf-3550000/sqlite3.h upstream/sqlite/
cp path/to/c2blood/recipes/sqlite/src/vfs.c upstream/sqlite/

c2blood import ./upstream/sqlite \
  --name sqlite \
  --single-threaded-atomics \
  -D SQLITE_OS_OTHER=1 \
  -D SQLITE_THREADSAFE=0 \
  -D SQLITE_OMIT_LOAD_EXTENSION=1 \
  -D SQLITE_OMIT_WAL=1 \
  -D SQLITE_TEMP_STORE=3 \
  -D SQLITE_DISABLE_LFS=1 \
  -D SQLITE_DEFAULT_MEMSTATUS=0 \
  -D SQLITE_DQS=0 \
  -D HAVE_STDINT_H=1 \
  -D HAVE_INTTYPES_H=1 \
  -D SQLITE_ENABLE_FTS5=1 \
  -D SQLITE_ENABLE_RTREE=1 \
  --exports sqlite3_libversion,sqlite3_open,sqlite3_close,sqlite3_exec,sqlite3_prepare_v2,sqlite3_step,sqlite3_finalize \
  --dest ./packages/sqlite

c2blood build ./ports/sqlite --dest ./packages/sqlite
c2blood test ./ports/sqlite --dest ./packages/sqlite
```

For real `.db` files on disk instead of in-memory databases, copy [recipes/sqlite_fs/src/vfs_disk.c](recipes/sqlite_fs/src/vfs_disk.c) instead of `vfs.c` and add `--runtime os_fs --runtime os_clock --runtime os_random` to `c2blood import` (see the finished wrappers in [catalog/packages/sqlite/api.blood](catalog/packages/sqlite/api.blood) and [catalog/packages/sqlite_fs/api.blood](catalog/packages/sqlite_fs/api.blood)).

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

## Documentation and license

- [docs/porting.md](docs/porting.md) — complete porting walkthrough (`c2blood import`, `schema: 2` manifests, `oracle.json`, and `tools/repro.py`)
- [docs/compatibility.md](docs/compatibility.md) — frozen `v1.0` compatibility contract, capability matrix, fault codes, and exclusion list
- [docs/production-spec.md](docs/production-spec.md) — canonical engineering specification across milestones `v0.2` through `v1.0` and post-`v1.0` plans
- [docs/upstream-blood-watch.md](docs/upstream-blood-watch.md) — upstream Blood feature requests (shared atomic memory, range locks, SIMD, Blood-Clang)
- [docs/frontend-ir.md](docs/frontend-ir.md) — Clang frontend seam and normalized syntax-tree representation
- [docs/troubleshooting.md](docs/troubleshooting.md) — common error diagnostics and fixes
- [REPORT.md](REPORT.md) — detailed verification ledger, benchmarks, and release procedure
- [PROVENANCE.md](PROVENANCE.md) — source provenance, licensing details, and upstream notices

`c2blood` itself (compiler, runtime, freestanding headers, driver, and fixtures) is [MIT licensed](LICENSE). The optional `sort` and `scan` modules retain their [BSD-3-Clause notice](notices/BSD-3-Clause-UCB.txt), and the optional `fnmatch` and `getopt` modules retain their [musl 1.2.6 notice](notices/musl.txt). Translated upstream C libraries keep their own licenses copied into each package's `generated/` directory.

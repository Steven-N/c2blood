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
2. **Create a `recipe.json` describing which C files and flags to translate** — pick the path that matches your library (see [End-to-end porting examples](#end-to-end-porting-examples) below for full walkthroughs of each):
   - **`c2blood import`** *(existing C project with Make, `./configure`, CMake, or Meson)* — wrap the normal build with `c2blood-cc` / `c2blood-ar` (or pass an existing `compile_commands.json`) so `c2blood` generates `recipe.json` automatically.
   - **Write `recipe.json` by hand** *(single-file or header-only C library with no build system)* — drop the `.h`/`.c` files into `ports/<name>/src/` and list them in a short `recipe.json`.
   - **`c2blood init <name>`** *(trying `c2blood` from scratch)* — creates a tiny starter C file, `recipe.json`, and Blood wrapper so you can test the pipeline without cloning anything.
3. **`c2blood fetch`** *(only if your recipe downloads a remote archive)* — download and SHA-256-verify pinned upstream tarballs.
4. **`c2blood analyze <recipe> --suggest`** — dry-run check before writing files; flags unresolved symbols and prints the exact runtime modules (`text`, `math`, `os_fs`, etc.) to enable.
5. **`c2blood build <recipe> --dest <pkg>`** — translate the C files and atomically update `<pkg>/generated/` without touching your handwritten Blood files (and initialize `<pkg>/package.blood` if it does not exist yet).
6. **`c2blood scaffold <recipe> --dest <pkg>`** *(once, optional)* — generate a starter Blood wrapper (`api.scaffold.blood`) with the exported C signatures and struct offsets; rename or delete it once you write `api.blood`.
7. **`c2blood verify`** / **`c2blood test`** — check that `generated/` is up to date, run `blood test`, and run native C comparison tests if configured.

### Using a generated package in Blood

Add the built package directory as a path dependency in your `package.blood` (keeping `generated/`, your wrapper files, and any license notices together):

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

## What `c2blood` v1.0 can and cannot do

The frozen `v1.0` contract is summarized below and documented in full in [docs/compatibility.md](docs/compatibility.md). Unsupported features fail closed with explicit error codes instead of silently miscompiling.

| Area | Supported in `v1.0` | Not Supported in `v1.0` |
| --- | --- | --- |
| C language & linking | C99/C11/C17 and GNU99/GNU11/GNU17; full 8-byte `long double`; weak/strong symbols, aliases, priority constructors/destructors, and cross-file C type checking; WebAssembly-style indirect function-pointer checks; `__attribute__((cleanup))`; full-function `setjmp`/`longjmp`; scoped variable-length arrays and `alloca`; compiler memory barriers (`asm volatile("" ::: "memory")`); single-threaded C11 atomics. | C++, `_Complex`, `__int128`, SIMD vector intrinsics, computed `goto`, `weakref`, hardware-specific inline assembly, multidimensional variable-length arrays, `sigsetjmp`/`siglongjmp`, and ABI-changing compiler flags (`-funsigned-char`, `-fshort-enums`, `-fpack-struct*`). |
| Runtime & OS | 21 modular units: zero-permission core, text/printf, scanf, math, sort, `setjmp`/`exit`, stdio, UTC time, wchar, single-threaded `st_pthread`, static compile-time `dl`, vendored `musl 1.2.6` `fnmatch` and `getopt`, plus capability-gated clock, random, env, filesystem (`flock` + non-blocking open-file byte-range locks), networking, stdio, and basic process (`getpid`, `system`). | Real multi-threaded OS `pthreads` and shared memory (waiting on upstream Blood primitives), writable shared `mmap` (so no multi-process SQLite WAL), `fork`/`exec`/`posix_spawn`, `popen` pipes, live OS signals, loading native `.so`/`.dylib` plugins from disk, and classic POSIX process-scoped `fcntl` locks. |
| Safety & platforms | Null-page and `const` read-only write protection (`debug_safety`), heap overrun canaries (`alloc_canary`), delayed-reuse quarantine (`alloc_quarantine`), structured fault reporting (`Context.fault()`), host-owned file/socket handle isolation (`HostResources`), and macOS arm64 + Linux x86_64/arm64 hosts. | Per-object bounds proofs against hostile C code, 64-bit guest address spaces (each instance has up to ~4 GiB of 32-bit guest memory; use `compact_memory: true` to start at 16 MiB), and Windows host support (deferred post-`v1.0`). |

## End-to-end porting examples

Real C libraries do not all look the same, so the exact steps depend on how the upstream project is packaged and whether it touches the operating system. Four complete, runnable walkthroughs are shown below—each starting from `git clone` of a real upstream repository and ending with a passing `c2blood test`—because together they cover the four situations you will actually run into:

| # | Library | Why this variation is included | Permissions |
| --- | --- | --- | --- |
| 1 | **QOI** (single-header image codec) | No `Makefile` or configure script to capture; shows writing `recipe.json` by hand, compiling a header-only library with an `*_IMPLEMENTATION` stub, and reading C struct offsets via `"layouts"`. | `caps: []` |
| 2 | **cJSON** (`Makefile` JSON library) | Shows wrapping an existing `Makefile` with `c2blood-cc` / `c2blood-ar` and `c2blood import --target`, why real builds often need `--allow-unverified`, and using `analyze --suggest` to enable extra pure runtime modules (`math`, `scan`). | `caps: []` |
| 3 | **zlib** (multi-file `./configure` library) | Shows a 15-file C library whose `./configure` script generates a header (`zconf.h`) before `make` runs, capturing the archive, and dropping optional file-I/O source files (`gz*.c`) so pure compression keeps `caps: []`. | `caps: []` |
| 4 | **zlib `.gz` files** (OS disk I/O) | Contrasts directly with #3: keeps `gz*.c` and shows all three explicit opt-ins required when translated C opens real files on disk (`os_fs` in `recipe.json`, `caps: [.Fs]` in `package.blood`, and `needs { std.sys.Fs }` in `api.blood`). | `caps: [.Fs]` |

All four examples assume `c2blood`, `c2blood-cc`, and `c2blood-ar` are on your `PATH` (`c2blood doctor` passes) and can be run one after another in the same empty working directory without colliding. Every generated package automatically includes `<pkg>.mem.*` marshaling helpers (`alloc_bytes`, `alloc_str`, `alloc_zeroed`, `read_bytes`, `read_cstr`) to safely move data between Blood and guest memory.

### 1. Single-header C library with no build system (QOI)

Many small C libraries (`qoi`, `stb_*`, `miniz`, `yyjson`) ship as one or two files with no build system to wrap. Because `qoi.h` is header-only, you create a three-line `.c` file that turns on `QOI_IMPLEMENTATION` (and `QOI_NO_STDIO` to keep it pure), list `"layouts": ["qoi.h"]` so `c2blood` generates exact struct field offsets (`qoi.code.layout.*`), and skip `c2blood import` altogether.

```sh
git clone --depth 1 https://github.com/phoboslab/qoi.git upstream/qoi
mkdir -p ports/qoi/src
cp upstream/qoi/qoi.h upstream/qoi/LICENSE ports/qoi/src/

cat <<'EOF' > ports/qoi/src/qoi_impl.c
#define QOI_IMPLEMENTATION
#define QOI_NO_STDIO
#include "qoi.h"
EOF

cat <<'EOF' > ports/qoi/recipe.json
{
  "package": "qoi",
  "files": ["qoi.h", "qoi_impl.c", "LICENSE"],
  "units": [{ "path": "qoi_impl.c" }],
  "exports": ["qoi_encode", "qoi_decode"],
  "layouts": ["qoi.h"],
  "notices": ["LICENSE"],
  "runtime": ["core"]
}
EOF

c2blood analyze ./ports/qoi --suggest
c2blood build ./ports/qoi --dest ./packages/qoi
c2blood scaffold ./ports/qoi --dest ./packages/qoi
```

`c2blood build` creates `packages/qoi/package.blood` (with `caps: []`) and `packages/qoi/generated/`. `c2blood scaffold` writes a reference template at `packages/qoi/api.scaffold.blood` showing the exact C signatures and struct constants (`size_qoi_desc`, `qoi_desc_width`, etc.). Because Blood compiles every `.blood` file in a package directory, remove or rename `api.scaffold.blood` once you write `packages/qoi/api.blood`:

```sh
rm packages/qoi/api.scaffold.blood
```

Write `packages/qoi/api.blood` with a Blood wrapper and an inline test:

```blood
namespace qoi

@derive(Copy, Eq)
pub enum Error { InvalidInput, NoMemory, Runtime }

pub fn encode_rgb(width: u32, height: u32, pixels: [u8]) -> Vec<u8> fails { Error } {
    if pixels.len() != width.to_u64() * height.to_u64() * 3u64 { fail .InvalidInput }
    provide { qoi.code.call.All } {
        let vm = machine()
        let sp = vm.sp
        defer vm.leave(sp)

        let .Some(src) = qoi.mem.alloc_bytes(mut vm, pixels) else { fail .NoMemory }
        defer vm.free(src)
        let .Some(desc) = qoi.mem.alloc_zeroed(mut vm, 1u32, qoi.code.layout.size_qoi_desc) else { fail .NoMemory }
        defer vm.free(desc)
        let .Some(len_ptr) = qoi.mem.alloc_zeroed(mut vm, 1u32, 4u32) else { fail .NoMemory }
        defer vm.free(len_ptr)

        vm.set_u32(desc + qoi.code.layout.qoi_desc_width, width)
        vm.set_u32(desc + qoi.code.layout.qoi_desc_height, height)
        vm.set_u8(desc + qoi.code.layout.qoi_desc_channels, 3u8)
        vm.set_u8(desc + qoi.code.layout.qoi_desc_colorspace, 0u8)

        let out = vm.qoi_encode(src, desc, len_ptr) catch { qoi.mem.Thrown { .. } => { fail .Runtime } }
        if out == 0u32 { fail .Runtime }
        defer vm.free(out)

        let n = vm.u32(len_ptr).to_u64()
        let .Some(bytes) = qoi.mem.read_bytes(vm, out, n, 16777216u64) else { fail .Runtime }
        bytes
    }
}

pub fn decode_rgb(encoded: [u8]) -> Vec<u8> fails { Error } {
    provide { qoi.code.call.All } {
        let vm = machine()
        let sp = vm.sp
        defer vm.leave(sp)

        let .Some(src) = qoi.mem.alloc_bytes(mut vm, encoded) else { fail .NoMemory }
        defer vm.free(src)
        let .Some(desc) = qoi.mem.alloc_zeroed(mut vm, 1u32, qoi.code.layout.size_qoi_desc) else { fail .NoMemory }
        defer vm.free(desc)

        let out = vm.qoi_decode(src, encoded.len().to_i32(), desc, 3i32) catch { qoi.mem.Thrown { .. } => { fail .Runtime } }
        if out == 0u32 { fail .Runtime }
        defer vm.free(out)

        let w = vm.u32(desc + qoi.code.layout.qoi_desc_width).to_u64()
        let h = vm.u32(desc + qoi.code.layout.qoi_desc_height).to_u64()
        let .Some(bytes) = qoi.mem.read_bytes(vm, out, w * h * 3u64, 16777216u64) else { fail .Runtime }
        bytes
    }
}

test "qoi roundtrip" {
    let pixels: Vec<u8> = [255u8, 0u8, 0u8, 0u8, 255u8, 0u8, 0u8, 0u8, 255u8, 255u8, 255u8, 255u8]
    let encoded = encode_rgb(2u32, 2u32, pixels.view_of())?
    assert encoded.view_of()[0u64..4u64] == b"qoif"
    assert decode_rgb(encoded.view_of())? == pixels
}
```

Verify that `generated/` is fresh and run the Blood test:

```sh
c2blood test ./ports/qoi --dest ./packages/qoi
```

### 2. `Makefile` C library with build capture and pure runtime modules (cJSON)

When an upstream repository already has a `Makefile`, wrap `make` with `c2blood-cc` and `c2blood-ar` so `c2blood import` extracts the exact C files, headers, and flags automatically. Two real-world details show up immediately here:

- Upstream `Makefile`s routinely pass flags like `-fPIC` or `-O2` that alter C preprocessor macros (`__PIC__`, `__OPTIMIZE__`). Strict import rejects those by default so nothing changes silently; pass `--allow-unverified` to accept them while inspecting the port.
- `cJSON` calls standard math and `sscanf` functions (`fabs`, `isnan`, `isinf`, `sscanf`), which live in optional pure runtime modules. Running `c2blood analyze --suggest` catches them automatically and prints the exact `"runtime"` array to put in `recipe.json`—still with zero OS permissions (`caps: []`).

```sh
git clone --depth 1 https://github.com/DaveGamble/cJSON.git upstream/cjson

# Run the real Makefile while recording every compile and archive step into ./cap-cjson
C2BLOOD_CAPTURE_DIR="$PWD/cap-cjson" make -C upstream/cjson CC=c2blood-cc AR=c2blood-ar libcjson.a

# Turn the capture into ports/cjson/recipe.json and initialize packages/cjson/package.blood
c2blood import \
  --capture ./cap-cjson \
  --name cjson \
  --target libcjson.a \
  --recipe ./ports/cjson \
  --dest ./packages/cjson \
  --exports cJSON_Parse,cJSON_PrintUnformatted,cJSON_Delete \
  --allow-unverified

# Ask c2blood which runtime modules are missing
c2blood analyze ./ports/cjson --suggest
```

`analyze --suggest` reports 4 unresolved calls (`__isinfd`, `__isnand`, `fabs`, `sscanf`) and prints:

```text
Add runtime module(s) ["math", "scan"] -> "runtime": ["core", "text", "math", "scan"]
```

Update `"runtime"` in `ports/cjson/recipe.json` to `["core", "text", "math", "scan"]`, then build:

```sh
c2blood build ./ports/cjson --dest ./packages/cjson
```

Write `packages/cjson/api.blood` (note that `cJSON_Parse` and `cJSON_PrintUnformatted` work on NUL-terminated C strings, which `cjson.mem.alloc_str` and `cjson.mem.read_cstr` handle safely):

```blood
namespace cjson

@derive(Copy, Eq)
pub enum Error { InvalidJson, NoMemory, Runtime }

pub fn minify(input: str) -> str fails { Error } {
    provide { cjson.code.call.All } {
        let vm = machine()
        let sp = vm.sp
        defer vm.leave(sp)

        let .Some(src) = cjson.mem.alloc_str(mut vm, input) else { fail .NoMemory }
        defer vm.free(src)

        let node = vm.cJSON_Parse(src) catch { cjson.mem.Thrown { .. } => { fail .Runtime } }
        if node == 0u32 { fail .InvalidJson }
        defer { vm.cJSON_Delete(node) catch { cjson.mem.Thrown { .. } => {} } }

        let printed = vm.cJSON_PrintUnformatted(node) catch { cjson.mem.Thrown { .. } => { fail .Runtime } }
        if printed == 0u32 { fail .NoMemory }
        defer vm.free(printed)

        let .Some(out) = cjson.mem.read_cstr(vm, printed, 1048576u64) else { fail .Runtime }
        out
    }
}

test "cjson parses and minifies JSON" {
    assert minify("{ \"name\": \"blood\", \"items\": [ 1, 2, 3 ] }")? == "{\"name\":\"blood\",\"items\":[1,2,3]}"
}
```

Run verification and tests:

```sh
c2blood test ./ports/cjson --dest ./packages/cjson
```

### 3. Multi-file `./configure` library with a generated header, kept zero-permission (zlib)

Larger C libraries run `./configure` (or CMake/Meson) to generate headers before compiling many `.c` files into one static library. Here, `zlib`'s `./configure --static` generates `zconf.h`, and `make` compiles 15 `.c` files into `libz.a`. Passing `AR=c2blood-ar ARFLAGS=rcs` on `make` ensures macOS uses `c2blood-ar` instead of `libtool` so `--target libz.a` works identically on macOS and Linux.

```sh
git clone --depth 1 https://github.com/madler/zlib.git upstream/zlib
(cd upstream/zlib && ./configure --static)

C2BLOOD_CAPTURE_DIR="$PWD/cap-zlib" \
  make -C upstream/zlib CC=c2blood-cc AR=c2blood-ar ARFLAGS=rcs libz.a

c2blood import \
  --capture ./cap-zlib \
  --name zlib \
  --target libz.a \
  --recipe ./ports/zlib \
  --dest ./packages/zlib \
  --exports compress2,uncompress,compressBound \
  --allow-unverified

c2blood analyze ./ports/zlib --suggest
```

`c2blood import` stages the generated `zconf.h` and all 15 `.c` files automatically. When `analyze --suggest` runs, it shows that all 11 core compression files resolve cleanly with zero OS permissions—only the 4 optional `.gz` file-wrapper files (`gzclose.c`, `gzlib.c`, `gzread.c`, `gzwrite.c`) call POSIX `open`/`read`/`write`/`close`.

To keep `zlib` strictly zero-permission (`caps: []`) for in-memory compression, remove those four `gz*.c` entries from `"units"` in `ports/zlib/recipe.json`, then build:

```sh
c2blood build ./ports/zlib --dest ./packages/zlib
```

Write `packages/zlib/api.blood` (note that `compressBound` is a pure calculation that `c2blood` proves cannot trap, so Blood lets you call it directly without `catch`):

```blood
namespace zlib

@derive(Copy, Eq)
pub enum Error { CompressFailed, DecompressFailed, NoMemory, Runtime }

pub fn compress(input: [u8]) -> Vec<u8> fails { Error } {
    provide { zlib.code.call.All } {
        let vm = machine()
        let sp = vm.sp
        defer vm.leave(sp)

        let bound = vm.compressBound(input.len().to_u32())
        let .Some(src) = zlib.mem.alloc_bytes(mut vm, input) else { fail .NoMemory }
        defer vm.free(src)
        let .Some(dst) = zlib.mem.alloc_zeroed(mut vm, 1u32, bound) else { fail .NoMemory }
        defer vm.free(dst)
        let .Some(len_ptr) = zlib.mem.alloc_zeroed(mut vm, 1u32, 4u32) else { fail .NoMemory }
        defer vm.free(len_ptr)
        vm.set_u32(len_ptr, bound)

        let rc = vm.compress2(dst, len_ptr, src, input.len().to_u32(), 6i32) catch {
            zlib.mem.Thrown { .. } => { fail .Runtime }
        }
        if rc != 0i32 { fail .CompressFailed }

        let out_len = vm.u32(len_ptr).to_u64()
        let .Some(bytes) = zlib.mem.read_bytes(vm, dst, out_len, bound.to_u64()) else { fail .Runtime }
        bytes
    }
}

pub fn decompress(input: [u8], expected_len: u64) -> Vec<u8> fails { Error } {
    provide { zlib.code.call.All } {
        let vm = machine()
        let sp = vm.sp
        defer vm.leave(sp)

        let .Some(src) = zlib.mem.alloc_bytes(mut vm, input) else { fail .NoMemory }
        defer vm.free(src)
        let cap = if expected_len == 0u64 { 1u32 } else { expected_len.to_u32() }
        let .Some(dst) = zlib.mem.alloc_zeroed(mut vm, 1u32, cap) else { fail .NoMemory }
        defer vm.free(dst)
        let .Some(len_ptr) = zlib.mem.alloc_zeroed(mut vm, 1u32, 4u32) else { fail .NoMemory }
        defer vm.free(len_ptr)
        vm.set_u32(len_ptr, expected_len.to_u32())

        let rc = vm.uncompress(dst, len_ptr, src, input.len().to_u32()) catch {
            zlib.mem.Thrown { .. } => { fail .Runtime }
        }
        if rc != 0i32 { fail .DecompressFailed }

        let out_len = vm.u32(len_ptr).to_u64()
        let .Some(bytes) = zlib.mem.read_bytes(vm, dst, out_len, expected_len) else { fail .Runtime }
        bytes
    }
}

test "zlib roundtrip in pure Blood" {
    let msg = b"hello pure blood zlib hello pure blood zlib hello pure blood zlib"
    let zipped = compress(msg)?
    assert zipped.len() < msg.len()
    assert decompress(zipped.view_of(), msg.len())?.view_of() == msg
}
```

```sh
c2blood test ./ports/zlib --dest ./packages/zlib
```

*Using CMake or Meson instead of `./configure`?* The capture workflow is identical: configure a static library build (`C2BLOOD_CAPTURE_DIR="$PWD/cap" CC=c2blood-cc AR=c2blood-ar cmake -S upstream/foo -B build-foo -DBUILD_SHARED_LIBS=OFF && cmake --build build-foo`) and run `c2blood import --capture ./cap ...`. Any headers generated inside `build-foo/` are automatically isolated under `ports/<name>/src/__generated/`. If you already have a `compile_commands.json` file, you can also pass it directly (`c2blood import build-foo/compile_commands.json --name foo --dest ./packages/foo`).

### 4. Opting into real OS permissions for disk I/O (zlib `.gz` files)

Examples 1–3 all produced `caps: []` packages that can only touch memory buffers. If you want a translated C library to open real files on disk (or use the clock, randomness, environment, sockets, or stdio), `c2blood` and Blood require three explicit opt-ins so OS access never sneaks in silently:

1. Enable the matching `os_*` runtime module in `recipe.json` (here, `"os_fs"`).
2. Declare the matching permission in `package.blood` (here, `caps: [.Fs]`). If an existing `package.blood` still says `caps: []`, `c2blood build` will refuse to compile until you add `.Fs`.
3. Mark the Blood wrapper functions with `needs { std.sys.Fs }` (and call `vm.finalize()` on exit so host-owned file handles always close deterministically).

Reusing the `./cap-zlib` capture from Example 3—this time keeping all 15 units including `gz*.c`—import a second package named `zlib_fs` exporting `gzopen`, `gzwrite`, `gzread`, and `gzclose`:

```sh
c2blood import \
  --capture ./cap-zlib \
  --name zlib_fs \
  --target libz.a \
  --recipe ./ports/zlib_fs \
  --dest ./packages/zlib_fs \
  --exports gzopen,gzwrite,gzread,gzclose \
  --allow-unverified
```

Edit `ports/zlib_fs/recipe.json` to enable `"os_fs"` and define `NO_STRERROR` (which `zlib`'s `gzread.c` uses when `strerror` is omitted):

- Set `"runtime": ["core", "text", "os_fs"]`
- Append `{ "op": "define", "name": "NO_STRERROR" }` to `"macro_ops"`

Grant filesystem permission in `packages/zlib_fs/package.blood` and build:

```blood
Package {
    name: "zlib_fs"
    version: "0.1.0"
    caps: [.Fs]
}
```

```sh
c2blood build ./ports/zlib_fs --dest ./packages/zlib_fs
```

Write `packages/zlib_fs/api.blood` to write and read real `.gz` files on disk, verifying the `0x1f 0x8b` gzip file header:

```blood
namespace zlib_fs

@derive(Copy, Eq)
pub enum Error { OpenFailed, IoFailed, NoMemory, Runtime }

pub fn write_gzip(path: str, data: [u8]) needs { std.sys.Fs } fails { Error } {
    provide { zlib_fs.code.call.All } {
        let vm = machine()
        defer { vm.finalize() catch { zlib_fs.mem.Thrown { .. } => {} } }
        let sp = vm.sp
        defer vm.leave(sp)

        let .Some(p_path) = zlib_fs.mem.alloc_str(mut vm, path) else { fail .NoMemory }
        defer vm.free(p_path)
        let .Some(p_mode) = zlib_fs.mem.alloc_str(mut vm, "wb") else { fail .NoMemory }
        defer vm.free(p_mode)
        let .Some(p_data) = zlib_fs.mem.alloc_bytes(mut vm, data) else { fail .NoMemory }
        defer vm.free(p_data)

        let gz = vm.gzopen(p_path, p_mode) catch { zlib_fs.mem.Thrown { .. } => { fail .Runtime } }
        if gz == 0u32 { fail .OpenFailed }

        let written = vm.gzwrite(gz, p_data, data.len().to_u32()) catch { zlib_fs.mem.Thrown { .. } => { fail .Runtime } }
        let rc = vm.gzclose(gz) catch { zlib_fs.mem.Thrown { .. } => { fail .Runtime } }
        if written.to_u64() != data.len() || rc != 0i32 { fail .IoFailed }
    }
}

pub fn read_gzip(path: str, max_bytes: u32) -> Vec<u8> needs { std.sys.Fs } fails { Error } {
    provide { zlib_fs.code.call.All } {
        let vm = machine()
        defer { vm.finalize() catch { zlib_fs.mem.Thrown { .. } => {} } }
        let sp = vm.sp
        defer vm.leave(sp)

        let .Some(p_path) = zlib_fs.mem.alloc_str(mut vm, path) else { fail .NoMemory }
        defer vm.free(p_path)
        let .Some(p_mode) = zlib_fs.mem.alloc_str(mut vm, "rb") else { fail .NoMemory }
        defer vm.free(p_mode)
        let .Some(buf) = zlib_fs.mem.alloc_zeroed(mut vm, 1u32, max_bytes) else { fail .NoMemory }
        defer vm.free(buf)

        let gz = vm.gzopen(p_path, p_mode) catch { zlib_fs.mem.Thrown { .. } => { fail .Runtime } }
        if gz == 0u32 { fail .OpenFailed }

        let n = vm.gzread(gz, buf, max_bytes) catch { zlib_fs.mem.Thrown { .. } => { fail .Runtime } }
        let rc = vm.gzclose(gz) catch { zlib_fs.mem.Thrown { .. } => { fail .Runtime } }
        if n < 0i32 || rc != 0i32 { fail .IoFailed }

        let .Some(bytes) = zlib_fs.mem.read_bytes(vm, buf, n.to_u64(), max_bytes.to_u64()) else { fail .Runtime }
        bytes
    }
}

test "zlib_fs writes and reads real .gz files on disk" {
    provide { std.sys.Host } {
        let dir = std.r#test.TempDir.new_in("/tmp", "c2blood_zlib_gz_")?
        defer dir.close_quiet()
        let path = dir.join("sample.gz")?

        let msg = b"written to disk by translated zlib!"
        write_gzip(path, msg)?

        let raw = std.sys.Fs.read(path)?
        assert raw.len() > 2u64 && raw.view_of()[0u64] == 0x1fu8 && raw.view_of()[1u64] == 0x8bu8

        assert read_gzip(path, 1024u32)?.view_of() == msg
    }
}
```

```sh
c2blood test ./ports/zlib_fs --dest ./packages/zlib_fs
```

Any downstream Blood package that imports `zlib_fs` must explicitly grant `.Fs` in its `Dep { name: "zlib_fs", ..., caps: [.Fs] }` entry—otherwise Blood refuses to compile the caller.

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

- [docs/porting.md](docs/porting.md) — complete porting walkthrough (`c2blood-cc`/`c2blood-ar`, `import`, `schema: 2` manifests, `oracle.json`, and `tools/repro.py`)
- [docs/compatibility.md](docs/compatibility.md) — frozen `v1.0` compatibility contract, capability matrix, fault codes, and exclusion list
- [docs/production-spec.md](docs/production-spec.md) — canonical engineering specification across milestones `v0.2` through `v1.0` and post-`v1.0` plans
- [docs/upstream-blood-watch.md](docs/upstream-blood-watch.md) — upstream Blood feature requests (shared atomic memory, range locks, SIMD, Blood-Clang)
- [docs/frontend-ir.md](docs/frontend-ir.md) — Clang frontend seam and normalized syntax-tree representation
- [docs/troubleshooting.md](docs/troubleshooting.md) — common error diagnostics and fixes
- [REPORT.md](REPORT.md) — detailed verification ledger, benchmarks, and release procedure
- [PROVENANCE.md](PROVENANCE.md) — source provenance, licensing details, and upstream notices

`c2blood` itself (compiler, runtime, freestanding headers, driver, and fixtures) is [MIT licensed](LICENSE). The optional `sort` and `scan` modules retain their [BSD-3-Clause notice](notices/BSD-3-Clause-UCB.txt), and the optional `fnmatch` and `getopt` modules retain their [musl 1.2.6 notice](notices/musl.txt). Translated upstream C libraries keep their own licenses copied into each package's `generated/` directory.

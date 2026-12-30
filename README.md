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

**Requirements:** [Blood](https://github.com/anomalyco/blood) `0.0.26`, Clang (tested with Apple Clang 17 on macOS arm64 and Linux x86_64/arm64), and `otool` (macOS) or `ldd` (Linux). Standard-library Python 3.9+ is only needed for recording build commands (`c2blood import --run`) and running native C comparison tests.

### 1. Install `c2blood`

Install a prebuilt standalone binary (macOS arm64, Linux x86_64, Linux arm64 — verifies `SHA256SUMS` and installs into `~/.local/bin`; pass `--from-dir DIR` for offline installs):

```sh
curl -fsSL https://raw.githubusercontent.com/Steven-N/c2blood/main/install.sh | sh
```

Or build and install from a cloned checkout with `./dev install` (use `--dir DIR` to choose another destination).

### 2. Follow the linear porting workflow

Every end-user `c2blood` command runs in order from setup through testing (every subcommand also supports `--json` for machine-readable output):

1. **`c2blood doctor`** — confirm `blood 0.0.26`, `clang`, and bundled assets are ready.
2. **`c2blood import`** *(existing C project, header-only `.h` file, `.c` folder, or `compile_commands.json`)* — generates `ports/<name>/recipe.json` and `packages/<name>/package.blood` automatically, including pure runtime modules (`text`, `math`, `scan`, etc.) and any upstream `LICENSE` file. Pass `--run "<build cmd>"` to record a `Makefile`, `./configure`, CMake, or Meson build automatically. *(Or run `c2blood init <name>` to create a tiny self-contained starter project from scratch.)*
3. **`c2blood fetch`** *(only if your recipe downloads a remote archive)* — download and SHA-256-verify pinned upstream tarballs.
4. **`c2blood analyze <recipe> --suggest`** *(optional)* — dry-run check before writing files; flags unresolved symbols and suggests runtime modules (add `--apply` to apply pure runtime modules directly to `recipe.json`).
5. **`c2blood build <recipe> --dest <pkg>`** — translate the C files and atomically update `<pkg>/generated/` without touching your handwritten Blood files.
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

Real C libraries do not all look the same, so the flags you pass to `c2blood import` depend on how the upstream project is packaged and whether it touches the operating system. Four complete, runnable walkthroughs are shown below—each starting from `git clone` of a real upstream repository and ending with a passing `c2blood test`—because together they cover the four situations you will actually run into:

| # | Library | Why this variation is included | Permissions |
| --- | --- | --- | --- |
| 1 | **QOI** (single-header image codec) | Header-only library with no `.c` files and no build system; shows pointing `c2blood import` directly at a `.h` file with `-D` macros so `c2blood` generates the implementation unit, struct layout constants, license notice, and `recipe.json` automatically. | `caps: []` |
| 2 | **cJSON** (`Makefile` JSON library) | Shows `c2blood import --run "make ..."` recording an existing `Makefile` build automatically, why upstream optimization/PIC flags need `--allow-unverified`, and automatic detection of pure runtime modules (`math`, `scan`). | `caps: []` |
| 3 | **zlib** (multi-file `./configure` library) | Shows a 15-file C library whose `./configure` script generates a header (`zconf.h`) before `make` runs, and using `--exclude` to drop optional file-I/O source files (`gz*.c`) so pure compression keeps `caps: []`. | `caps: []` |
| 4 | **zlib `.gz` files** (OS disk I/O) | Contrasts directly with #3: keeps `gz*.c` and shows opting into real filesystem permissions with `--runtime os_fs` (which writes `caps: [.Fs]` into `package.blood`) and `needs { std.sys.Fs }` in your Blood wrapper. | `caps: [.Fs]` |

In all four examples, you never write stub `.c` files, edit `recipe.json`, or edit `package.blood` by hand—the only file you write is `packages/<name>/api.blood` (your Blood API and tests). All four can be run one after another in the same empty directory without colliding, and every generated package includes `<pkg>.mem.*` marshaling helpers (`alloc_bytes`, `alloc_str`, `alloc_zeroed`, `read_bytes`, `read_cstr`) to safely move data between Blood and guest memory.

### 1. Single-header C library with no build system (QOI)

Many small C libraries (`qoi`, `stb_*`, `miniz`, `yyjson`) ship as a single `.h` file with no `.c` files and no `Makefile`. Because all of the C code inside `qoi.h` is guarded behind `#ifdef QOI_IMPLEMENTATION`, you point `c2blood import` directly at `qoi.h` and pass `-D QOI_IMPLEMENTATION` (plus `-D QOI_NO_STDIO` to leave out optional file I/O). `c2blood` automatically generates the `.c` stub, copies `LICENSE`, extracts C struct field offsets (`qoi.code.layout.*`), writes `recipe.json`, and creates `packages/qoi/package.blood` with `caps: []`:

```sh
git clone --depth 1 https://github.com/phoboslab/qoi.git upstream/qoi

c2blood import ./upstream/qoi/qoi.h \
  --name qoi \
  -D QOI_IMPLEMENTATION \
  -D QOI_NO_STDIO \
  --exports qoi_encode,qoi_decode \
  --dest ./packages/qoi

c2blood build ./ports/qoi --dest ./packages/qoi
```

*(If you want to inspect the generated C function signatures and struct layout constants before writing `api.blood`, run `c2blood scaffold ./ports/qoi --dest ./packages/qoi` to view `packages/qoi/api.scaffold.blood`, then delete or rename it so Blood does not compile two wrappers in the same package. For a plain folder of `.c` files with no build system, pass the folder directly: `c2blood import ./upstream/mylib --name mylib --dest ./packages/mylib`.)*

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

### 2. `Makefile` C library with automatic build recording and runtime discovery (cJSON)

When an upstream repository already has a `Makefile`, pass `--run "make ..."` to `c2blood import`. `c2blood` runs the build, watches which `.c` files and flags go into `libcjson.a`, and generates `ports/cjson/recipe.json` automatically. Two common real-world details happen here:

- Upstream `Makefile`s routinely pass flags like `-fPIC` or `-fstack-protector-strong` that alter C preprocessor macros. Strict import rejects those by default so nothing changes silently; pass `--allow-unverified` to accept them.
- `cJSON` calls `fabs`, `isnan`, `isinf`, and `sscanf`, which live in optional pure runtime modules. `c2blood import` detects them automatically and enables `"math"` and `"scan"` in `recipe.json` while keeping `caps: []` (zero OS permissions).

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
```

Write `packages/cjson/api.blood` (`cjson.mem.alloc_str` and `cjson.mem.read_cstr` handle NUL-terminated C strings safely):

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

Larger C libraries run `./configure` (or CMake/Meson) to generate platform headers before compiling many `.c` files into one static library. Here, `zlib`'s `./configure --static` generates `zconf.h`, and `make libz.a` compiles 15 `.c` files. Four of those files (`gz*.c`) are an optional `.gz` file-I/O wrapper; passing `--exclude "gz*.c"` drops them during import so the remaining 11 compression files build as a strictly zero-permission (`caps: []`) package:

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

*Using CMake or Meson instead of `./configure`?* Pass the build command to `--run` the same way: `c2blood import ./upstream/foo --name foo --run "cmake -S . -B build -DBUILD_SHARED_LIBS=OFF && cmake --build build" --target libfoo.a --dest ./packages/foo`. Any headers generated inside `build/` are isolated automatically. If you already have a `compile_commands.json` file, pass it directly: `c2blood import build/compile_commands.json --name foo --dest ./packages/foo`.

### 4. Opting into real OS permissions for disk I/O (zlib `.gz` files)

Examples 1–3 all produced `caps: []` packages that can only touch memory buffers. `c2blood` never turns on OS permissions automatically: when you *do* want a translated C library to open real files on disk (or use the clock, randomness, environment, sockets, or stdio), pass `--runtime <module>` explicitly (here `--runtime os_fs`). `c2blood import` writes the matching `caps: [.Fs]` into `packages/zlib_fs/package.blood`, and Blood requires your wrapper functions to declare `needs { std.sys.Fs }` (calling `vm.finalize()` on exit so host-owned file handles always close cleanly).

Using the already-configured `upstream/zlib` checkout from Example 3—this time keeping all 15 files including `gz*.c` and defining `-D NO_STRERROR` (which `zlib` uses when `strerror` is omitted):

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

- [docs/porting.md](docs/porting.md) — complete porting walkthrough (`c2blood import`, `schema: 2` manifests, `oracle.json`, and `tools/repro.py`)
- [docs/compatibility.md](docs/compatibility.md) — frozen `v1.0` compatibility contract, capability matrix, fault codes, and exclusion list
- [docs/production-spec.md](docs/production-spec.md) — canonical engineering specification across milestones `v0.2` through `v1.0` and post-`v1.0` plans
- [docs/upstream-blood-watch.md](docs/upstream-blood-watch.md) — upstream Blood feature requests (shared atomic memory, range locks, SIMD, Blood-Clang)
- [docs/frontend-ir.md](docs/frontend-ir.md) — Clang frontend seam and normalized syntax-tree representation
- [docs/troubleshooting.md](docs/troubleshooting.md) — common error diagnostics and fixes
- [REPORT.md](REPORT.md) — detailed verification ledger, benchmarks, and release procedure
- [PROVENANCE.md](PROVENANCE.md) — source provenance, licensing details, and upstream notices

`c2blood` itself (compiler, runtime, freestanding headers, driver, and fixtures) is [MIT licensed](LICENSE). The optional `sort` and `scan` modules retain their [BSD-3-Clause notice](notices/BSD-3-Clause-UCB.txt), and the optional `fnmatch` and `getopt` modules retain their [musl 1.2.6 notice](notices/musl.txt). Translated upstream C libraries keep their own licenses copied into each package's `generated/` directory.

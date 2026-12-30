# Porting a C Library (`v1.0` Guide)

`c2blood` runs either as a standalone installed binary (recommended for external Blood workspaces) or directly inside a `c2blood` checkout (`./c2blood`). Installing via `install.sh` or `./dev install` places `c2blood` alongside the build-capture wrappers `c2blood-cc` and `c2blood-ar` (defaulting to `~/.local/bin`, override with `--dir DIR`). A standalone binary embeds all five split asset groups (runtime modules, freestanding C headers, pinned `musl 1.2.6` libc sources, capture wrappers, and the stdlib-only Python oracle harness) and stores caches in `$XDG_CACHE_HOME/c2blood` (`~/.cache/c2blood`) or `$C2BLOOD_STATE`. Checkout runs read repository assets directly and default to `<checkout>/.local/`, with repository-only demos, benchmarks, upgrade trials, asset bundling, and source installs under `./dev`.

Always port reviewed C sources. Clang, translated guest code, and native comparison harnesses execute with your local permissions.

---

## 1. End-to-End `v1.0` Porting Workflow

`c2blood --help` lists all nine end-user porting commands in the exact order you run them:

`doctor` -> `init` / `import` -> `fetch` -> `analyze` -> `build` -> `scaffold` -> `verify` -> `test`

Start with `c2blood doctor` to confirm Blood `0.0.26`, Clang, the frozen `wasm32-ilp32-ld64-v1` target profile, and embedded assets are healthy.

### Step 1: Import the Upstream Project (`c2blood import`)

Point `c2blood import` directly at your C project—whether it uses a build system (`--run`), a single header-only `.h` file, a plain folder of `.c` files, or an existing `compile_commands.json`:

```sh
# Build system (Make, ./configure, CMake, Meson): c2blood runs and records the build automatically
c2blood import ./upstream/mylib \
  --name mylib \
  --run "cmake -S . -B build -DBUILD_SHARED_LIBS=OFF && cmake --build build" \
  --target libmylib.a \
  --dest ./packages/mylib \
  --json

# Header-only library (generates the stub .c file, layouts, and recipe.json automatically)
c2blood import ./upstream/myhdr/myhdr.h --name myhdr -D MYHDR_IMPLEMENTATION --dest ./packages/myhdr

# Plain directory of .c/.h files with no build system
c2blood import ./upstream/small --name small --exclude "tests/*" --dest ./packages/small
```

`c2blood import` automatically detects and enables pure zero-permission runtime modules (`text`, `math`, `scan`, `control`, etc.), copies top-level upstream `LICENSE` files into `"notices"`, and initializes `<dest>/package.blood` (including matching `caps: [...]` when you explicitly pass `--runtime os_*`). Pass `-D NAME[=VAL]` to add preprocessor defines, `--exclude <GLOB>` to omit optional source files, and `--layout <HEADER>` to generate struct offset constants.

*(Advanced: if you need to record a build in a separate CI step before running `import`, the bundled `c2blood-cc` and `c2blood-ar` wrappers can be invoked with `C2BLOOD_CAPTURE_DIR=./cap CC=c2blood-cc AR=c2blood-ar ...` and imported later via `c2blood import --capture ./cap ...`. Override the underlying tools with `C2BLOOD_REAL_CC` or `C2BLOOD_REAL_AR` if needed.)*

Importer v2 enforces four strict soundness checks before writing `recipe.json`:

1. **Exact ordered options:** Compiler flags, `macro_ops` (`-D`/`-U`), `include_paths` (`-I`, `-isystem`, `-iquote`, `-idirafter`), and repeated `forced_includes` (`-include`, `-imacros`) are preserved in exact order without deduplication. `-Wp,...` and `-Xpreprocessor` options are parsed before warning filters so preprocessor flags are never dropped. Unsound ABI flags (`-funsigned-char`, `-fshort-enums`, `-fpack-struct*`, `-fshort-wchar`, `-fms-extensions`, `-pthread`) fail closed with `E_UNSUPPORTED_FLAG`, and preprocessor-affecting flags (`-O*`, `-ffreestanding`, `-fPIC`/`-fPIE`, `-fstack-protector*`) are rejected in trusted mode rather than silently discarded.
2. **Multi-context ABI verification:** Importer v2 probes every distinct preprocessing context independently using read-only `_Static_assert` checks against `wasm32-ilp32-ld64-v1` (32-bit ILP32 application binary interface: 32-bit `int`, `long`, and pointers, plus 8-byte `long double`; checking `SIZEOF_*`, `HAVE_LONG_DOUBLE`, `HAVE_INT128`, `HAVE_MMAP`, `HAVE_FORK`, `WORDS_BIGENDIAN`). If a pre-generated `config.h` encodes host LP64 (64-bit `long` and pointers) sizes, import fails closed with `E_ABI_MISMATCH` rather than injecting unsound post-include `#undef` overrides. Regenerate the upstream config for 32-bit ILP32 or pass `--allow-unverified` (which records `"trusted_import": false` in the translation report).
3. **Generated-file isolation:** Build-generated headers and sources captured from the build root (override with `--generated-root DIR`) are copied strictly under `src/__generated/` with verified SHA-256 digests. Native differential oracle staging preserves unmodified generated files separately from translated-only recipe overlays (`extra` and `patches`).
4. **Opt-in integer-constant macro recovery:** By default `macro_recovery` is `"off"` so builds never probe Clang for macros. Pass `--macro-recovery explicit --recover FOO,BAR` to `c2blood import` (or `c2blood scaffold`) to verify named macros in a Clang integer-constant-expression (`enum`/`_Static_assert`) and `_Generic` context across all translation units, reject context-dependent builtins (`__COUNTER__`, `__LINE__`, `__FILE__`, `__DATE__`, `__TIME__`) anywhere in the expansion, and freeze exact typed Blood literals into `src/__generated/macros.json` (emitted as `c2gen.macros` at build time).

If one source file is compiled with multiple incompatible flag sets, pass `--target <artifact>` so Importer v2 selects the exact variant linked into that archive or library (failing closed with `E_AMBIGUOUS_VARIANT` on unresolved conflicts; `--variant first` is available for exploration and sets `"trusted_import": false`).

### Step 2: Review (Optional) and Build

`c2blood import` already enables missing pure runtime modules and discovers candidate exports automatically. To inspect unresolved symbols or apply pure runtime modules after manual changes, run `c2blood analyze --apply`, then build and scaffold:

```sh
c2blood analyze ./ports/mylib --apply --json
c2blood build ./ports/mylib --dest ./packages/mylib --json
c2blood scaffold ./ports/mylib --dest ./packages/mylib --json
```

`build` checks a fresh candidate package with `blood check` and atomically replaces only `<dest>/generated/`, preserving your handwritten Blood files at the package root. `scaffold` writes a starter wrapper at `api.scaffold.blood` (never overwriting `api.blood`), wired with exported C signatures, `<namespace>.code.layout` constants, and recovered `c2gen.macros` constants.

When writing your own `api.blood` wrapper, follow these `v1.0` rules:

- Store the guest machine (`mylib.mem.Cx`) inside a private struct field, initialize via `machine()`, and check `ctx.fault()` (`Option<FaultInfo>`) whenever a guest call traps or returns an unexpected error. If the C library defines static constructors, handle initialization failure snapshots from `Context.new()`.
- Check `ctx.vm.is_terminal()` before re-entering a reused instance and call `ctx.vm.finalize()` on explicit close so `atexit` handlers, static destructors, and host-owned `HostResources` OS handles close deterministically.
- Remember that pointers and `size_t` are `u32` guest offsets. Validate lengths before converting, copy bytes across the boundary with `vm.m.copy_from_slice(...)`, verify returned ranges against `vm.brk` and `vm.fault`, pair each `vm.malloc` with `defer vm.free(p)`, and return owned Blood values (`.to_vec()` or `std.text.from_utf8_slice`). Never read raw OS descriptors from guest memory; in `v1.0`, authoritative OS handles live exclusively on host `Cx.res: HostResources`.
- Add public headers to `layouts` (or `public_headers` + `"auto_layouts": true`) so `c2blood` emits exact `<namespace>.code.layout` struct sizes, alignments, field offsets, and enum constants instead of hardcoding offsets.

### Step 3: Verify and Run Differential Tests (`oracle.json` or Custom Oracles)

`c2blood` supports two complementary differential verification paths against native Clang:

1. **Declarative `oracle.json` (`schema: 1`):** Place an `oracle.json` beside `recipe.json` declaring public functions, exact buffer lengths, directions (`in`, `out`, `inout`), nullability, ownership (`caller`, `callee`, `borrowed`), alias groups, `errno` checks (`ignore`, `compare`, `zero`), and `cross_check` mode (`boundary` default, or opt-in `trace`). Every pointer parameter and return value must declare an explicit length; missing lengths, variadics, callbacks, unions by value, bitfields, or ownership conflicts fail closed with `E_ORACLE_*` before code generation. Validate and generate deterministic C and Blood boundary harnesses with:

```sh
python3 -B tools/oracle_gen.py --validate ./ports/mylib/oracle.json
python3 -B tools/oracle_gen.py --generate ./ports/mylib/oracle.json --out ./work/oracle --package mylib
```

2. **Custom Python differential script (`"oracle"` in `recipe.json`):** Add `"oracle": "oracle/check_mylib.py"` (recipe-relative `.py` file, no `..`, absolute paths, or symlinks). Define `suite(src, package, full)` returning a non-empty JSON-serializable metric dictionary. Use `native`, `signature`, `Driver`, and `compare` from the bundled `harness` module:
   - `native(...)` compiles the unmodified original C files in `src` (before `patches`, `support`, or `extra`) with `clang -O3`, or with `-O1 -fsanitize=address,undefined -fno-sanitize-recover=all` in an isolated subprocess when `C2BLOOD_UBSAN=1` is set. On hosts where `long double` differs from binary64, follow the binary64 reference-oracle rules in [docs/production-spec.md](production-spec.md) Section 2.4 (`-mlong-double-64 -ffp-contract=off` and `double` across `ctypes`).
   - Pair your Blood probe at `<recipe_dir>/tests/harness/mylib.blood` (`namespace verify`, `State.new()`, `State.invoke(op, arg, data)`) with `Driver("mylib", package)`. `Driver` communicates over the bidirectional **`C2R2`** binary wire protocol (36-byte structured fault/exception headers, 64 MiB payload cap, 45 s timeout) and checks host linkage.

Run freshness verification and the full test loop:

```sh
c2blood verify ./ports/mylib --dest ./packages/mylib --json
c2blood test ./ports/mylib --dest ./packages/mylib --json
c2blood test --full ./ports/mylib --dest ./packages/mylib --json
```

### Step 4: Debug Mismatches with `tools/repro.py`

Whenever `Driver` observes a differential mismatch, guest fault, crash, or timeout, it writes a self-contained, owner-only (`0700`/`0600`) **`c2blood-failure-bundle-v1`** directory under `<state>/build/failures/<group>/<id>/`. The driver runs a 3-trial determinism check, binary-searches the shortest failing prefix `k`, tests the single failing record, and when stateful context is required runs bounded order-preserving delta debugging (`ddmin`, up to 200 trials). If a probe crashes mid-buffer, `manifest.json` records `committed_record_count` and `unknown_failing_index: true` alongside the full `batch.bin` rather than guessing an index.

Validate bundle integrity or replay the minimized artifact in a fresh process:

```sh
python3 -B tools/repro.py --verify-only <state>/build/failures/<group>/<id>
python3 -B tools/repro.py <state>/build/failures/<group>/<id>
```

---

## 2. Quick Local Walkthrough (`answer`)

Inside a `c2blood` checkout, you can run the full cycle offline on the tiny local [recipes/answer/recipe.json](../recipes/answer/recipe.json) recipe:

```sh
./c2blood analyze answer
./c2blood build answer
./c2blood verify answer
./c2blood test answer
```

```json
{
  "package": "answer",
  "namespace": "answer",
  "files": ["answer.c"],
  "units": [{"path": "answer.c"}],
  "exports": ["answer"],
  "runtime": ["core"]
}
```

Its complete handwritten wrapper ([catalog/packages/answer/api.blood](../catalog/packages/answer/api.blood)):

```blood
namespace answer

pub fn calculate(x: i32) -> i32 {
    provide { answer.code.call.All } {
        let vm = machine()
        vm.answer(x)
    }
}

test "reads initialized static values" {
    assert calculate(2) == 42
}
```

To verify a downstream Blood consumer binary in an isolated workspace with linkage auditing:

```sh
./dev consumer mydemo myport
```

If you modify `runtime/`, `include/`, `notices/`, `tools/wrappers/`, or the bundled oracle harness files inside a checkout, run `./dev bundle-assets` to refresh the five split files (`compiler/src/assets_rt.blood`, `assets_inc.blood`, `assets_musl.blood`, `assets_wrappers.blood`, and `oracle_assets.blood`; legacy `assets.blood` is removed and rejected by `tools/release.py`) before running `./dev install`.

---

## 3. `recipe.json` Manifest Reference (`schema: 1` and `schema: 2`)

Omitting `"schema"` or setting `"schema": 1` selects the v1 key allowlist; `"schema": 2` unlocks `v0.2`–`v1.0` options. Unknown keys fail closed with `E_RECIPE`; unsupported schema numbers fail with `E_SCHEMA`. Paths are relative to the staged source root unless noted; absolute paths, `..` traversal, symlinks, and duplicate JSON keys are rejected.

| Field | Schema | Type / Domain | Meaning |
| --- | :---: | --- | --- |
| `schema` | `1 \| 2` | `1` or `2` (default `1`) | Selects manifest allowlist (`1` rejects schema-2 fields). |
| `package`, `namespace` | `1` | `[a-z][a-z0-9_]*` | Blood package name and namespace prefix (`namespace` defaults to `package`). |
| `source` | `1` | Lock key | Optional archive key in `sources.lock.json`; omit for local `src/` files. |
| `files` | `1` | Non-empty `[rel_path \| glob]` | Staged source and header files (`*` crosses `/`; every pattern must match a regular file). |
| `units` | `1` | Non-empty `[unit_obj]` | Compiled C units: `path`, optional unique `name`, `flags`, `includes`, `defines`, `isolate`, plus schema-2 `include_paths`, `forced_includes`, `macro_ops`. |
| `defines`, `includes`, `flags` | `1` | Object / `[path]` / `[flag]` | Common preprocessor macros, include directories, and allowed compiler flags (preceding per-unit options). Cannot combine `defines` and `macro_ops` on the same object. |
| `exports` | `1` | Non-empty `[ident]` | Required C definitions asserted at link time. |
| `runtime` | `1` | `[module_name]` | Always includes `core`. Pure modules: `text`, `scan`, `math`, `sort`, `control`, `capture`, `stdio`, `time`, `wchar`, `st_pthread`, `dl`, `fnmatch`, `getopt` (requires `stdio \| os_stdio \| capture`). OS modules: `os_clock` (`.Clock`), `os_random` (`.Random`), `os_env` (`.Env`), `os_fs` (`.Fs`), `os_net` (`.Net`), `os_stdio` (`.Fs`, `.Stdio`), `os_process` (`.Process`). |
| `notices`, `layouts`, `extra`, `support`, `patches`, `oracle` | `1` | *(existing v1 contracts)* | License texts copied to `generated/`; layout headers for `<ns>.code.layout`; translation-only C files from recipe `src/`; custom `rt` Blood files (e.g., `host.blood`); exact single-match JSON byte patches; recipe-relative `.py` oracle script. |
| `single_threaded_atomics`, `compact_memory`, `prune_unexported`, `step_budget`, `debug_safety` | `1` | `bool` (default `false`) | Opt-in single-threaded scalar atomics; 16 MiB growable guest backing; export-rooted dead-code pruning; cooperative loop fuel; null-page and semantic `const` read-only write trapping plus heap poisoning. |
| `alloc_canary` | `2` | `bool` (default `false`) | Authoritative `AllocMeta` tracking and 24-byte redzone/guard trailers (`FAULT_CANARY`). |
| `alloc_quarantine` | `2` | `u32` (`0..=4096`, default `0`) | Host-owned first-in, first-out (FIFO) free quarantine depth (valid with or without `alloc_canary`). |
| `stack_size` | `2` | `u32` (`65536..=67108864`, 4 KiB-aligned, default `8388608`) | Coordinated guest shadow-stack size shifting `STACK_HI` and `DATA_LO` across runtime, linker, allocator, and units. |
| `macro_ops` | `2` | `[{op:"define",name,value} \| {op:"undefine",name}]` | Exact ordered `-D`/`-U` sequence at common or unit level (mutually exclusive with `defines` on the same object). |
| `include_paths` | `2` | `[{path, kind:"i"\|"system"\|"quote"\|"idirafter"}]` | Ordered include search directories appended after legacy `includes`. |
| `forced_includes` | `2` | `[{path, kind:"include"\|"imacros"}]` | Ordered `-include` and `-imacros` files preserved without deduplication. |
| `public_headers` | `2` | `[rel_path]` | Public headers consumed by `scaffold`, `oracle.json`, and boundary cross-checks. |
| `generated` | `2` | `[{path, origin, root, kind, sha256}]` | Captured generated files strictly under `src/__generated/` (`kind`: `"source"`, `"header"`, or `"macro_constants"`); SHA-256 verified before build and hashed into `unit-cache-v2`. |
| `macro_recovery` | `2` | `"off" \| "explicit"` (default `"off"`) | `"off"` never probes Clang at build time; `"explicit"` verifies `src/__generated/macros.json`. |
| `auto_layouts` | `2` | `bool` (default `false`) | Opt-in layout probing from `public_headers`. |
| `dl_symbols`, `dl_plugins` | `2` | `[ident]` / `{name: [ident]}` | Compile-time static `dl` symbol allowlist and named plugin tables rooted via `link-v2`. |

### Allowed Flags, Patches, and Pin Updates

Accepted compiler flags are `-std=c99`, `-std=c11`, `-std=c17`, `-std=gnu99`, `-std=gnu11`, `-std=gnu17`, `-fwrapv`, `-fno-strict-aliasing`, `-fno-math-errno`, `-Wno-deprecated-declarations`, and `-Wno-unknown-pragmas`. Every CLI subcommand supports `--json`, returning `{ "ok": true, "schema": 1, ... }` on exit `0` (except `c2blood doctor --json`, which exits `1` when `"healthy": false`) and `{ "ok": false, "schema": 1, "error": { "code": "E_...", "message": "...", "hint": "...", "details": {} } }` on failure with empty stderr.

To test a small translation-only patch without altering the original C tree or native oracle staging, reference a recipe-relative JSON array of `{ "file", "before", "after", "reason" }` entries in `"patches"` (each `"before"` byte sequence must match exactly once):

```json
[
  {
    "file": "answer.c",
    "before": "{4, 7}",
    "after": "{5, 7}",
    "reason": "exercise patch staging"
  }
]
```

To upgrade a pinned upstream archive, keep the existing lock entry in `sources.lock.json`, add the new pin, stage it with `./c2blood fetch myport --source NEWKEY`, and trial it in an isolated output directory via `./dev update myport NEWKEY --full`. Inspect updated sources, notices, and any patch contexts before switching `"source"` in `recipe.json` and re-running `build`, `verify`, and `test`.

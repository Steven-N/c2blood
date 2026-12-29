# Adding a library

You can run `c2blood` either as a standalone installed binary (recommended for external workspaces) or directly from a `c2blood` checkout. Install a prebuilt standalone binary with `install.sh` (or build one from a checkout with `./c2blood install`, defaulting to `~/.local/bin/c2blood`, override with `--dir DIR`). A standalone binary embeds `runtime/`, `include/`, `notices/`, and the stdlib-only Python oracle harness, keeping caches and scratch builds in `$XDG_CACHE_HOME/c2blood` (`~/.cache/c2blood`) or `$C2BLOOD_STATE`. Checkout runs (`./c2blood`) read assets directly from the repo and default to `<c2blood>/.local/` (also overridable via `C2BLOOD_STATE`). Use reviewed sources. Clang, the translated code and native test libraries all process your inputs with your privileges.

## Start in an external Blood workspace

After installing `c2blood` onto `PATH`, scaffold a working recipe and package wrapper inside your own Blood workspace directory:

~~~sh
c2blood init mylib
c2blood analyze ./ports/mylib
c2blood build ./ports/mylib --dest ./packages/mylib
c2blood test ./ports/mylib --dest ./packages/mylib
c2blood verify ./ports/mylib --dest ./packages/mylib
~~~

Use `--recipe DIR` and `--dest DIR` with `init` to choose custom locations. External recipes may place their own `sources.lock.json` beside `recipe.json` for pinned upstream tarballs; `c2blood fetch ./ports/mylib` verifies and stages those archives under your `c2blood` state `inputs/` directory. Subsequent `build --dest` runs preserve your handwritten files and atomically swap only `generated/`. To add native C vs Blood differential tests in an external workspace, set `"oracle": "oracle/check_mylib.py"` in `recipe.json` (see [Native comparison extension](#native-comparison-extension) below) — `c2blood test ./ports/mylib --dest ./packages/mylib` extracts the bundled oracle harness into your state directory and runs it with no `c2blood` checkout required.

If you edit `runtime/`, `include/`, `notices/`, or the bundled oracle harness files (`tools/common.py`, `tools/harness.py`, `tools/checks.py`, `tools/inputs.py`, `tests/harness/main.blood`) inside a `c2blood` checkout, run `./c2blood bundle-assets` to refresh `compiler/src/assets.blood` and `compiler/src/oracle_assets.blood` before running `./c2blood install` (verified automatically by `blood test` and `./ci`).

## Learn the complete loop with one small recipe

~~~sh
./c2blood analyze answer
./c2blood build answer
./c2blood test answer
./c2blood verify answer
~~~

[answer.c](../recipes/answer/src/answer.c) defines an initialized array and a function. The [recipe](../recipes/answer/recipe.json) has no archive, so the paths are relative to its own src directory.

~~~json
{
  "package": "answer",
  "namespace": "answer",
  "files": ["answer.c"],
  "units": [{"path": "answer.c"}],
  "exports": ["answer"],
  "runtime": ["core"]
}
~~~

The [handwritten package file](../catalog/packages/answer/api.blood) supplies the public function and its test. A first build creates package.blood and a generated subdirectory. Subsequent builds check a fresh candidate and replace only generated. The following is the complete wrapper.

~~~blood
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
~~~

## Port a new upstream

1. Choose a new lowercase key, for example myport. Create recipes/myport/recipe.json. Use the same package and namespace for the first attempt. List the C files and headers needed together. Put one entry in units for each compiled source. List required C definitions in exports. Use defines for upstream feature selection. A single-header library can be its own translation unit with an implementation macro, as in the [QOI recipe](../recipes/qoi/recipe.json).
2. For a tar.gz distribution add an entry to [sources.lock.json](../sources.lock.json) with an immutable key, HTTPS url, top-level directory root, lowercase sha256 and a verification note. Check the digest against the publisher where possible. Record a locally observed pin as such. Add the key in the recipe's source field, and include copyright and license texts in both files and notices. Stage once with the fetch command below. An already staged archive in .local/inputs/KEY.tar.gz is rehashed. For small reviewed local sources, omit source and supply files in recipes/myport/src.
3. Run the initial commands. The analysis uses the full translator and linker without installing output. Build reports the static image and complete generated tree digests. Generated files live at catalog/packages/myport/generated. Inspect code_unit_*.blood for the actual signatures. Keep every handwritten file at package level, outside generated.

~~~sh
./c2blood fetch myport
./c2blood analyze myport
./c2blood build myport
~~~

4. Add catalog/packages/myport/api.blood using your namespace. For stateful work put the context in a private field of type myport.mem.Cx. Construct it with machine(). If there are C constructors, handle myport.mem.Thrown on initialization too. Wrap calls with the generated layer as above. A method with a fails clause needs a question mark and a catch or a matching fails declaration. Convert guest exceptions to your own error type.
5. Pointers and size_t are u32. Check sizes before converting, bound both input and output and check each allocation. Copy input with vm.m.copy_from_slice(p.to_u64(), bytes, 0, bytes.len()). For C strings explicitly append a zero and define a policy for embedded zeroes. Use vm.u32(p), vm.set_u32(p, value), vm.i32(p) and corresponding widths for little-endian fields. Add public headers to `layouts` in `recipe.json` to emit `<namespace>.code.layout` constants (`size_<T>`, `align_<T>`, `<T>_<field>`, and enum values) rather than hardcoding target offsets. Verify a returned range against vm.brk and check vm.fault. Return an owned slice copy using .to_vec() or decode with std.text.from_utf8_slice. Save vm.sp and defer vm.leave(sp) for exceptional exits. Pair each vm.malloc with defer vm.free(p). Follow upstream ownership rules for returned pointers. The [block wrapper](../catalog/packages/lz4/blocks.blood) and [tree parser](../catalog/packages/cjson/api.blood) show the patterns.
6. Place Blood tests beside the wrapper. Include invalid input, recovery and resource reuse. Add a trusted native test module as described below. Build again to check wrapper compatibility, run both corpus sizes and verify deterministic generation. A named extra output stays in .local/exports/trial. Use a fresh name when changing the wrapper.

~~~sh
./c2blood build myport
./c2blood test myport
./c2blood test --full myport
./c2blood verify myport
./c2blood build --out trial myport
~~~

7. For a consumer, create catalog/examples/mydemo/package.blood and main.blood. The workspace includes packages/* and examples/*. The entry should exercise the public API and fail with a nonzero exit status on a wrong result. See the [block example](../catalog/examples/blocks/main.blood). The isolated check copies only the example and listed packages, checks dependencies and links, runs Blood tests and executes the result.

~~~blood
Package {
    name: "mydemo"
    entry: "mydemo.main"
    caps: [.Stdio]
    deps: [Dep { name: "myport", source: .Path { path: "../../packages/myport" }, caps: [] }]
}
~~~

~~~sh
./c2blood consumer mydemo myport
~~~

## Native comparison extension

Differential tests compare the translated Blood package against the original C source compiled natively with Clang, using only reviewed, project-owned Python scripts (stdlib only, Python 3.9+). Keep oracle code separate from `build` and from the package you distribute.

- **External workspaces and standalone binaries:** Add `"oracle": "oracle/check_myport.py"` to `recipe.json`. The path must be relative to the recipe directory, must end in `.py`, and must resolve to an existing regular file with no `..` traversal, absolute paths, or symlinks (`c2blood` never auto-discovers scripts inside downloaded source trees). Running `c2blood test ./ports/myport --dest ./packages/myport` runs `blood check`, `blood test`, and then executes the oracle using the harness bundled inside the standalone binary (extracted on demand to `<state>/oracle/`) or `<checkout>/tools` in checkout mode. When an external recipe omits `"oracle"`, `c2blood test` reports `"oracle": "not configured (external recipe)"`.
- **Built-in catalog ports:** Place the script at `tools/check_myport.py` (or declare `"oracle"` in `recipe.json`). When omitted and no `tools/check_<pkg>.py` file exists, `c2blood test` reports `"oracle": "not configured"`.
- **Oracle contract:** Define `suite(src, package, full)` and return a nonempty JSON-serializable dictionary of metrics (without colliding with `package` or `blood_tests`). The `src` argument is a fresh staging of the original C files before any `patches`, `support`, or `extra` overlays. The `package` argument points to the Blood package under test. `full` is a boolean (`--full`). Use fixed seeds, count rejections separately, and raise on the first unexplained disagreement.
- **Native reference library:** Import `native`, `signature`, `Driver`, and `compare` from `harness`. `native("myport", [src / "unit.c"], ["-DMY_OPTION=1"])` compiles a shared library with `clang -O3` (or trapping UBSan `-O1 -fsanitize=undefined,float-cast-overflow` when `ubsan=True` or `C2BLOOD_UBSAN=1` is set) and returns a `ctypes.CDLL`. Declare exact ctypes result and argument types via `signature(lib, "function", restype, *argtypes)`. Free upstream allocations. For callbacks or macro-only entry points, supply reviewed test-only C glue explicitly. Never silently edit the oracle.
- **Blood probe driver:** Put the Blood harness file at `<recipe_dir>/tests/harness/myport.blood` (or `<checkout>/tests/harness/myport.blood` for catalog ports, or pass `harness_dir=...` to `Driver`) in namespace `verify`. Define `struct State`, `fn State.new() -> Option<State>`, and `fn State.invoke(mut s: State, op: u32, arg: u32, data: [u8]) -> Option<Vec<u8>>` with an explicit `fails` clause for unexpected failures (return `.None` for a defined rejection). Send lists of `(op, arg, bytes)` to `Driver("myport", package)` (pass `caps=[".Stdio", ...]` and `dep_caps=[...]` if the package requires OS capabilities). `Driver` pairs your driver with the bundled `main.blood`, builds a Blood-only probe, checks host linkage, and returns a list of `bytes | None`. Each batch runs in one process with one reusable `State` (64 MiB batch cap, 45 s timeout).
- **Failure capture:** Call `compare("myport", seed, input_bytes, expected, actual)` for each case. Mismatches are saved under `<state>/build/failures`. See the [QOI oracle](../tools/check_qoi.py) and [Blood driver](../tests/harness/qoi.blood). To add a built-in catalog port to aggregate verification, register it in `CATALOG` in `tools/checks.py` and list its example in `ci`.

## Manifest reference

Paths are relative to the staged source root unless indicated. Absolute paths, traversal, symlinks, arbitrary compiler switches and unknown fields are rejected.

| Field | Meaning |
| --- | --- |
| package, namespace | Package name and Blood prefix. Both must match [a-z][a-z0-9_]*. Namespace defaults to the package name. Keep both unique in a consuming workspace. |
| source | Optional archive lock key. Omit for local src files. |
| files | Nonempty list of relative paths or patterns. The * wildcard matches any characters, including directory separators. Each pattern must match a regular file. |
| units | Objects with path and optional name (defaults to file stem), flags, includes, defines and isolate. The latter prefixes the definitions of a standalone test program. Use a unique name for each unit. |
| defines, includes, flags | Macro object, list of include directories and list of flags. Common options precede unit options. Use the allowlist below. The implementation is in [recipe.blood](../compiler/src/recipe.blood). |
| exports | Nonempty list of C definitions required at link time. This field asserts the expected API. External definitions and reachable static functions are translated. |
| runtime | Always include `core`. Pure optional modules: `text` (string/numeric conversions, C locale, `printf` formatting), `scan` (`sscanf`, with `text`), `math`, `sort` (`qsort`), `control` (structured `longjmp` and assertions), `capture` (test-only in-memory output, with `text`), `stdio` (in-memory `FILE*`/`fmemopen`/`open_memstream`, with `text`), `time` (pure UTC calendar helpers), `wchar`, and `st_pthread` (single-threaded mutex/rwlock/once/key stubs). Opt-in capability-gated OS modules: `os_clock` (`.Clock`), `os_random` (`.Random`), `os_env` (`.Env`), `os_fs` (`.Fs`), `os_net` (`.Net` — POSIX TCP/UDP IPv4/IPv6 sockets, Unix domain sockets/`socketpair`, `poll`/`select`, `getaddrinfo`/DNS, `fcntl`/`ioctl`/`getsockopt`/`setsockopt`, backed by `std.sys.{Net, Dns, Poll, Unix}`), and `os_stdio` (`.Fs` + `.Stdio`, with `text`). |
| notices | Paths to upstream license and notice texts copied into the package. |
| layouts | Optional list of staged public C headers whose target struct/union sizes (`size_<T>`), alignments (`align_<T>`), field offsets (`<T>_<field>`) and enum values are emitted into `<namespace>.code.layout`. Synthetic system headers are excluded and Blood keywords receive a trailing underscore. |
| oracle | Optional recipe-relative `.py` script defining `suite(src, package, full)` for native C vs Blood differential testing during `c2blood test` (works in both external workspaces with a standalone binary and checkout mode). Must stay inside the recipe directory with no `..`, absolute paths, or symlinks. |
| extra | Extra source files from the recipe's src directory, only on the translation side. |
| support | Portable Blood runtime files relative to the recipe. Use namespace rt. A host.blood file may provide per-context Host state and its pure Host.new() constructor. See [Lua's callback](../recipes/lua/host.blood). |
| patches | Recipe-relative JSON files. Each is an ordered list of objects with file, before, after and reason. Exact byte matches must occur once. Only scratch copies change. |

### Flags and substitutions

The default dialect is GNU C11. Use one of `-std=c99`, `-std=c11`, `-std=c17`, `-std=gnu99`, `-std=gnu11` or `-std=gnu17`. Additional accepted options are `-fwrapv`, `-fno-strict-aliasing`, `-fno-math-errno`, `-Wno-deprecated-declarations` and `-Wno-unknown-pragmas`. These are frontend flags. They do not request native optimization. Use ordinary C identifiers for macros. Values can be JSON integers or strings containing letters, digits, underscores, spaces, quotes, dots, arithmetic signs and parentheses. Paths may contain spaces. No path segment can be empty, begin with a dash or be a dot or double dot.

In a disposable copy of the `answer` recipe, add `"patches": ["values.json"]`. Give `values.json` these contents.

~~~json
[
  {
    "file": "answer.c",
    "before": "{4, 7}",
    "after": "{5, 7}",
    "reason": "exercise patch staging"
  }
]
~~~

This changes `calculate(2)` from 42 to 49 in the translated copy. The [negative suite](../tools/negative.py) actually builds that separate output and tests the changed result. It also verifies that the original C file, unrelated files and installed package remain intact. No catalog port uses this mechanism.

A successful build returns one JSON line per recipe. Compare `image_sha256` for linked data and `tree_sha256` for the generated tree, including its ledger. The ledger covers the recipe, each staged input after patches, patch files, compiler sources, driver, runtime, headers, versions and emitted files. Hashes exclude the handwritten wrapper. A new `--out` directory copies that wrapper from the installed package. A pre-existing output keeps its own wrapper. Choose a new destination after editing wrappers.

## Update a pin

Keep the old lock entry and add the new one. Stage via `./c2blood fetch myport --source NEWKEY` and use `./c2blood update myport NEWKEY --full`. This creates a separate trial and runs the existing tests with the same wrappers. Inspect the new sources and notices, then change source in recipe.json and repeat build, test and verify to adopt it. A change in a patch's context requires review. Existing generated folders have an ownership ledger and hashes. Preserve handwritten files outside that folder.

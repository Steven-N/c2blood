# Adding a library

You can run `c2blood` either as a standalone installed binary (recommended for external workspaces) or directly from a `c2blood` checkout. Install a standalone binary with `./c2blood install` (defaults to `~/.local/bin/c2blood`, override with `--dir DIR`); it embeds `runtime/`, `include/`, and `notices/` and keeps caches and scratch builds in `$XDG_CACHE_HOME/c2blood` (`~/.cache/c2blood` or `$C2BLOOD_STATE`). Checkout runs (`./c2blood`) read assets directly from the repo and keep state in `<c2blood>/.local/`. Use reviewed sources. Clang, the translated code and native test libraries all process your inputs with your privileges.

## Start in an external Blood workspace

After installing `c2blood` onto `PATH`, scaffold a working recipe and package wrapper inside your own Blood workspace directory:

~~~sh
c2blood init mylib
c2blood analyze ./ports/mylib
c2blood build ./ports/mylib --dest ./packages/mylib
c2blood test ./ports/mylib --dest ./packages/mylib
c2blood verify ./ports/mylib --dest ./packages/mylib
~~~

Use `--recipe DIR` and `--dest DIR` with `init` to choose custom locations. External recipes may place their own `sources.lock.json` beside `recipe.json` for pinned upstream tarballs; `c2blood fetch ./ports/mylib` verifies and stages those archives under your `c2blood` state `inputs/` directory. Subsequent `build --dest` runs preserve your handwritten files and atomically swap only `generated/`.

If you edit `runtime/`, `include/`, or `notices/` inside a `c2blood` checkout, run `./c2blood bundle-assets` to refresh `compiler/src/assets.blood` before running `./c2blood install` (verified automatically by `blood test` and `./ci`).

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

Only project-owned test code belongs in tools/check_myport.py. The test command loads its suite function when present. It reports "oracle" as "not configured" when no such file exists. Keep this separate from build and from the package you distribute.

- Define a function with signature suite(src, package, full). Return a nonempty dictionary of metrics. The src argument is a fresh staging of the original files before any patches, support or extra files. The package argument identifies the exact Blood package under test, including an alternate release. full is a boolean. Use fixed seeds, count rejections separately, and raise on the first unexplained disagreement.
- Import native, signature, Driver and compare from harness. native("myport", [src / "unit.c"], ["-DMY_OPTION=1"]) returns a ctypes library built at -O3. Declare the exact ctypes result and argument types via signature(lib, "function", restype, *argtypes). Free upstream allocations. For callbacks or macro-only entry points, supply reviewed test-only C glue explicitly. Never silently edit the oracle.
- Put the test driver in tests/harness/myport.blood in namespace verify. Define struct State, fn State.new() returning Option<State>, and fn State.invoke(mut s: State, op: u32, arg: u32, data: [u8]) returning Option<Vec<u8>> with an explicit fails clause for unexpected failures. Use .None for a defined rejection. Send lists of (op, arg, bytes) to Driver("myport", package). It builds the Blood-only probe and returns a list of bytes or None. Each batch gets one process and one reusable State. Limit batches to 64 MiB including 12 bytes of framing per request. The runner enforces a 45-second timeout per batch.
- Call compare("myport", seed, input_bytes, expected, actual) for each case. Failures are saved to .local/build/failures. See the [QOI oracle](../tools/check_qoi.py) and [Blood driver](../tests/harness/qoi.blood). To add a port to aggregate verification, register it in CATALOG in tools/checks.py and list its example in ci. The release rehearsal uses the same catalog list.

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
| runtime | Always include core. Add text for string and numeric conversions, C locale and printf formatting, scan for sscanf with text, math for the implemented math subset, sort for qsort, control for structured longjmp and assertions, or capture with text for test-only in-memory output. |
| notices | Paths to upstream license and notice texts copied into the package. |
| layouts | Optional list of staged public C headers whose target struct/union sizes (`size_<T>`), alignments (`align_<T>`), field offsets (`<T>_<field>`) and enum values are emitted into `<namespace>.code.layout`. Synthetic system headers are excluded and Blood keywords receive a trailing underscore. |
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

# c2blood 0.1.0-rc.2

Translate reviewed C libraries into self-contained Blood packages. `c2blood` itself is [MIT licensed](LICENSE) (with retained BSD-3-Clause notices on the optional `sort` and `scan` runtime modules). This release candidate includes LZ4, QOI, cJSON, Lua and stb_rect_pack. The compiler and in-memory runtime are Blood. A Python driver stages pinned files, runs Clang's JSON frontend, checks the result and installs the generated code.

## Start here

From this directory, run

~~~sh
./c2blood job
~~~

The [application](catalog/examples/job/main.blood) reads a JSON job, runs trusted Lua with a Blood callback, paints and encodes a QOI image, then transfers it through checksummed LZ4 frames. A successful run rebuilds the app as needed and prints

~~~text
320x192 RGBA, Lua seed 131. 245760 bytes -> QOI 92886 -> LZ4 frame 34336. Pixels and metadata verified.
~~~

The package sources and static images are already here. The demo works offline without a C source archive or translator build. Use `./c2blood demo` for a [tiny block consumer](catalog/examples/blocks/main.blood). It passes the original length to the decoder because raw LZ4 omits it.

**Tested prerequisites** are macOS 15.4.1 on Apple Silicon, Blood 0.0.24, Xcode Command Line Tools with Apple Clang 17.0.0 and Python 3.9.6. No Python packages are needed. Use the system tools including `otool` and `time`. The driver looks for `blood` on PATH and in `~/.blood/bin`. Set `C2BLOOD_BLOOD` and `C2BLOOD_CLANG` to absolute executable paths to override discovery. The CLI finds the project from its own path and puts private state under `.local/`. Use a writable checkout or extracted archive.

## Take one package

Copy a complete directory from [catalog/packages](catalog/packages) into your Blood workspace. Include it in your workspace members and add a path dependency with `caps: []` as in [blocks/package.blood](catalog/examples/blocks/package.blood). Keep the generated directory, handwritten wrapper and notices together. The examples show the public interfaces.

| [Raw blocks](catalog/examples/blocks) | [Image](catalog/examples/image) | [JSON tree](catalog/examples/tree) | [Lua coroutine](catalog/examples/script) | [Sprite placement](catalog/examples/sprites) |
| --- | --- | --- | --- | --- |
| LZ4 | QOI + LZ4 | cJSON | Lua | stb_rect_pack |

To build the combined example in an empty temporary workspace, inspect its linkage and run the package tests, use

~~~sh
./c2blood consumer job cjson lua qoi lz4
~~~

## Regenerate and verify

The [smallest recipe](recipes/answer/recipe.json) works with no downloads. Follow the [porting guide](docs/porting.md) to add another library.

~~~sh
./c2blood analyze answer
./c2blood build answer
./c2blood test answer
./c2blood verify answer
~~~

For the upstream catalog, `fetch` is the only command that uses the network. It uses curl over HTTPS to download missing [locked archives](sources.lock.json), then checks SHA-256. For an offline run, place each archive at `.local/inputs/<lock-key>.tar.gz` first. Existing files are rechecked. The full suite uses all nine pins.

~~~sh
./c2blood fetch --all
./c2blood analyze lz4 qoi
./c2blood build answer lz4 qoi cjson lua atlas
./c2blood verify answer lz4 qoi cjson lua atlas
./c2blood test lz4 qoi
./ci smoke
./ci full
~~~

`analyze` runs through linking. `build` checks a fresh candidate before swapping its `generated/` directory. `verify` compares freshly generated hashes with installed files. `test` first verifies freshness, then runs Blood and native differential tests where configured. `./ci smoke` covers the catalog and examples. `./ci full` adds conformance, deliberate failures, larger native comparisons, stress and both update trials. Results go to `.local/smoke.json` or `.local/full.json` on success.

Run either update trial without changing your installed packages, or reproduce the performance measurements.

~~~sh
./c2blood update lz4 lz4-1.9.4 --full
./c2blood update cjson cjson-1.7.18 --full
./c2blood bench blocks
./c2blood bench job
./c2blood bench build
~~~

Read [the report](REPORT.md) for test counts, limitations, costs and the release procedure. See [compatibility](docs/compatibility.md), [troubleshooting](docs/troubleshooting.md) and [source and license provenance](PROVENANCE.md) before adopting a package. Use trusted inputs and bounded scripts. Each guest reserves just over 4 GiB of virtual address space. The runtime provides no hostile-code isolation. Translated upstream libraries keep their own upstream licenses.

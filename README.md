# c2blood

Translate small C libraries into standalone Blood packages. The compiler and portable runtime are written in Blood. A Python driver stages checked inputs, runs Clang, validates a candidate and swaps in its generated files. Each package carries its own address space, callback table, static data and in-memory runtime. The catalog is a private v0.1 candidate in development.

## Try the checked-in code

On the tested host (Apple Silicon, macOS 15.4.1), use Blood 0.0.24, Xcode Command Line Tools with Clang 17, and Python 3.9 or later. The driver looks for `blood` on PATH or in the standard per-user Blood installation. Set `C2BLOOD_BLOOD` and `C2BLOOD_CLANG` to absolute executables to override detection. No Python packages are needed.

```sh
./c2blood job
./c2blood demo
```

The first command runs [a trusted JSON image job](catalog/examples/job/main.blood) using cJSON, Lua, QOI and LZ4 frames. It checks the recovered bytes, pixel metadata and isolated callback state. The second builds the [block consumer](catalog/examples/blocks/main.blood) from checked-in Blood and reports a verified 65 → 16 → 65 byte round trip. It requires no downloads or translation step. The [image example](catalog/examples/image/main.blood) combines two packages. To consume one package in a different workspace, copy its whole directory under `catalog/packages`, add it to your workspace members and declare a path dependency as in the example's package.blood. Keep `caps: []` on the dependency.

## Rebuild and verify

Fetch uses curl and HTTPS. It verifies SHA-256 before accepting a source archive. If the locked archives already exist in `.local/inputs`, the same command checks them offline.

```sh
./c2blood fetch --all
./c2blood analyze lz4
./c2blood build answer lz4 qoi cjson lua atlas
./c2blood verify answer lz4 qoi cjson lua atlas
./ci smoke
```

`build` checks a complete candidate before replacing only `generated/`. `verify` compares fresh output without replacing anything. `test` runs Blood tests and the catalog's native comparisons. `./ci negative` exercises failures in a disposable project. The larger suite uses the alternate releases and Lua test archive staged by fetch --all.

```sh
./c2blood consumer job cjson lua qoi lz4
./c2blood update lz4 lz4-1.9.4
./c2blood update cjson cjson-1.7.18
./ci full
./c2blood bench job
./c2blood bench
```

Update is a trial in `.local/exports`. Review it, change the recipe source pin to adopt the new release, then rebuild and verify. No command automatically changes your pins. Benchmarking builds native test code from the original release and translated code from the catalog. Consumer builds exclude native references.

Start with [the tiny recipe](recipes/answer/recipe.json), [its C source](recipes/answer/src/answer.c) and [the wrapper](catalog/packages/answer/api.blood). Read [the porting guide](docs/porting.md) before accepting new C code. Use only reviewed local inputs and trusted scripts. The tool offers no security boundary.

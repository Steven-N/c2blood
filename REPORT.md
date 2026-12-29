# c2blood 0.1.0-rc.2 Release Report

This report records the verified engineering results, exact reproduction commands, test counts, performance measurements, library porting costs, limitations, and release procedure for the `c2blood 0.1.0-rc.2` candidate.

`c2blood` itself (compiler, runtime, headers, driver, generated support templates, and standalone fixtures) is [MIT licensed](LICENSE), with retained BSD-3-Clause notices on the optional `sort` and `scan` runtime modules ([notices/BSD-3-Clause-UCB.txt](notices/BSD-3-Clause-UCB.txt)). Translated upstream C libraries retain their own upstream licenses.

## Tested environment

All measurements and verifications were executed on a single host configuration; Linux (`ldd`, `/usr/bin/time -v`, `renameat2`) and Windows growable-memory paths exist in code but have not been tested on those hosts.

| Component | Exact version |
| --- | --- |
| Operating system | macOS 15.4.1 (build 24E263), Apple Silicon (`arm64`) |
| Blood toolchain | `blood 0.0.24 (store vintage #e480e909)` |
| C frontend / native oracle compiler | `Apple clang version 17.0.0 (clang-1700.0.13.5)` |
| Driver runtime | Native Blood CLI (`compiler/src/cli.blood`, bootstrapped by `./c2blood`); `Python 3.9.6` (stdlib only) for differential tests & benchmarks in `tools/` |
| Platform inspection tools | `/usr/bin/otool`, `/usr/bin/time` |

## Milestone ledger

| Milestone | Status | Key evidence |
| --- | --- | --- |
| **M1 — LZ4 block proof** | **Passed** | Unmodified LZ4 1.10.0 block codec behind owned Blood API; isolated consumer `blocks` links only `/usr/lib/libSystem.B.dylib`; 2,400 valid + 7,203 rejection differential cases, 0 mismatches. |
| **M2 — Reusable tool** | **Passed** | Blood translator + in-memory `caps: []` runtime + native Blood CLI (`c2blood`); deterministic builds verified across fresh directories; `c2blood init`, external recipes (with optional sibling `sources.lock.json`), and `--dest PATH` external workspace builds; declarative `"layouts"` target ABI emission (`<ns>.code.layout`); 91 strict CLI negative checks + external-init/post-failure/patch/wildcard checks; simultaneous multi-package use proven. |
| **M3 — New library (QOI)** | **Passed** | Pinned QOI (`ffb2d2c`) with `QOI_IMPLEMENTATION=1`, `QOI_NO_STDIO=1`, `-std=c99`, zero patches; ~1 min from recipe to round-trip; 2,200 valid + 1,650 malformed + 550 truncated cases, 0 mismatches; combined `image` consumer (QOI + LZ4). |
| **M4 — Evidence & repeatability** | **Passed** | 20 standalone C fixtures (1 excluded); LZ4 1.10.0→1.9.4 and cJSON 1.7.19→1.7.18 update trials with unchanged wrappers; paired native/Blood benchmarks; clean-room offline README rehearsal in an unrelated directory with spaces. |
| **M5 — Breadth & composition** | **Passed** | Five independent upstream libraries (`lz4` blocks+frames, `qoi`, `cjson`, `lua`, `atlas`); four composed simultaneously in `job` (wrong callback layer rejected at compile time); fifth port (`stb_rect_pack` 1.02) completed from frozen `four-ports` (`b056412`) in 2m07s with zero patches and zero tool changes. |
| **M6 — Local RC verification** | **Passed** | 2,048 generated C programs (6,144 comparisons) + 201/220 public `c-testsuite` + 20 standalone + 11 ABI/regression + 21 compiler tests + 500-record (2,508-check) cross-opt ABI layout fuzzer (`tools/abi_fuzz.py`); 45,039 library differential cases (0 mismatches); 16,384-cycle five-library stress test; compiler & runtime performance suite (LZ4 decode up to +183%, QOI decode -65.4% / encode -42.2%, Lua VM -50.5%, incremental single-unit build 437 ms / no-op check 1.7 ms); 19 compiler/runtime safety & semantics bugs closed; reproducible MIT-licensed archive rehearsed offline. |

## Exact commands and outcomes

Run all commands from the unpacked repository root. `fetch` is the only command that contacts the network; when archives are staged at `.local/inputs/<lock-key>.tar.gz`, every command runs completely offline (`BLOOD_OFFLINE=1`).

| Command | Purpose | Verified outcome |
| --- | --- | --- |
| `./c2blood job` | Build and run four-package composed application | Prints `320x192 RGBA, Lua seed 131. 245760 bytes -> QOI 92886 -> LZ4 frame 34336. Pixels and metadata verified.` |
| `./c2blood demo` | Build and run minimal LZ4 block consumer | Prints `LZ4 block: 65 -> 16 -> 65 bytes, verified` |
| `./c2blood consumer job cjson lua qoi lz4` | Isolated clean-workspace build, test, linkage check | 125 inputs, 25 passing tests, `/usr/lib/libSystem.B.dylib` only, wrong-layer refusal verified |
| `./c2blood fetch --all` | Download or re-verify all 9 pinned source archives | Verifies SHA-256 of every archive in [sources.lock.json](sources.lock.json) |
| `./c2blood build answer lz4 qoi cjson lua atlas` | Regenerate and type-check all six catalog packages | Deterministic `image_sha256` and `tree_sha256`; atomic `generated/` swap |
| `./c2blood verify answer lz4 qoi cjson lua atlas` | Confirm installed `generated/` trees match fresh generation | Exit 0; byte-identical across fresh output trees |
| `./ci smoke` | Quick offline verification of compiler, ABI, catalog, consumers | Writes `.local/smoke.json`; exit 0 |
| `./ci full` | Full offline verification (adds conformance, 93 negative checks, full differential corpora, stress, both upgrades) | Writes `.local/full.json` matching [evidence/full.json](evidence/full.json); exit 0 |
| `./ci conformance` | Compiler unit tests, ABI, 20 standalone, 201 public C, 2,048 generated C | Writes `.local/conformance.json`; exit 0 |
| `./ci negative` | 93 strict CLI failure checks + external init/dest, standalone binary, unit cache, recovery, patch, and wildcard checks | Writes `.local/negative.json`; exit 0 |
| `PYTHONPATH=tools python3 -B tools/abi_fuzz.py` | Offline seeded ABI layout fuzzer vs Clang `wasm32` across `--opt 0` and `--opt 3` | 500 random records, 2,508 layout checks, 0 mismatches |
| `./ci stress` | 3-trial memory & recovery check at 128 / 4,096 / 16,384 cycles | Writes `.local/stress.json`; exit 0 |
| `./c2blood update lz4 lz4-1.9.4 --full` | Isolated upgrade/downgrade trial on LZ4 1.9.4 | 0 patches, wrappers unchanged, 3-way version `1.9.4`, 0 mismatches |
| `./c2blood update cjson cjson-1.7.18 --full` | Isolated upgrade/downgrade trial on cJSON 1.7.18 | 0 patches, wrappers unchanged, 3-way version `1.7.18`, 0 mismatches |
| `./c2blood bench blocks` | Native `-O3` vs Blood `--opt 3` LZ4 block throughput | Matches [evidence/blocks-rc.json](evidence/blocks-rc.json) |
| `./c2blood bench job` | Four-package composed job phase timings & RSS | Matches [evidence/job-rc.json](evidence/job-rc.json) |
| `./c2blood bench build` | Warm and single-unit-edit Lua 21-unit regeneration timing | Matches [evidence/build-rc.json](evidence/build-rc.json) |
| `python3 -B tools/conformance.py 3 17 29 33 126` | Replay specific generated C programs by ID | Exit 0 (both throwing and non-throwing signatures exercised) |
| `python3 -B tools/release.py --self-test` | Verify archive scanner and atomic publication logic | `PASS 14 archive scanner and 7 publication checks` |
| `python3 -B tools/release.py --rehearse` | Build reproducible release archive and run full offline clean-room rehearsal | Writes `dist/c2blood-0.1.0-rc.2.tar.gz`, `dist/verification.json`, `dist/SHA256SUMS`; exit 0 |

## Verification ledger

Machine-readable results for the full suite are archived in [evidence/full.json](evidence/full.json).

### Blood package, compiler, ABI, and strictness suites

| Suite | Passed | Failed | Skipped / Excluded | Notes |
| --- | ---: | ---: | ---: | --- |
| Compiler unit tests (`compiler/`) | 21 | 0 | 0 | `blood test` with verdict cache disabled (includes CLI, assets, cache, and `failing_method_calls_in` checks) |
| Target ABI & regression probe (`recipes/abi`) | 11 | 0 | 0 | Cross-unit layout, constructors, varargs, stack sentinel, disjoint 5 MiB VLAs, packed/wide enums, opaque forward declarations, generated `<ns>.code.layout` (incl. bitfield `*_bit`/`*_width`/`*_mask`), C99 inline identity, `setjmp` rest-extent/re-arming/`else`/`volatile`, slab double-free & interior-free detection, `Cx.limit` cap & OOM `qsort`, wide `sscanf`, signed-zero `fmin`/`fmax`, `libm`, packed 1-byte bitfields |
| Offline ABI layout fuzzer (`tools/abi_fuzz.py`) | 500 | 0 | 0 | 2,508 `sizeof`/`_Alignof`/`offsetof` checks across random structs, unions, bitfields, packed/aligned/typedef records vs `clang -target wasm32-unknown-unknown`, verified at `--opt 0` and `--opt 3` |
| Catalog package Blood tests (`answer` 1, `lz4` 8, `qoi` 3, `cjson` 5, `lua` 7, `atlas` 3) | 27 | 0 | 0 | Plus 2 tests in `catalog/examples/job` (29/29 across `catalog/` workspace) |
| Isolated consumer builds (`blocks`, `image`, `tree`, `script`, `sprites`, `job`) | 6 | 0 | 0 | 59 total test executions across isolated builds; every binary links only `/usr/lib/libSystem.B.dylib`; wrong callback layer rejected in `job` |
| Standalone C fixtures (`recipes/standalone`) | 20 | 0 | 1 | Compared against both `-O1 -fsanitize=undefined` and `-O3` native Clang; `except` skipped (requires app-specific exception macros) |
| Public `c-testsuite` (`ctests-5c727565...`) | 201 | 0 | 19 | Compared to published expected output + zero exit + sanitized native; all 19 exclusions classified in [evidence/full.json](evidence/full.json) and [tools/conformance.py](tools/conformance.py) |
| Generated defined-behavior C corpus (`tools/programs.py`) | 2,048 | 0 | 0 | 32 families × 64 unique programs × 3 input salts = 6,144 comparisons (seed `12759296`); native `-O1` UBSan and `-O3` agree on every case |
| Strict CLI failure checks (`tools/negative.py`) | 93 | 0 | 0 | Includes external `init`/`--dest` guards, standalone binary & asset checks, unit cache check, `unsafe-layouts`, `missing-layout`, plus external init round-trip, post-failure preservation, isolated patch staging, and nested wildcard tests |
| Archive scanner & atomic publication (`tools/release.py --self-test`) | 21 | 0 | 0 | 14 synthetic bad-input rejections (allowing `.github/workflows/*.yml`, rejecting hidden/private paths) + 7 staged publication/corruption/retention tests |

### Library-level native differential corpus

| Package (pin) | Valid cases | Invalid / edge cases | Total cases | Decode / record checks | Mismatches | Notable observed behavior |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `lz4` blocks (`lz4-1.10.0`) | 2,400 | 7,203 | 9,603 | 16,803 | 0 | 2,378 distinct payloads; 2,394 byte-identical encodings, 6 valid alternate encodings (seeds `1723247`–`1723267`, step 4); rejections: 2,400 wrong-size, 2,396 undersized, 2,400 truncated, 7 malformed |
| `lz4` frames (`lz4-1.10.0`) | 512 | 2,552 | 3,064 | 4,090 | 0 | Includes independently generated native fixture [tests/fixtures/independent.lz4](tests/fixtures/independent.lz4) |
| `qoi` (`ffb2d2c`) | 2,200 | 2,200 | 4,400 | 8,800 | 0 | All 2,200 encodings byte-identical; 1,650 malformed rejected; 550 truncated end-markers accepted identically by both native and translated decoders (documented in [docs/compatibility.md](docs/compatibility.md)) |
| `cjson` (`cjson-1.7.19`) | 2,500 | 2,500 | 5,000 | 5,000 | 0 | 5,000 distinct documents; compares ordered tree, keys, binary64 bit patterns, and compact UTF-8 output |
| `lua` (`lua-5.5.1`) | 2,425 | 320 | 2,745 | 3,092 | 0 | 25 curated upstream test sections + 2,240 generated valid + 160 coroutines + 320 errors (3,092 records including resets) |
| `atlas` (`stb_rect_pack` 1.02) | 2,560 | 0 | 2,560 | 2,560 | 0 | 1,280 targets × 2 modes (`BottomLeft`, `BestFit`): 1,939 complete, 621 partial; independently verified overlap-free and in-bounds |
| **Primary catalog subtotal** | **12,597** | **14,775** | **27,372** | **40,345** | **0** | All 5 primary native reference dylibs also re-verified under `-O1 -fsanitize=undefined,float-cast-overflow -fsanitize-trap=undefined,float-cast-overflow` with 0 traps and 0 mismatches |
| `lz4` trial (`lz4-1.9.4`) | 2,912 | 9,755 | 12,667 | 20,893 | 0 | Same wrapper, 0 patches; 3-way verified version `1.9.4` (header, unique-path native dylib, Blood) |
| `cjson` trial (`cjson-1.7.18`) | 2,500 | 2,500 | 5,000 | 5,000 | 0 | Same wrapper, 0 patches; 3-way verified version `1.7.18` (header, unique-path native dylib, Blood) |
| **Grand total** | **18,009** | **27,030** | **45,039** | **66,238** | **0** | Zero unexplained mismatches across all supported behavior |

### Long-running recovery and resident memory (`./ci stress`)

Three independent process trials each execute 128, 4,096, and 16,384 interleaved create/call/failure/recovery/close cycles across all five packages (`atlas`, `cjson`, `lua`, `qoi`, `lz4`), asserting 0 mismatches and a maximum RSS delta of 2 MiB between 4,096 and 16,384 cycles. In [evidence/full.json](evidence/full.json):

- 128 cycles: median peak RSS `4,177,920` bytes (3.98 MiB)
- 4,096 cycles: median peak RSS `7,716,864` bytes (7.36 MiB)
- 16,384 cycles: median peak RSS `7,880,704` bytes (7.52 MiB)
- Delta (4,096 → 16,384 cycles): `+163,840` bytes (+160 KiB; well below the 2 MiB limit)

## Catalog effort, footprint, and upstream changes

No catalog package applies a source patch (`patches: []`). Every generated package declares `caps: []` and embeds its relocated static image. All four struct-bearing catalog wrappers (`lz4`, `qoi`, `cjson`, `atlas`) read target struct sizes, field offsets, and enum values from compiler-generated `<ns>.code.layout` constants.

| Package | Upstream & units | C defs | Static image | Package disk size (gen / handwritten) | Source patches | Compiler or runtime work required | Time to first working run |
| --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| `answer` | Local `answer.c` (1 unit) | 1 | 16 B | 59.5 KiB (59.2 / 0.3 KiB) | 0 | Bootstrap proof and minimal recipe | Bootstrap |
| `lz4` | LZ4 1.10.0 (4 units: `lz4.c`, `lz4hc.c`, `xxhash.c`, `lz4frame.c`) | 137 | 4,208 B | 407.0 KiB (392.6 / 14.4 KiB) | 0 | Removed Wireshark patch (`reg_t`/`byU32` not needed for interop); added portable `control` module (`__assert_rtn`) for frames | Initial M1 + M5.1 |
| `qoi` | QOI `ffb2d2c` (1 unit: `qoi.h`) | 2 | 4,096 B | 87.5 KiB (82.2 / 5.3 KiB) | 0 | None (defines `QOI_IMPLEMENTATION=1` on unit, `QOI_NO_STDIO=1`, `-std=c99`) | ~1 min from recipe (~4 min from lookup) |
| `cjson` | cJSON 1.7.19 (1 unit: `cJSON.c`) | 79 | 4,144 B | 255.5 KiB (244.3 / 11.2 KiB) | 0 | Added `scan` (`sscanf`) and `math` runtime subsets; defines `CJSON_NESTING_LIMIT=64` | ~5 min (first translate 1 min, live tree 5 min) |
| `lua` | Lua 5.5.1 (20 core units + local `embed.c`) | 318 | 8,208 B | 906.2 KiB (896.3 / 9.9 KiB) | 0 | Structured zero-test `setjmp`/`longjmp`, 16-byte alignment-only `long double` storage, 6 portable math/C-locale functions, optional per-`Cx` `Host` callback; defines `l_signalT=int`, `LUA_USE_JUMPTABLE=0` | ~7 min to first live Blood eval |
| `atlas` | `stb_rect_pack` 1.02 (1 unit: `stb_rect_pack.h`) | 4 | 4,096 B | 96.6 KiB (91.3 / 5.3 KiB) | 0 | **None** — ported from frozen `four-ports` (`b056412`) using only `docs/porting.md`; only `sources.lock.json` touched among 273 frozen files ([evidence/fifth-port.json](evidence/fifth-port.json)) | 28 s to build, 66 s to passing API tests, 2m07s to 2,560 native comparisons |

**Upstream version trials:** Both `lz4` (`1.10.0` → `1.9.4`) and `cjson` (`1.7.19` → `1.7.18`) regenerated and passed their full differential corpora and isolated consumer tests with **0 source patches** and **unchanged handwritten wrappers**. Earlier pre-fix version checks were invalidated and rerun after discovering macOS `dyld` cached identical dylib paths across same-process loads; each native reference now builds into a unique temporary path and tests assert all three version strings (staged header, native dylib, translated Blood).

## Performance and optimization results

All benchmarks verify decoded output correctness during timing, use warm-ups and multiple measured trials, and report medians.

### LZ4 block throughput (`./c2blood bench blocks`, [evidence/blocks-rc.json](evidence/blocks-rc.json))

256 loops per trial, 2 warm-ups, 7 measured trials; native `clang -O3` vs translated `blood --opt 3`. Native build: `0.64 s`, `105,336 B` binary, `81.6 MiB` build peak RSS. Translated build: `0.76 s`, `219,559 B` binary, `272.1 MiB` build peak RSS.

| Workload | Size | Native enc / dec (MiB/s) | Blood guest enc / dec (MiB/s) | Blood public API enc / dec (MiB/s) | Native / Blood peak RSS | Cold setup native / Blood |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `pattern64k` | 64 KiB | 17,884 / 19,588 | 13,761 / 28,281 | 11,032 / 20,917 | 1.45 / 3.00 MiB | 0.50 µs / 127.8 µs |
| `records64k` | 64 KiB | 2,169 / 8,135 | 1,463 / 6,926 | 1,449 / 6,425 | 1.53 / 2.63 MiB | 7.29 µs / 76.4 µs |
| `random64k` | 64 KiB | 33,138 / 59,332 | 14,864 / 92,642 | 9,756 / 16,628 | 1.52 / 2.58 MiB | 0.17 µs / 80.2 µs |
| `mixed256k` | 256 KiB | 26,758 / 50,505 | 12,866 / 29,311 | 11,501 / 20,148 | 2.11 / 4.02 MiB | 6.33 µs / 75.9 µs |

*Scope note:* Throughput ratios vary sharply with workload compressibility and copy overhead (roughly 0.45×–1.56× of native in preallocated guest calls, lower through the copying public API on incompressible buffers). Do not extrapolate one codec benchmark to general C workloads.

### Four-package composed job (`./c2blood bench job`, [evidence/job-rc.json](evidence/job-rc.json) & [evidence/pairs-final.json](evidence/pairs-final.json))

320×192 RGBA (`245,760` raw bytes → `92,886` QOI bytes → `34,336` LZ4 frame bytes), `--opt 3`, 2 warm-ups, 7 measured trials:

- Build: `1.05 s`, binary `801,108 B`, build peak RSS `482.0 MiB`
- Runtime peak RSS: `4,980,736 B` (**4.75 MiB**) across five simultaneous guests (cJSON, Lua, QOI, LZ4 frame encoder, LZ4 frame decoder), vs **`21,474,836,560 B` (~20.0 GiB)** of demand-backed virtual address space reservation (`5 × 0x100000010` bytes).
- 20-round warm steady-state medians ([evidence/pairs-final.json](evidence/pairs-final.json)): **`690.7 µs`** total (`63.0 µs` setup, `37.9 µs` parse+eval, `64.4 µs` paint, `169.1 µs` QOI encode, `130.0 µs` frame encode, `64.8 µs` frame decode, `145.5 µs` compare+QOI decode). Single cold-start process ([evidence/job-rc.json](evidence/job-rc.json)): `1,043.7 µs` median (`1,937.4 µs` first iteration).

### Profiled optimizations (retained and rejected)

1. **Incremental translation & check pipeline (retained — [evidence/build-before.json](evidence/build-before.json) vs [evidence/build-rc.json](evidence/build-rc.json)):**
   - Content-addressed per-unit AST/lowering cache (`compiler/src/cache.blood`, depfile-verified) plus persistent `blood --db` incremental type-check store (512 MiB auto-prune cap) and content-addressed `check-ok` receipt reduced 21-unit Lua single-unit rebuild (`add pub fn` to `embed.c`) from `3,109.7 ms` (pre-parallel) / `605.2 ms` (unit cache only) down to **`437.1 ms` wall** (`check`: `307.9 ms`, 20/21 unit cache hits). Unchanged/verify rebuilds hit the check receipt in **`1.7 ms`** (`60.0 ms` total wall); pristine cold rebuild is **`1,309.9 ms`**.
2. **Runtime leaf inlining, `.rodata` folding, fixed-width memops, non-capturing `&local` promotion, pure-memory loop slice hoisting, and inline `switch` dispatch (retained — [evidence/pairs-final.json](evidence/pairs-final.json), [evidence/blocks-rc.json](evidence/blocks-rc.json)):**
   - Guided by `blood profile --static` and `--asm` disassembly: promoted hot runtime memory leaves to `@inline(always)`, folded immutable `.rodata` scalars and 4-byte constant unions (`LZ4_isLittleEndian`, `LZ4_skipTrigger`), specialized fixed-width overlap-safe `c2_copy*`/`c2_fill*` and registerized `memcpy(&local, ...)`, promoted non-capturing `&local` scalars (`ip`, `p`) out of guest memory, hoisted `c.m.slice_mut(0, c.mem_len())` once outside pure-memory loops across all 5 packages, and kept label-free `switch` arms inside direct `while true { match }` loops (`luaV_execute` outer flattened pieces `96 → 11`).
   - Verified gains vs pre-optimization `7380e72` baseline:
     - **LZ4 blocks:** `records64k` decode `+183.4%` (`2,444 → 6,926 MiB/s`, `0.27× → 0.85×` native), `pattern64k` decode `+89.4%` (`1.44×` native), `random64k` decode `+27.1%` (`1.56×` native), `records64k` encode `+29.7%`.
     - **QOI & composed job (20 alternating AB/BA pairs, [evidence/pairs-final.json](evidence/pairs-final.json)):** **20/20 pairs faster**; `qoi_encode` **`-42.24%`** (`292.8 → 169.1 µs`), `compare_and_qoi_decode` **`-65.37%`** (`420.2 → 145.5 µs`), total job **`-36.78%`** from QOI alone (`1,092.5 → 690.7 µs`).
     - **Lua 5.5 VM (10 alternating AB/BA pairs):** **10/10 pairs faster** on every workload; total runtime **`-50.49%`** (`21.98 → 10.88 ms`, `num_loop -55.4%`, `fib23 -41.0%`, `tfor_iter -43.4%`, `branch_mix -59.9%`).
3. **Rejected trials:**
   - **4-byte fast path in `Cx.copy_to` ([evidence/pairs-rejected.json](evidence/pairs-rejected.json)):** 10/20 pairs faster, `-0.27%` noise; discarded.
   - **`LZ4_FAST_DEC_LOOP=1` recipe override:** Regressed `records64k` decode `-21.3%` when stacked on compiler optimizations due to unhoisted `LZ4_wildCopy32` code growth; discarded (kept unmodified recipe defaults).

## Clean-room release procedure

From a clean Git checkout on the committed candidate revision, run:

~~~sh
python3 -B tools/release.py --rehearse
~~~

This command:
1. Verifies the repository is clean and builds `dist/c2blood-0.1.0-rc.2.tar.gz` twice via `git archive` with deterministic gzip metadata (`mtime=0`), asserting byte identity and exact match against tracked files.
2. Validates every archive member (rejects symlinks, hard links, escaping paths, hidden/cache directories, binary files other than `tests/fixtures/independent.lz4`, host-specific paths, credentials, and `allow_ffi`/`std.sys.*` inside `catalog/`), and runs 12 synthetic scanner checks plus 7 atomic publication checks.
3. Extracts the archive into a fresh temporary directory whose path contains spaces, with no `.git`, no `.local`, and no ambient Blood/Clang checkout on `PATH` (only explicit `C2BLOOD_BLOOD`/`C2BLOOD_CLANG`), and runs every documented workflow from an unrelated working directory: `job`, `demo`, `--help`, `--version`, `consumer`, `answer` loop, missing-input refusal, offline staging of all 9 pins, `fetch --all`, `analyze`, `build`, `verify`, `test`, double fresh-directory builds (`fresh A` and `fresh B`) checking byte identity across all 6 catalog recipes, intentional input corruption proving `SHA-256 mismatch` leaves the previous package usable, both full version trials, conformance replay, all three benchmarks, `./ci smoke`, and `./ci full`.
4. Verifies semantic identity between the clean-room `.local/full.json` and archived [evidence/full.json](evidence/full.json), confirms no tracked release file changed and nothing was written into the caller's working directory, and atomically publishes `dist/c2blood-0.1.0-rc.2.tar.gz`, `dist/verification.json`, and `dist/SHA256SUMS`.

## Known limitations, exclusions, and risks

- **Platform coverage:** Tested exclusively on macOS 15.4.1 Apple Silicon with Blood 0.0.24, Apple Clang 17.0.0, and Python 3.9.6. Linux (`ldd`, `/usr/bin/time -v`, `renameat2`) and Windows growable-memory paths exist in code but have not been exercised on those platforms.
- **No hostile-code sandboxing:** Guest memory is an indexed 4 GiB flat byte vector with demand-backed zero pages (`0x100000010` virtual bytes per live guest instance). While `Cx.set_memory_limit(bytes)` enforces an optional logical heap cap (`ENOMEM`) and the slab/block allocator detects double-frees and misaligned/interior frees via `c.fault`, there is no object-level bounds enforcement, null-trap guarantee, or instruction quota. Run only reviewed C code and trusted, bounded scripts.
- **Virtual address footprint:** Five simultaneous guest instances in `job` reserve ~20 GiB of virtual address space (while using 4.75 MiB peak RSS). Applications creating hundreds of simultaneous live instances or running under tight `RLIMIT_AS` limits should pool or close instances promptly.
- **Unsupported C & libc surface:** No C++, threads, atomics, TLS, inline assembly, computed goto, weak symbols, `long double` arithmetic, full POSIX/filesystem/network libc, or general build-system import. Unsupported reachable constructs fail strictly rather than falling back silently; see [docs/compatibility.md](docs/compatibility.md) and [docs/troubleshooting.md](docs/troubleshooting.md).

# `c2blood` Production Specification — v2 (Canonical)

**Status:** Canonical Production Implementation Specification v2  
**Baseline:** `c2blood` commit `3e6b8f208b21eb8399ba875b813f77b8ed863ca5` on pinned **Blood `0.0.26` (`#26b18274`, store vintage `#33f2e756`)**  
**Synthesis Provenance:** Two full multi-agent cycles — 8 Round-1 DeepSeek 4.1 1214 drafts, 5 Round-2 empirical DeepSeek 4.1 1214 deep-dives, two rounds of dual adversarial reviews (Astra 6.3 XHigh + Neon XHigh), and final Neon XHigh reconciliation resolving every Round 1 and Round 2 conflict.

**Strict Genericity Mandate:** Every compiler, runtime, importer, linker, verification, and packaging feature in this specification must operate strictly through shared, package-agnostic mechanisms inside `c2blood`. External C libraries serve exclusively as empirical evidence and reduced regression fixtures. No production code path may branch on a package or upstream library name, inject hidden library-specific flags, match library-specific file paths, or insert silent compatibility shims.

### Plain-Language Terminology

This specification defines each project-specific or compiler-specific term briefly before relying on it:

- **ABI (Application Binary Interface) & ILP32:** The low-level layout rules governing integer sizes, struct alignment, and calling conventions. `ILP32` means `int`, `long`, and pointers are all 32 bits (4 bytes).
- **TU (Translation Unit):** A single preprocessed `.c` source file together with all headers it includes.
- **`Cx` (Guest Execution Context):** The Blood struct (`runtime/cx.blood`) holding a translated C program's linear byte memory (`c.m`), shadow stack pointer (`c.sp`), heap break (`c.brk`), fault/exception state, and host-owned runtime tables.
- **`RT_LO` Fixed Guest Window (`[0x1000, 0x10000)`):** The 60 KiB guest address range between the 4 KiB null guard page (`[0x0000, 0x1000)`) and the guest shadow stack (`0x10000+`), reserved for fixed runtime state such as `errno`, standard streams, and allocator bins.
- **VFS Overlay (`-ivfsoverlay`):** A Clang Virtual File System mapping file that exposes staged headers, generated files, and unit-private shims to Clang at virtual paths without modifying the user's source tree.
- **`link-v2`:** The versioned text metadata file emitted alongside each translated C unit (`.link`) so the linker can resolve symbols, types, constructors, destructors, relocations, and throw graphs before emitting the final Blood package.
- **`C2R2`:** The little-endian binary wire protocol framing batched test requests and indexed responses between the Python verification driver and compiled Blood or native probes.
- **OFD Lock (Open File Description Lock):** A POSIX.1-2024 byte-range file lock (`F_OFD_SETLK`) attached to an individual open file description rather than to an entire process.
- **ICE (Integer Constant Expression):** A C expression whose value is fixed at compile time and valid in contexts such as `enum` constants and `_Static_assert`.
- **VLA (Variable-Length Array) & `alloca`:** C arrays whose length is computed at runtime on the stack, and stack-allocated blocks whose lifetime lasts until function return.
- **`ddmin` (Delta Debugging):** An automated minimization algorithm that iteratively removes subsets of a failing test input while preserving the failure signature.
- **ASan / UBSan:** AddressSanitizer and UndefinedBehaviorSanitizer, compiler runtime checks used on native C reference builds to catch invalid memory access and undefined behavior.
- **PE32+ / COFF / RVA:** Windows 64-bit executable binary format (`PE32+`), its Common Object File Format header (`COFF`), and Relative Virtual Addresses (`RVA`) referencing locations inside a loaded image.

---

## 1. Baseline Truth, Operational Guarantees & Four-Milestone Scope

### 1.1 Honest Accounting of `c2blood@3e6b8f2`

This specification does not treat existing defects as already solved. The table below contrasts what `c2blood@3e6b8f2` currently ships with what v0.2 through v1.0 must deliver.

| Area | Present Today in `c2blood@3e6b8f2` | Required Delivery in v0.2–v1.0 |
|---|---|---|
| Toolchain & capabilities | `compiler/src/driver.blood:11` pins Blood `0.0.26`; Blood's 10 package capability tokens and 8 non-shareable services are verified against `std.sig`. | Consolidate scattered runtime checks in `driver.blood` into one `RuntimeRegistry`; enforce executable positive and negative capability tests. |
| Guest memory map | `runtime/os_net.blood` occupies `[0x5000, 0x7000)`, disjoint from `runtime/st_pthread.blood` at `[0xe000, 0xe400)`. | Ship `runtime/memmap.blood`, remove silent `0` fallback in `compiler/src/link.blood:243`, and add non-tautological zone and stride validation. |
| Faults & termination | `runtime/calls.blood` calls `c.trip(FAULT_CALL, 0u32)` on both `bad_call` and `unreachable`; `cx.blood` defines only codes `0..8`. | Add `FAULT_*` `9..12`, pass original callee `f` to `bad_call(f)`, trip `FAULT_UNREACHABLE` in `unreachable()`, unify `FAULT_GROUP`, move terminal state onto host `Cx`, and expose `Context.fault()`. |
| ABI & `long double` | `compiler/src/ctype.blood:69` still defines 16-byte `T_WIDE_STORAGE = 13` and rejects arithmetic; `include/float.h` aliases `LDBL_*` to `double`. | Adopt `wasm32-ilp32-ld64-v1`, distinct `T_LDOUBLE = 13` (binary64), `L`-suffixed `LDBL_*`, unified frontend option builder, and full `long double` differential suite. |
| Linking & caching | Unversioned `.link` silently ignores unknown tags; `driver.blood:1258` disables caching on `prune_unexported \|\| step_budget`; `driver.blood:1350` can overlook pruned strong winners. | Deliver strict `link-v2`, sound weak/alias/static-ctor linking, `unit-cache-v2` with post-staging VFS inventory, and delete the cache bypass. |
| Assets & oracle staging | Monolithic 570 KiB `compiler/src/assets.blood` plus 38 KiB `oracle_assets.blood`; `recipe.blood:641` skips translated-only inputs when staging native oracles. | Split into five flat-package `assets_*.blood` files (deleting `assets.blood`), enforce size budgets, preserve unmodified generated files for native oracles, and automate release rehearsal. |
| Memory & host isolation | `is_const_text` string heuristic classifies RO data; direct slice writes bypass RO checks; `os_fd`/`os_net` trust raw host FDs stored in guest `RT_LO` memory. | Implement semantic C `const` tracking, centralized `Cx.write_ok`, authoritative `AllocMeta` canaries/quarantine (v0.2), and host-owned `HostResources` on `Cx` (v1.0). |

### 1.2 Six Operational Guarantees

Production readiness is defined by six concrete contracts rather than raw benchmark volume:

1. **Published Compatibility Contract:** `c2blood` compiles a bounded C11/GNU11 subset against one versioned target profile (`wasm32-ilp32-ld64-v1`). Unsupported language constructs, attributes, compiler flags, and OS calls fail closed with documented diagnostic codes.
2. **Explicit Authority & Isolation Model:** Guest memory fault trapping (`FAULT_*` and `Thrown`), Blood package ambient capability grants (`package.blood` `caps: [...]`), and host-resource ownership (`HostResources` on `Cx` in v1.0) are specified and tested separately. Note that omitting `caps` in `package.blood` grants all host capabilities, while `caps: []` denies ambient grants without preventing callers from passing explicit service implementations via `needs`.
3. **Reproducible Translation Reports:** Every import and build emits a machine-readable JSON report recording accepted, rejected, and dropped flags, selected translation-unit variants, staged generated files, target ABI verification status, resolved runtime/capability closure, and any unverified fallback flags.
4. **Independent Versioning & Safe Upgrades:** `recipe.json`, target ABI profiles, `.link` files, unit caches, `provenance.json`, and failure bundles evolve on independent schema versions. User-owned wrapper files are never overwritten silently.
5. **Bounded Resource & Compiler Budgets:** Hard limits cap match arms (`<= 128 KiB`), asset helper functions (`<= 256 KiB`), single generated asset files (`<= 1 MiB`), total embedded assets (`<= 4 MiB`), Clang AST dumps (`<= 64 MiB`), probe timeouts, bisection trials (`<= 200`), active `setjmp` marks (`<= 256`), and guest descriptor tables (`64` slots).
6. **Generic Regression Discipline:** Every defect discovered while porting an external C library must land with a small, self-contained C regression fixture under `tests/` in addition to any external integration check.

### 1.3 Four-Milestone Production Scope

The production roadmap is focused on four sequential POSIX milestones (`v0.2` through `v1.0`). The independent Windows preview track (Section 8) is deferred until after POSIX `v1.0` freezes, and larger optional expansions (six-module libc expansion, streaming `popen`, `Pool` integration, extended types/SIMD, and Windows Tier-1 graduation) live in Section 10 and do not block `v1.0`.

| Milestone | Scope | Blocking Exit Gate |
|---|---|---|
| **v0.2 — Trust, Safety & Shared Contracts** | Canonical ABI (`wasm32-ilp32-ld64-v1`) and `T_LDOUBLE = 13`; `runtime/memmap.blood` + non-tautological validator; `RuntimeRegistry`; strict `link-v2` parser base; `unit-cache-v2` (cache bypass deleted); five-file `assets_*` split (legacy `assets.blood` deleted); `FAULT_*` (`0..12`) + host-controlled terminal state + `Context.fault()`; `C2R2` 36-byte wire protocol, honest replay/bisection, and `tools/repro.py`; `oracle.json` v1; semantic `const` RO protection + `Cx.write_ok` + `AllocMeta` canary/quarantine; offline release rehearsal and corpus ledger. | Deterministic cache hits/misses; fail-closed malformed `.link`/cache tests; zero unexplained differential mismatches; `repro.py` validates bundles; RO/canary parity across `abi_fuzz.py` and `--opt 0/3`; offline `install.sh --from-dir` rehearsal passes. |
| **v0.3 — Sound Importer & Reproducible Porting** | Strict `compile_commands.json` Importer v2; reproducible `c2blood-cc`/`c2blood-ar` build capture; multi-context ABI verification without post-include `#undef`; `src/__generated/` isolation preserving original files for native oracles; opt-in Clang-ICE integer macro recovery; `recipe.json` `schema: 2` and unified CLI `--json` error envelopes. | Zero silent semantic flag loss; multi-context ABI mismatches caught fail-closed; unmodified native oracle staging verified; deterministic `tree_sha256` rebuilds and reproducible translation reports. |
| **v0.4 — Language Completeness, Linker v2, First Libc & Honest OS** | Full `link-v2` weak/strong/alias/static-ctor/winner-before-prune resolution, always-on WebAssembly-style calling-shape checking on indirect calls, and structural `ef` tracking; three-tier frame prologues; Blood `0.0.26`-verified `__attribute__((cleanup))`; activation-scoped `setjmp`/`longjmp`; generation-checked VLA/`alloca`; `R1` compiler-level memory barrier; qualified musl `fnmatch` (plus `getopt` once weak aliases and real diagnostic sinks land); zero-cap static `dl`; trimmed `os_process` (`Process.pid()`, no sync `popen`); `F_OFD_SETLK` + fail-closed classic POSIX locks. | Generic regression fixtures for every weak-link, indirect-call shape, lifecycle, jump, VLA, and barrier case; independent differential oracles for qualified libc modules; executable positive and negative capability `blood check` matrix passes. |
| **v1.0 — Production Hardening & Freeze** | Frozen supported C subset and published exclusion ledger; host-owned `HostResources` on `Cx` separating per-FD tables from shared Open File Descriptions and retiring guest `RT_LO` FD/socket authority; independently reproducible verification and installation across Tier-1 POSIX hosts; non-shrinking corpus and release qualification gates. | Zero unexplained differential mismatches; guest memory writes cannot forge or leak host handles; checkout-vs-installed semantic parity passes across Tier-1 hosts. |

---

## 2. Canonical Target ABI (`wasm32-ilp32-ld64-v1`) & `long double`

### 2.1 Single `TargetProfile` & Unified Frontend Builder

`compiler/src/frontend.blood` is the single authority for target flags and ABI expectations. It defines `TargetProfile` (`wasm32-ilp32-ld64-v1`) and exposes one frontend option builder parameterized by phase action so that AST dumping, preprocessing, and IR probing never observe different predefined macros.

- **Target ABI flags:** `-target wasm32-unknown-unknown -Xclang -mlong-double-64`.
- **Shared frontend base flags:** `-x c -std=gnu11 -nostdinc -fno-builtin -fno-color-diagnostics -Werror=undefined-internal -Werror=unknown-attributes -Werror=unsequenced -Werror=date-time -Werror=implicit-function-declaration -Werror=incompatible-function-pointer-types -Werror=ignored-attributes`, `-U__SIZEOF_INT128__` (when `features.int128` is false), and `-isystem __c2include`.
- **Phase-specific action suffixes:** AST lowering appends `-fsyntax-only -Xclang -ast-dump=json`; preprocessing probes append `-E -dM` (or `-E`); layout/IR probes append `-emit-llvm -S -O0 -o -`.
- **Explicit visibility handling:** Delete the legacy unconditional `-Dvisibility(x)=` preprocessor override. Unsupported visibility attributes fail explicitly at compile time rather than vanishing silently, while supported default/hidden visibility maps into `link-v2`.
- **Default enum layout:** Ordinary C enums default to 4 bytes (`sizeof(enum) == 4`), while preserving packed enums (`__attribute__((packed))`), fixed underlying types, and wide enums exceeding 32-bit range as already exercised by `recipes/abi/src/consumer.c`.

Canonical sorted-keys JSON produced by `target_profile_json(features)` (its SHA-256 hex digest is `target_profile_fp`, shared across `unit-cache-v2`, `doctor --json`, `provenance.json`, Importer v2, `layout.blood`, libc compilation, and `tools/abi_fuzz.py`):

```json
{
  "schema": 1,
  "id": "wasm32-ilp32-ld64-v1",
  "triple": "wasm32-unknown-unknown",
  "endian": "little",
  "plain_char_signed": true,
  "sizes": {
    "bool": 1, "char": 1, "short": 2, "int": 4, "long": 4, "long_long": 8,
    "pointer": 4, "size_t": 4, "ptrdiff_t": 4, "wchar_t": 4, "wint_t": 4,
    "enum_default": 4, "float": 4, "double": 8, "long_double": 8
  },
  "aligns": { "long_double": 8 },
  "long_double": {
    "format": "ieee754-binary64",
    "mant_dig": 53, "dig": 15, "min_exp": -1021, "max_exp": 1024,
    "min_10_exp": -307, "max_10_exp": 308, "decimal_dig": 17
  },
  "features": {
    "complex": false, "int128": false, "vectors": false,
    "wasm_simd": false, "computed_goto": false
  },
  "flags": {
    "abi": ["-target", "wasm32-unknown-unknown", "-Xclang", "-mlong-double-64"],
    "frontend_base": ["-target", "wasm32-unknown-unknown", "-Xclang", "-mlong-double-64", "..."]
  },
  "macro_expectations": {
    "SIZEOF_CHAR": 1, "SIZEOF_SHORT": 2, "SIZEOF_INT": 4, "SIZEOF_LONG": 4,
    "SIZEOF_LONG_LONG": 8, "SIZEOF_FLOAT": 4, "SIZEOF_DOUBLE": 8,
    "SIZEOF_LONG_DOUBLE": 8, "SIZEOF_POINTER": 4, "SIZEOF_VOID_P": 4,
    "SIZEOF_VOIDP": 4, "SIZEOF_SIZE_T": 4, "SIZEOF_PTRDIFF_T": 4,
    "SIZEOF_WCHAR_T": 4, "SIZEOF_WINT_T": 4,
    "HAVE_INT128": 0, "HAVE___INT128": 0, "HAVE_GCC_INT128": 0,
    "HAVE_MMAP": 0, "HAVE_MREMAP": 0, "HAVE_SYS_MMAN_H": 0,
    "HAVE_FORK": 0, "HAVE_VFORK": 0, "WORDS_BIGENDIAN": 0,
    "HAVE_LONG_DOUBLE": 1
  }
}
```

### 2.2 Fixed `ctype.blood` Type ID Table (`T_LDOUBLE = 13`)

`Types.new()` in `compiler/src/ctype.blood` initializes exactly 18 fixed slots (`0..17`) so dynamically interned compound types always start at ID `18`:

| ID | Constant | Shape | Size | Align | Signed | Blood Type | Purpose |
|---:|---|---|---:|---:|---|---|---|
| `0..12` | `T_VOID` .. `T_BAD` | *(existing)* | — | — | — | *(existing)* | Existing baseline types (`T_F64 = 11`, `T_BAD = 12`). |
| `13` | **`T_LDOUBLE`** | `Float` | `8` | `8` | `true` | `f64` | Replaces `T_WIDE_STORAGE`; preserves C type identity distinct from `T_F64`. |
| `14` | `T_C32` | `Bad` | `0` | `1` | `false` | `u32` | Reserved for post-v1.0 `_Complex float` (initialized `.Bad`). |
| `15` | `T_C64` | `Bad` | `0` | `1` | `false` | `u32` | Reserved for post-v1.0 `_Complex double`. |
| `16` | `T_I128` | `Bad` | `0` | `1` | `false` | `u32` | Reserved for post-v1.0 `__int128`. |
| `17` | `T_U128` | `Bad` | `0` | `1` | `false` | `u32` | Reserved for post-v1.0 `unsigned __int128`. |
| `18+` | *(dynamic)* | — | — | — | — | — | Interned pointers, arrays, records, functions, future vectors. |

Keeping `T_LDOUBLE` distinct from `T_F64` ensures `_Generic` selects `long double` independently from `double`, cross-TU structural signatures in `compiler/src/abi.blood` and `compiler/src/unit.blood:write_structural_sig` emit `ld64` (distinct from `f64`) while Blood callback thunks remain `f64`, and `_Complex long double` continues to fail closed in `unit.blood:unsupported_type_with`.

Implementation touchlist for `T_LDOUBLE`:
1. `compiler/src/ctype.blood`: rename `T_WIDE_STORAGE` to `T_LDOUBLE` (`plain(.Float, 8u32, true)`), initialize slots `14..17` as `.Bad`, map `"long double"` to `T_LDOUBLE`, and allow `_Atomic(long double)` under `single_threaded_atomics` using 64-bit raw bit operations (`std.f64.to_bits` / `std.f64.from_bits`).
2. `compiler/src/abi.blood` and `compiler/src/unit.blood`: emit `"ld64"` for `T_LDOUBLE` structural types, delete the field-only exemption at `unit.blood:1948-1956`, remove `s.contains("long double")` from `unsupported_type_with` while retaining `s.contains("_Complex")`, and update help messages in `compiler/src/gen.blood:242-244`.
3. `recipes/abi/src/consumer.c` and `tools/negative.py`: update `union Aligned` assertions to 8/8 and `struct Envelope` to size 24 (offsets 8 and 16), remove obsolete `long double` rejection tests, and add `_Complex long double` negative and `_Atomic(long double)` positive tests.

### 2.3 Public Headers, Runtime Math & Variadic Slots

- **`include/float.h`:** Define `LDBL_MAX`, `LDBL_MIN`, `LDBL_EPSILON`, and `LDBL_TRUE_MIN` with explicit **`L`-suffixed** `long double` literals (`1.7976931348623157e+308L`, `2.2250738585072014e-308L`, `2.2204460492503131e-16L`, `4.9406564584124654e-324L`), never aliased to `DBL_*`. Verify via `_Generic(LDBL_MAX, long double: 1, double: 2) == 1`.
- **`include/math.h` and `runtime/math.blood`:** Every declared `*l` math function (`sinl`, `cosl`, `tanl`, `fabsl`, `floorl`, `ceill`, `truncl`, `roundl`, `powl`, `sqrtl`, `expl`, `logl`, `log10l`, `ldexpl`, `frexpl`, `modfl`, `copysignl`, etc.) must have a concrete binary64 wrapper in `runtime/math.blood` with documented `errno` behavior on domain and range errors.
- **`include/stdlib.h` and `runtime/number.blood`:** Provide `pub fn Cx.strtold(mut c: Cx, s: u32, end: u32) -> f64 { c.strtod(s, end) }`.
- **Variadics and formatting:** `va_arg(ap, long double)` loads an 8-byte aligned `f64` from c2blood's 8-byte variadic slot (`compiler/src/expr.blood:638`); `runtime/format.blood` and `runtime/scan.blood` format and parse `%Lf`, `%Le`, `%Lg`, and `%La` as binary64.

### 2.4 Host Reference-Oracle Contract for `long double`

On x86_64 Linux, compiling user C with `-mlong-double-64` does not alter precompiled glibc's 80-bit `%Lf`, `strtold`, or `*l` entry points. Native reference helpers in `tools/harness.py` must therefore follow four rules:

1. Probe the host compiler for 8-byte binary64 `long double` (`[]` on macOS arm64 where default `sizeof(long double) == 8 && __LDBL_MANT_DIG__ == 53`; `["-mlong-double-64"]` on Linux x86_64; if neither succeeds, mark the oracle `inconclusive` rather than comparing against 16-byte host values). Always pass `-ffp-contract=off`.
2. Pass only `double`, `int64_t`, `uint64_t`, or raw byte buffers across Python `ctypes` boundaries (never `ctypes.c_longdouble`).
3. Compare guest `%Lf`/`%Le`/`%Lg`/`%La` against native `%f`/`%e`/`%g`/`%a` on `(double)x`, guest `sscanf("%Lf")` and `strtold` against native `sscanf("%lf")` / `strtod`, and guest `*l` math against native double `libm` functions.
4. Qualify the complete matrix — not just scalar LLVM probes — covering mixed variadic arguments (`int`, `double`, `long double`, pointers, and aggregates in one `...` call), structs and unions containing `long double`, indirect callbacks taking and returning `long double`, `_Generic` selection on `LDBL_*` constants, `%Lf` formatting/scanning, integer/float conversions, signed zero (`+0.0` vs `-0.0`), quiet NaNs and infinities, and math/`errno` edge cases.

---

## 3. Shared Infrastructure Contracts (v0.2)

### 3.1 Guest Fixed-Memory Map (`runtime/memmap.blood`) & Non-Tautological Validator

`runtime/memmap.blood` is a mandatory `core` module defining half-open `[LO, HI)` constants that contiguously partition `[RT_LO, RT_HI)` (`[0x1000, 0x10000)`, 61,440 bytes). It contains only `pub const RT_*: u32 = 0x....u32` declarations (never `pub fn Cx.*` and never `pub const var_*`). Remove the duplicate `RT_LO` constant from `runtime/cx.blood:15`.

| Zone Constant | Half-Open Range | Bytes | Canonical Owner | Allocations / Lifecycle Note |
|---|---|---:|---|---|
| `RT_ERRNO` | `[0x1000, 0x1010)` | 16 | `errno` | `ERRNO` (`0x1000`, 4B) |
| `RT_STRINGS` | `[0x1010, 0x1020)` | 16 | `strings` | `STRTOK_AT` (`0x1010`, 4B) |
| `RT_LOCALE` | `[0x1020, 0x1030)` | 16 | `ctype`/`wchar`/`format`/`scan` | `LOCALE_IS_C` (`0x1020`, 4B), `COMMAS` (`0x1024`, 8B), `DECIMAL` (`0x102c`, 4B) |
| `RT_RES_1030` | `[0x1030, 0x1050)` | 32 | reserved | — |
| `RT_CAPTURE` | `[0x1050, 0x1058)` | 8 | `capture` | `RESULT_BASE` (`0x1050`, 4B), `RESULT_N` (`0x1054`, 4B) |
| `RT_RES_1058` | `[0x1058, 0x1194)` | 316 | reserved | — |
| `RT_FP` | `[0x1194, 0x11a0)` | 12 | `math`/`format` | `FP_FLAGS` (`0x1194`, 4B), `THREAD_LOCALE` (`0x119c`, 4B) |
| `RT_RES_11A0` | `[0x11a0, 0x1200)` | 96 | reserved | — |
| `RT_LCONV` | `[0x1200, 0x1280)` | 128 | `ctype` | Static `struct lconv` |
| `RT_RES_1280` | `[0x1280, 0x1400)` | 384 | reserved | — |
| `RT_ALLOC` | `[0x1400, 0x4000)` | 11,264 | `alloc` | `HEAP_READY`, `FL_MAP`, `SL_MAPS`, `BINS`, `SLABS`, `SLAB_BITS` |
| `RT_DIGITS` | `[0x4000, 0x5000)` | 4,096 | `real_text` | `DIGITS` scratch buffer |
| **`RT_NET`** | **`[0x5000, 0x7000)`** | **8,192** | **`os_net`** | Live in `3e6b8f2`: `READY`, `NTOA_BUF`, `GAI_PTRS`, 64×96 socket table (`0x5100..0x68ff`), `GAI_STRS`. Socket table retires to non-authoritative shadow/reservation under v1.0 `HostResources`. |
| `RT_RES_7000` | `[0x7000, 0x8000)` | 4,096 | reserved | — |
| `RT_SCAN` | `[0x8000, 0x8400)` | 1,024 | `scan` | `SCAN_TEXT` (`0x8000`, 513B) |
| `RT_RES_8400` | `[0x8400, 0x9000)` | 3,072 | reserved | — |
| `RT_CONTROL` | `[0x9000, 0x9110)` | 272 | `control` | `ATEXIT_COUNT/RUNNING`, `EXIT_STATUS/CALLED`, 64×4 `ATEXIT_TABLE` |
| **`RT_LIFECYCLE`** | **`[0x9110, 0x9120)`** | **16** | **`control`** | Guest mirror words `LIFE_FINALIZING` (`0x9110`), `LIFE_FINALIZED` (`0x9114`), `LIFE_CTOR_STATE` (`0x9118`), pad (`0x911c`). Authoritative terminal state lives on host `Cx` (§4.2). |
| `RT_RES_9120` | `[0x9120, 0x9200)` | 224 | reserved | — |
| `RT_STDIO` | `[0x9200, 0x9600)` | 1,024 | `stdio` | Pure `FILE` structs, pointer slots (`stdin`/`__stdinp` aliases), `FMT_BUF` |
| `RT_TIME` | `[0x9600, 0x9800)` | 512 | `time` | `TM_STATIC`, `TIME_STR_BUF`, `tzname`/`timezone`/`daylight` |
| `RT_WCHAR` | `[0x9800, 0x9900)` | 256 | `wchar` | `mbstate_t` slots (`0x9800..0x9850`) |
| `RT_OS_CLOCK` | `[0x9900, 0x9a00)` | 256 | `os_clock` | `OS_TM_STATIC`, `tzname`/`timezone`/`daylight`, clock state |
| `RT_OS_ENV` | `[0x9a00, 0xba00)` | 8,192 | `os_env` | `getenv` cursor, overflow header, 8,176-byte ring |
| **`RT_OS_FD`** | **`[0xba00, 0xc400)`** | **2,560** | **`os_fd`** | Live 64×32 FD table (`0xba10..0xc20f`); retires to non-authoritative shadow/reservation under v1.0 `HostResources`. |
| `RT_OS_FS` | `[0xc400, 0xd000)` | 3,072 | `os_fs` | Reserved (`DIR*` allocated on guest heap) |
| `RT_OS_STDIO` | `[0xd000, 0xe000)` | 4,096 | `os_stdio` | `FILE` structs, pointer slots, `FMT_BUF`, `IN_BUF` |
| **`RT_ST_PTHREAD`** | **`[0xe000, 0xe400)`** | **1,024** | **`st_pthread`** | 64×16 single-thread pthread key slots |
| **`RT_OS_PROCESS`** | **`[0xe400, 0xe800)`** | **1,024** | **`os_process`** | Process reservation (v0.4) |
| `RT_OS_SIGNAL` | `[0xe800, 0xec00)` | 1,024 | reserved | Deferred `os_signal` |
| **`RT_DL`** | **`[0xec00, 0xf000)`** | **1,024** | **`dl`** | Bounded static `dl` error buffer and open counters (v0.4) |
| `RT_RES_F000` | `[0xf000, 0x10000)` | 4,096 | reserved | Future Tier 3 only |

**Strict `var_*` literal parsing (`compiler/src/link.blood:243`):** Retain plain hex literals on `pub const var_<NAME>: u32 = 0x<hex>u32` declarations. Replace `address_in`'s silent `0u32` fallback with strict `parse_var_address(rhs) -> Option<u32>` requiring lowercase `0x` hex, `u32` suffix, no spaces, and an address in `[0x1000, 0xffff]`. Any malformed `pub const var_*` line aborts linking with `E_LINK_SYNTAX` naming `file:line`. Reject duplicate `var_*` names within any staged module closure while allowing documented address aliases within one module (`stdin`/`__stdinp`) and identical names across mutually exclusive providers (`stdio` vs `os_stdio`, `time` vs `os_clock`).

**Non-tautological `validate_memmap` compiler test:** Checking only whether hex constants fall somewhere inside `[0x1000, 0xffff]` is vacuous because the contiguous partition covers every byte in that interval. Instead, `validate_memmap` verifies five concrete properties:

1. **Contiguous zero-overlap partition:** Every `RT_<ZONE>_LO`/`_HI` pair in `memmap.blood` satisfies `LO < HI`, unique zone names, and contiguous coverage from `0x1000u32` to `0x10000u32`.
2. **Suffixed address hygiene:** Standardize all `RT_LO` address constants in `runtime/*.blood` to `0x...u32` (updating unsuffixed hex in `capture.blood`, `format.blood`, and `scan.blood`). Explicitly separate non-address hex constants in `[0x1000, 0xffff]` (such as socket bitmasks `SF_HAS_LOCAL = 0x1000u32`, Unicode surrogates `0xd800u32..0xdfffu32`, and `0xffffu32` bitmasks) from guest address declarations.
3. **Structured allocation table verification:** Every runtime module registers its fixed allocations as `{ owner, name, addr, width, align, count, stride }`. The validator checks `addr % align == 0`, `width > 0`, `count >= 1`, `stride >= width` (when `count > 1`), full extent `[addr, addr + (count - 1) * stride + width)` strictly inside a **non-reserved** zone owned by `owner` (never inside `RT_RES_*` or another module's zone), and zero intra-owner overlap among non-alias allocations.
4. **`var_*` agreement:** Every `pub const var_*` parses strictly, matches its declared descriptor address, and produces no name duplicate in any valid staged closure.
5. **Negative literal tests:** Feed invalid inputs (`= rt.RT_ERRNO_LO`, `= 0x`, `= 12`, `= 0x10000u32`) and assert `E_LINK_SYNTAX`, never `0u32`.

### 3.2 Read-Only Bounds (`ro_lo`, `ro_hi`) & Coordinated `stack_size` (v0.3)

In `compiler/src/link.blood:place()` emitting `at.blood` (v0.2), read-only protection boundaries are defined as:

- `ro_lo = data_lo`
- `ro_hi = if total_ro_bytes == 0u32 { data_lo } else { rw_base }`, where `rw_base = round_up(ro_end, 4096u32)`.

When read-only data exists, `[ro_lo, ro_hi)` protects both the payload and the trailing padding up to the 4 KiB page boundary where writable data starts. When a program has zero read-only data, `[ro_lo, ro_hi)` is the explicitly empty interval `[data_lo, data_lo)`, which never triggers false faults.

Configurable guest stack size (`stack_size` in `65536..=67108864`, 4096-byte aligned, default `8388608` -> `0x810000u32`) is scheduled for **v0.3**, setting `STACK_HI = DATA_LO = 0x10000u32 + stack_size` across all four consumers simultaneously:

1. `runtime/cx.blood` (`driver.blood:emit_generated` specializes both `STACK_HI` and `DATA_LO` to `data_lo`).
2. `compiler/src/link.blood` (accepts `--data-lo <data_lo>`, replacing hardcoded `priv const DATA: u32 = 0x810000u32` at `link.blood:49`).
3. `runtime/alloc.blood` and embedded image initialization (`image.blood`), positioning `c.brk` and heap start above the relocated static image.
4. `compiler/src/unit.blood`, referencing `rt.STACK_HI` symbolically without baking numeric `STACK_HI`/`DATA_LO` literals into per-unit `.blood` files.

Once active in v0.3, record non-default `stack_size` in `provenance.json` and include it in the link/runtime stage fingerprint.

### 3.3 Unified `recipe.json` `schema: 2` & `RuntimeRegistry`

An absent `"schema"` key or `"schema": 1` preserves existing v1 recipe behavior unchanged. `"schema": 2` enables only implemented v0.2–v0.4 additions. Unknown keys fail closed with `E_RECIPE`; unsupported schema versions fail closed with `E_SCHEMA`. Both `compiler/src/recipe.blood` and `tools/inputs.py` enforce identical key and validator tables verified by CI via `c2blood doctor --json`.

| Key | Milestone | Type / Domain | Default | Validation & Semantics |
|---|---|---|---|---|
| `schema` | v0.2 | `1 \| 2` | `1` | Selects key allowlist (`1` rejects schema-2 fields). |
| `package`, `namespace`, `source`, `files`, `units`, `includes`, `defines`, `flags`, `exports`, `runtime`, `patches`, `notices`, `extra`, `support`, `layouts`, `oracle`, `single_threaded_atomics`, `compact_memory`, `prune_unexported`, `step_budget`, `debug_safety` | v1 | *(existing v1 contracts)* | *(existing)* | Preserved unchanged for v1 recipes. Unit objects accept `name`, `path`, `flags`, `includes`, `defines`, `isolate`, plus schema-2 `include_paths`, `forced_includes`, `macro_ops`. |
| `alloc_canary` | v0.2 | `bool` | `false` | Enables authoritative `AllocMeta` and 24-byte canary trailers. |
| `alloc_quarantine` | v0.2 | `u32` (`0..=4096`) | `0` | Host-owned FIFO free quarantine depth (valid with or without `alloc_canary`). |
| `stack_size` | v0.3 | `u32` (`65536..=67108864`, 4 KiB-aligned) | `8388608` | Coordinated 4-consumer `DATA_LO` wiring (§3.2). |
| `macro_ops` | v0.3 | `[{op:"define",name,value} \| {op:"undefine",name}]` | `[]` | Ordered `-D`/`-U` sequence at common and unit levels. Legacy `defines` maps lower once to `macro_ops`; specifying both `defines` and `macro_ops` on the same top-level or unit object fails closed with `E_RECIPE`. |
| `include_paths` | v0.3 | `[{path, kind:"i"\|"system"\|"quote"\|"idirafter"}]` | `[]` | Ordered include search directories appended after legacy `includes`; unit entries append after common entries. |
| `forced_includes` | v0.3 | `[{path, kind:"include"\|"imacros"}]` | `[]` | Ordered `-include`/`-imacros` files; repeated entries are preserved in order without deduplication. |
| `public_headers` | v0.3 | `[rel_path]` | `[]` | Public headers consumed by scaffold, `oracle.json`, and boundary `--cross-check`. |
| `generated` | v0.3 | `[{path, origin, root, kind:"source"\|"header"\|"macro_constants", sha256}]` | `[]` | Paths must lie strictly under `src/__generated/`; SHA-256 verified before build and hashed into `unit-cache-v2`. |
| `macro_recovery` | v0.3 | `"off" \| "explicit"` | `"off"` | Builds never probe Clang when `"off"`; `"explicit"` verifies `src/__generated/macros.json`. |
| `auto_layouts` | v0.3 | `bool` | `false` | Opt-in layout probing from `public_headers`. |
| `dl_symbols` | v0.4 | `[ident]` | `[]` | Compile-time `dl` symbol allowlist; seeded as `root dl` in `link-v2`. |
| `dl_plugins` | v0.4 | `{ name: [ident] }` | `{}` | Named static `dl` tables; all values seeded as `root dl`. |

Keys explicitly excluded from `recipe.json` across v0.2–v1.0: `pool`, `oracle.json` matrices, `features` (deferred to post-v1.0 v0.5), `inline_asm_rdtsc`, host OS preferences, and `backend`/`wasi`/`abi`/`threads`.

**Blood `0.0.26` Capabilities & `RuntimeRegistry`:**

`compiler/src/recipe.blood` (mirrored in `tools/inputs.py`) defines one `runtime_registry()` and one `service_registry()` producing a single `RuntimePlan` consumed by `driver.blood`. Blood `0.0.26` (`blood guide packages`) provides exactly **10 package capability tokens**: `.Fs`, `.Net`, `.Process`, `.Env`, `.Stdio`, `.Tty`, `.Clock`, `.Random`, `.Db`, and `.Scheduler`.

Service shareability is decided by an explicit allowlist of verified shareable services (`Clock`, `Process`, `Dns`, `Fs`, `Stdio`, `Net`, `Poll`, `Random`, `Threads`, `TlsRoots`, plus test-control layers). The non-shareable set verified in Blood `0.0.26` `std.sig` is `std.sys.Env`, `std.sys.Unix`, `std.sys.Signals`, `std.sys.Tty`, `std.sys.Caps`, `std.sys.VolumeSwap`, `std.sys.HostTelemetry`, and `std.tasks.Tasks`. Any non-shareable or unknown/unlisted service in the recipe's `World` closure sets `downgrade_calls = true`, rewriting `pub shareable service Calls` to `pub service Calls` in staged `calls.blood`.

| Module | Staged Files | Requires | Conflicts | `std.sys.*` Services | Package Caps | Downgrades `Calls`? |
|---|---|---|---|---|---|---|
| `core` | `alloc bytes calls cx errno host host_res marshal memmap ops world` *(includes core lifecycle `is_terminal`/`finalize` in `cx.blood` and default `host.blood`)* | — | — | *(none)* | `[]` | No |
| `text` | `strings ctype format number real_text` | `core` | — | *(none)* | `[]` | No |
| `scan` | `scan` | `core`, `text` | — | *(none)* | `[]` | No |
| `math` | `math` | `core` | — | *(none)* | `[]` | No |
| `sort` | `sort` | `core` | — | *(none)* | `[]` | No |
| `control` | `control` | `core` | — | *(none)* | `[]` | No |
| `capture` | `capture` | `core`, `text` | `stdio`, `os_stdio` | *(none)* | `[]` | No |
| `stdio` | `stdio` | `core`, `text` | `capture`, `os_stdio` | *(none)* | `[]` | No |
| `time` | `time` | `core` | `os_clock` | *(none)* | `[]` | No |
| `wchar` | `wchar` | `core` | — | *(none)* | `[]` | No |
| `st_pthread` | `st_pthread` | `core` | — | *(none)* | `[]` | No |
| `dl` *(v0.4)* | `dl` | `core` | — | *(none)* | `[]` | No |
| `os_clock` | `os_clock` | `core` | `time` | `std.sys.Clock` | `.Clock` | No |
| `os_random` | `os_random` | `core` | — | `std.sys.Random` | `.Random` | No |
| `os_env` | `os_env` | `core` | — | `std.sys.Env` | `.Env` | **Yes** (`Env`) |
| `os_fs` | `os_fd os_fs` | `core` | — | `std.sys.Fs` | `.Fs` | No |
| `os_net` | `os_fd os_net` | `core` | — | `std.sys.Dns`, `std.sys.Net`, `std.sys.Poll`, `std.sys.Unix` | `.Net` | **Yes** (`Unix`) |
| `os_stdio` | `os_fd os_fs os_stdio` | `core`, `text` | `capture`, `stdio` | `std.sys.Fs`, `std.sys.Stdio` | `.Fs`, `.Stdio` | No |
| `os_process` *(v0.4)* | `os_process` | `core` | — | `std.sys.Process` | `.Process` | No |
| `fnmatch` *(v0.4)* | musl `fnmatch.c` unit | `core`, `text`, `wchar` | — | *(none)* | `[]` | No |
| `getopt` *(v0.4)* | musl `getopt.c`, `getopt_long.c` units | `core`, `text`, `wchar` + sink (`stdio` \| `os_stdio` \| `capture`) | — | *(inherited)* | *(inherited)* | *(inherited)* |

`RuntimePlan.stubs` derives all runtime stubs strictly from the actual staged file set: `os_net_stub.blood` iff `os_fs` is staged without `os_net`; `os_fs_stub.blood` iff `os_net` is staged without `os_fs`; `popen_stub.blood` (returning `ENOSYS`) only when `stdio`, `os_stdio`, or `os_process` is staged (never in bare `["core"]` packages, avoiding collisions with user C definitions); and no-op `host_close_stub.blood` / `control_fini_stub.blood` teardown hooks when OS handle modules or `control`/destructors are absent.

### 3.4 `unit-cache-v2` & Stage Fingerprints

Replace `unit-cache-v1` with `<ws.cache>/units/v2/<base_key>/`, keyed by the SHA-256 hex digest of the compact sorted-keys JSON below:

```json
{
  "schema": "unit-cache-v2",
  "target_profile": "wasm32-ilp32-ld64-v1",
  "target_profile_fp": "<sha256>",
  "frontend": { "name": "clang", "version": "<line 1 of clang --version>" },
  "compiler_fp": "<sha256>",
  "headers_fp": "<sha256>",
  "driver_fp": "<sha256>",
  "runtime_hashes": [["<rel>", "<sha256>"]],
  "libc_unit_hashes": [["<rel>", "<sha256>"]],
  "generated_hashes": [["<rel>", "<sha256>"]],
  "private_shim_hashes": [["<owner_unit>:<rel>", "<sha256>"]],
  "unit_name": "<name>",
  "unit_path": "<path>",
  "options": {
    "flags": ["-std=c99"],
    "include_paths": [{"kind": "i", "path": "include"}],
    "forced_includes": [{"kind": "include", "path": "cfg.h"}],
    "macro_ops": [{"op": "define", "name": "FOO", "value": "1"}],
    "effective_argv": ["-target", "wasm32-unknown-unknown", "..."]
  },
  "opts": {
    "isolate": false,
    "single_threaded_atomics": false,
    "debug_safety": false,
    "alloc_canary": false,
    "alloc_quarantine": 0,
    "step_budget": false,
    "prune_roots_hash": "off",
    "cross_check": "off",
    "feature_set": {
      "complex": false, "int128": false, "vectors": false,
      "wasm_simd": false, "computed_goto": false
    }
  },
  "visible_vfs_files": ["src/a.c", "src/__c2include/stdio.h", "..."]
}
```

Four cache integrity rules apply without exception:

1. **Post-staging per-TU VFS inventory:** Compute `visible_vfs_files` per translation unit **after** staging `__c2include`, `extra`/`generated`, `patches`, `__c2layout.c`, and per-unit `__c2private__/<unit>/*` shims (fixing `compiler/src/driver.blood:1238`, which hashed sources before `stage_includes`). Any newly introduced shadowing header or `__has_include` target invalidates the unit immediately.
2. **Delete the cache bypass (`driver.blood:1258`):** Remove the legacy condition that disabled caching whenever `prune_unexported || step_budget` was enabled. Each pruning fixpoint pass computes its own `prune_roots_hash` (SHA-256 of sorted active root keys joined by `"\n"`, or `"off"` when pruning is disabled), tries restore first, and stores under that exact pass key. If a later fixpoint pass must recompile a unit whose earlier pass hit cache, dump its AST on demand.
3. **Validate before copying:** A cache manifest missing any mandatory source or depfile dependency, failing SHA-256 verification on any of the four artifacts (`blood`, `link`, `ro`, `rw`), or failing strict `link-v2` parsing on the restored `.link` file is rejected as a cache miss **before** copying any artifact into `objects/`.
4. **Consuming-stage specialization identities:** Link-stage and emission-stage outputs (`at.blood`, `bind.blood`, specialized `cx.blood`, embedded image) carry dedicated stage fingerprints incorporating `link_order`, `runtime_closure`, `stack_size`, and `compact_memory`.

### 3.5 Flat-Package `assets_*.blood` Split & Release Bundling Sync

Because `compiler/src/` is a flat Blood package, delete legacy `compiler/src/assets.blood` and split embedded assets cleanly across five files while preserving all existing `embedded_*_{names,file}` lookup APIs unchanged:

| Generated File | Embedded Contents | Target | Hard Cap |
|---|---|---:|---:|
| `compiler/src/assets_rt.blood` | `runtime/*.blood` (excluding `runtime/musl/**`) | <= 640 KiB | 1 MiB |
| `compiler/src/assets_inc.blood` | Public `include/**` headers and `notices/*` | <= 128 KiB | 1 MiB |
| `compiler/src/assets_musl.blood` | Selected vendored `runtime/musl/**` (empty stub until v0.4; split by module if > 512 KiB) | <= 512 KiB | 1 MiB |
| `compiler/src/assets_wrappers.blood` | Capture wrappers `c2blood-cc`, `c2blood-ar`, templates (empty stub until v0.3) | <= 64 KiB | 1 MiB |
| `compiler/src/oracle_assets.blood` | Oracle harness files (`checks.py`, `common.py`, `harness.py`, `harness_main.blood`, `inputs.py`) | <= 128 KiB | 1 MiB |

Size budgets apply uniformly across all five groups: no match arm may exceed **128 KiB** (larger assets split into concatenated chunks), helper functions are chunked to **<= 256 KiB** source size (avoiding Blood compiler scaling cliffs), each generated file stays **<= 1 MiB**, aggregate generated asset source stays **<= 4 MiB**, and release archives obey **< 16 MiB** per member and **< 64 MiB** total uncompressed size.

Replace hardcoded integer asset counts in `compiler/src/cli_tests.blood` with exact sorted-name and SHA-256 manifest parity between the checkout tree and embedded lookups. Keep `compiler/src/bundle.blood` and `tools/release.py` synchronized: extend `TEXT` in `tools/release.py` for `.cmake`, `.ini`, `.cmd`, `.ps1`, executable POSIX capture wrappers, and extensionless license/notice files (`COPYRIGHT`); keep vendored musl strictly under `runtime/musl/` (no new top-level `vendor/` area); and reject legacy `compiler/src/assets.blood` in `audit_file` and `self_test()`.

### 3.6 Unified CLI `--json` Envelope & Consolidated Error-Code Registry

Every user-facing `c2blood` subcommand accepts `--json` (detected by raw-argv pre-scan so CLI parse failures also produce JSON). When `--json` is passed, stdout contains one LF-terminated JSON object and stderr stays empty. Legacy `--phases` *without* `--json` keeps its existing bare JSON format for `tools/build.py` and `tools/negative.py`.

- **Success envelope:** `{ "ok": true, "schema": 1, "...command_payload..." }` (exit `0`). For `c2blood doctor --json`, emit `{ "ok": true, "schema": 1, "healthy": <bool>, "target_profile": {...}, "recipe_schema": {...}, ... }` AND **exit with code `1` whenever `!healthy`**, preserving CI toolchain health gating (`.github/workflows/ci.yml:109`).
- **Failure envelope (non-zero exit; `details` lives strictly inside `error`):**
  ```json
  {
    "ok": false,
    "schema": 1,
    "error": {
      "code": "E_<CATEGORY>",
      "message": "...",
      "hint": "...",
      "site": "<optional path:line>",
      "details": {}
    }
  }
  ```

Consolidated error-code registry (with `E_UNSUPPORTED_FLAG` as the sole flag-rejection code):

| Code | Exit | Scope |
|---|---:|---|
| `E_USAGE` | 2 | CLI argument parse, unknown option, missing positional, or conflicting flags |
| `E_IO`, `E_UNSAFE_PATH` | 1 | Filesystem I/O/lock failure; path traversal, symlink/junction escape, or ownership check violation |
| `E_RECIPE`, `E_SCHEMA` | 1 | Malformed `recipe.json`, unknown/mixed keys, or unsupported schema version |
| `E_UNSUPPORTED_FLAG`, `E_UNSUPPORTED_LANGUAGE` | 1 | Disallowed, unsound, or unknown semantic compiler flag; non-C translation input |
| `E_SOURCE`, `E_PIN`, `E_GENERATED_FILE` | 1 | Missing/corrupt staged source, source pin verification failure, or generated-file SHA mismatch |
| `E_TOOLCHAIN`, `E_FRONTEND`, `E_UNSUPPORTED` | 1 | Unavailable `blood`/`clang`, AST dump failure, or unsupported C construct/attribute/asm |
| `E_TARGET_PROFILE`, `E_ABI_MISMATCH` | 1 | Target self-probe failure or generated config disagreeing with `wasm32-ilp32-ld64-v1` |
| `E_AMBIGUOUS_VARIANT`, `E_RESPONSE_FILE` | 1 | Unresolved multi-variant TU conflict or invalid/escaping `@response` file |
| `E_MACRO_NAME`, `E_MACRO_UNDEFINED`, `E_MACRO_NOT_CONSTANT`, `E_MACRO_NONDETERMINISTIC`, `E_MACRO_UNSUPPORTED_TYPE`, `E_MACRO_INCONSISTENT`, `E_MACRO_BUDGET` | 1 | Opt-in integer-constant macro recovery validation or budget errors |
| `E_LINK_VERSION`, `E_LINK_SYNTAX`, `E_LINK_ABI`, `E_LINK_DUPLICATE`, `E_LINK_UNRESOLVED`, `E_LINK_TYPE`, `E_LINK_RELOC` | 1 | Strict `link-v2` header/syntax, ABI mismatch, duplicate strong def, unresolved strong ref, type, or relocation errors |
| `E_GENERATED`, `E_EXPORT`, `E_CHECK`, `E_TEST`, `E_TIMEOUT` | 1 | Stale generated package, missing export, `blood check`/test failure, or subprocess timeout |
| `E_ORACLE`, `E_ORACLE_NO_LENGTH`, `E_ORACLE_UNSUPPORTED_TYPE`, `E_ORACLE_UNSUPPORTED_LENGTH`, `E_ORACLE_BAD_DIRECTION`, `E_ORACLE_OWNERSHIP`, `E_ORACLE_BAD_ALIAS`, `E_ORACLE_CONFLICT`, `E_ORACLE_AMBIGUOUS` | 1 | Declarative `oracle.json` validation rejections or malformed oracle stream |
| `E_CROSS_CHECK_UNALIGNABLE`, `E_CROSS_CHECK_BUILD` | 1 | Unalignable `--cross-check` target or shadow build failure |
| `E_PE_TOO_SHORT`, `E_PE_BAD_MAGIC`, `E_PE_BAD_LFANEW`, `E_PE_TRUNCATED`, `E_PE_TOO_MANY_SECTIONS`, `E_PE_BAD_OPTIONAL`, `E_PE_BAD_RVA`, `E_PE_UNTERMINATED`, `E_PE_BAD_DLL_NAME`, `E_PE_TOO_MANY_IMPORTS`, `E_PE_DELAY_IMPORT`, `E_UNEXPECTED_IMPORT`, `E_UNEXPECTED_IMPORT_NET` | 1 | Pure-Blood PE32+ import inspector rejections (Windows preview) |
| `E_POOL_REQUIRES_COMPACT_MEMORY` | 1 | Post-v1.0 `Pool` requested without `compact_memory: true` |
| `E_INTERNAL` | 1 | Unexpected internal invariant failure |

---

## 4. Faults, Terminal State, Safety Barriers & Memory Protection (v0.2)

### 4.1 Canonical `FAULT_*` Registry (`0..12`) & Unwinding Policy

`runtime/cx.blood` defines fault codes `0..12` and `pub const FAULT_GROUP: u32 = 0x6661756cu32` (`"faul"`). **Exactly five fault codes (`{2, 3, 7, 11, 12}`) unwind via `Thrown`.** All other fault codes — specifically including **`FAULT_OOB` (1)** — are non-unwinding sentinels. Remove any variable OOB unwinding mode and remove any unconditional promotion of recorded sentinel faults inside `Cx.may_throw`.

| Code | Name | Trigger | Unwinds (`Thrown`)? | Recorded `addr` & Observable Behavior |
|---:|---|---|---|---|
| `0` | `FAULT_NONE` | No fault | No | `0` |
| `1` | `FAULT_OOB` | Out-of-bounds memory read/write or VLA bounds-checked index failure | **No (Sentinel)** | Effective address `p` (VLA base for index OOB). Reads return `0`; writes and bulk ops modify zero bytes. |
| `2` | `FAULT_STACK` | Shadow stack overflow, `enter_frame`/`enter_va`/`enter_dyn` overflow, VLA bound `<= 0` or product overflow, `alloca` overflow | **Yes (`FAULT_GROUP`)** | Current `c.sp`; `c.sp` and `c.dyn` remain unchanged before throw. |
| `3` | `FAULT_CALL` | Invalid indirect call target, null function pointer (`0`), or signature mismatch | **Yes (`FAULT_GROUP`)** | Invalid callee ID `f` (`0` for null). `Cx.bad_call(mut c, f: u32)` records `(3, f)` then throws. |
| `4` | `FAULT_BAD_FREE` | Unknown or unowned pointer passed to `free`/`realloc`/`malloc_usable_size` | **No (Sentinel)** | `p`. No-op; `realloc` returns `0` leaving state intact. |
| `5` | `FAULT_DOUBLE_FREE` | Duplicate free on a freed or quarantined pointer | **No (Sentinel)** | `p`. No-op; `realloc` returns `0`. |
| `6` | `FAULT_HEAP` | Allocator metadata corruption or enforced guest resource fault | **No (Sentinel)** | Corrupt block address or `0`. Ordinary C `malloc` OOM remains observable C `ENOMEM` (`returns 0`, `errno = ENOMEM`) without tripping a corruption fault. |
| `7` | `FAULT_STEP_LIMIT` | Cooperative step budget (`c.fuel`) exhausted | **Yes (`FAULT_GROUP`)** | `0`. `step_exhausted` sets `FAULT_GROUP` (fixing `cx.blood:113`). |
| `8` | `FAULT_NULL_DEREF` | Write to `[0, RT_LO)` under `DEBUG_SAFETY` | **No (Sentinel)** | `p`. Zero bytes modified. |
| `9` | `FAULT_RO_WRITE` | Write overlapping `[ro_lo, ro_hi)` under `DEBUG_SAFETY` | **No (Sentinel)** | Write start `p`. Zero bytes modified. |
| `10` | `FAULT_CANARY` | Trailing redzone, guard word, or trailer metadata corruption | **No (Sentinel)** | Exact address of the first corrupted byte. Block left intact (unreleased). |
| `11` | `FAULT_BAD_JMP` | Invalid, stale, forged, or teardown-escaping `jmp_buf` (or invalid post-v1.0 computed-goto token) | **Yes (`FAULT_GROUP`)** | `env` address (or token). |
| `12` | `FAULT_UNREACHABLE` | `Cx.unreachable()`, `__builtin_unreachable()`, `abort()`, `__assert_rtn()` | **Yes (`FAULT_GROUP`)** | `0`. `Cx.unreachable(mut c)` records `(12, 0)` (fixing `calls.blood:13`). |

Replace every bare `c.fault = true` assignment across the runtime and compiler output (including hoisted writes and `capture`/`format`/`scan` helpers) with structured `c.trip(code, addr)`. First-fault identity (`c.fault`, `c.fault_code`, `c.fault_addr`) is stored separately from current exception registers (`c.exc_group`, `c.exc_code`, `c.exc_msg`, `c.exc_data`) and terminal state (§4.2). A non-unwinding sentinel followed by a fatal unwinding fault preserves the original sentinel in `(fault_code, fault_addr)` while recording the fatal fault in `(exc_group = FAULT_GROUP, exc_code = fatal_code)`. Update `cx.blood:346-349` (`stack_full`) and `cx.blood:111-118` (`step_exhausted`) from legacy `exc_group = 1u32` to `FAULT_GROUP`.

### 4.2 Host-Controlled Terminal State, Blood `0.0.26`-Safe `FaultInfo` & `Cx.finalize()`

Blood `0.0.26` rejects `@derive(Copy)` on any struct containing `str` (`references/errors.md:108`). `FaultInfo` therefore holds only `Copy` numeric fields and exposes string accessors via methods:

```blood
@derive(Copy, Eq)
pub struct FaultInfo {
    pub code: u8,
    pub addr: u32,
}

pub fn FaultInfo.name(f: FaultInfo) -> str { rt.fault_name(f.code) }
pub fn FaultInfo.display(f: FaultInfo) -> str {
    // Explicit display formatting, e.g. "FAULT_RO_WRITE@0x00810004"
}

pub fn Context.fault(ctx: Context) -> Option<FaultInfo> {
    if ctx.vm.fault {
        .Some(FaultInfo { code: ctx.vm.fault_code, addr: ctx.vm.fault_addr })
    } else {
        .None
    }
}
```

**Runtime state lives directly on `Cx`, never inside `struct Host`:** Recipes such as `recipes/lua` supply custom `support/host.blood` files replacing `struct Host`. Placing runtime internals inside `Host` breaks those recipes. Store all runtime-managed host fields directly on `Cx` in `runtime/cx.blood`:

- Host-controlled terminal and lifecycle state: `pub finalized: bool`, `pub finalizing: u8` (`0 = idle`, `1 = atexit`, `2 = destructors`), `pub exited: bool`, `pub exit_status: i32`, `pub ctor_state: u8` (`0 = uninit`, `1 = running`, `2 = done`), `pub jump_target_seq: u64`.
- Memory protection and allocator metadata: `pub ro_lo: u32`, `pub ro_hi: u32`, `pub alloc_meta: Map<u32, AllocMeta>`, `pub quarantine: Vec<u32>`.
- Host-owned OS handles (populated in v1.0): `pub res: HostResources` (defined in non-overridable core module `runtime/host_res.blood`).

Guest memory words at `0x9000..0x911f` mirror lifecycle state for guest inspection when `control` is staged, but host teardown and terminal guards read **only** host-controlled fields on `Cx`. Guest memory corruption can never forge exit status or trick `Cx.finalize()` into skipping host resource closure.

**Core placement of `Cx.is_terminal()` and `Cx.finalize()`:** Both live in `runtime/cx.blood` (`core`), so bare `["core"]` packages without optional `control.blood` compile cleanly and OS packages without `control.blood` still close host handles deterministically:

- `pub fn Cx.is_terminal(c: Cx) -> bool { c.fault || c.finalized || c.exited }` — every generated scaffold entrypoint checks `if ctx.vm.is_terminal() { fail .Runtime }` before calling guest code.
- `pub fn Cx.finalize(mut c: Cx) needs { World } fails { Thrown }` is idempotent across constructor failure, `_Exit`, fatal fault, normal completion, and explicit disposal. It calls two staged hooks: `control_run_atexit_and_dtors(mut c)` (no-op stub when `control` and destructors are absent) and `defer host_close_all(mut c)` (always closes unborrowed host handles even if guest teardown throws or a fatal fault occurred; no-op stub when no OS handle modules are staged).
- **Constructor and teardown state transitions:**

| Event | Host `Cx` State Transition | Behavior |
|---|---|---|
| `run_constructors()` at `ctor_state == 0` | `ctor_state: 0 -> 1`, `defer { ctor_state = 2 }` | Runs surviving constructors in ascending `(priority, unit_order, source_ordinal)`. Reentrant calls at `1` or `2` are no-ops. |
| Constructor calls `exit(status)` | `ctor_state -> 2`, runs `finalize()`, `exited = true`, `exit_status = status` | Runs LIFO `atexit` then descending destructors, closes host handles, throws `EXIT_GROUP`. Remaining constructors skipped. |
| Constructor calls `_Exit(status)` or hits fatal fault | `ctor_state -> 2`, `finalized = true`, `host_close_all()` | Skips guest `atexit` and destructors; releases host handles unconditionally; returns fault/exit snapshot from `Context.new()`. |
| `Cx.finalize()` normal completion | `finalizing: 0 -> 1 -> 2 -> 0`, `finalized = true` | Runs `atexit` LIFO (capped at **64 total handler invocations** per teardown to bound re-registration), then destructors in reverse priority order, then `host_close_all()`. |
| `atexit()` during `finalizing == 2`, `finalized`, or `exited` | unchanged | Fails closed returning `-1` with `errno = EPERM`. |
| `Cx.finalize()` when already `finalized` or `finalizing != 0` | unchanged | Idempotent no-op. |

**Constructor failure snapshot (`compiler/src/scaffold.blood:394`):** When `Context.new()` catches a fatal fault or guest `exit(status)` during constructors, return a structured initialization failure carrying `Option<FaultInfo>` and `Option<i32>` exit status (after running idempotent `host_close_all()`) instead of discarding the machine before callers can inspect the cause.

**Reserved method names & collision tests:** Register every new runtime and scaffold method name (`fault`, `finalize`, `is_terminal`, `enter_dyn`, `release_dyn`, `enter_frame`, `leave_frame`, `mark`, `mark_floor`, `release_marks`, `landed`, `write_ok`, `bad_call`, `unreachable`, `fault_name`) in `scaffold.blood`'s collision-avoidance table. Require generated-package compile tests exporting C functions named `fault`, `finalize`, and `enter_dyn`. Guest memory snapshots must never restore live raw host handles, and terminal snapshots remain terminal.

### 4.3 Semantic `const` Classification & Centralized Write Barrier

Replace the `is_const_text` string heuristic (`unit.blood:264,743`, `gen.blood:510`) with semantic C type qualifiers. Extend `Ty` in `compiler/src/ctype.blood` with qualifier bits (`Q_CONST = 1`, `Q_VOLATILE = 2`) parsed from Clang's desugared `qualType`, attaching pointee qualifiers to the pointee `Ty` and pointer qualifiers to the pointer `Ty`.

A defined file-scope or static-storage object enters the read-only section if and only if its top-level object type (inspecting element type for arrays) has `Q_CONST` and lacks `Q_VOLATILE`:

- Placed in RO: `const int x = 1;`, tentative `const int x;` (zero-initialized), `int *const p = 0;`, `const int a[4];`, `typedef const int CI; CI x;`, `static const int x = 1;`.
- Placed in RW (or no storage): `extern const int x;` (declaration only, no data), `const int *p;` (pointer itself is writable), `volatile const int x = 1;`, `struct S { const int m; } s;` (top-level struct non-const).

Delete `is_const_text` completely and restrict `gen.blood:constant_variable` to verified constant expressions rather than treating arbitrary `const` variables as integer constant expressions.

**Centralized write barrier (`runtime/cx.blood`):**

```blood
pub fn Cx.write_ok(mut c: Cx, p: u32, width: u32) -> bool {
    if width == 0u32 { return true }
    let p64 = p.to_u64()
    let end64 = p64 + width.to_u64()
    if DEBUG_SAFETY {
        if p < RT_LO { c.trip(FAULT_NULL_DEREF, p); return false }
        if c.ro_lo < c.ro_hi && p64 < c.ro_hi.to_u64() && end64 > c.ro_lo.to_u64() {
            c.trip(FAULT_RO_WRITE, p); return false
        }
    }
    if DYN_MEM || std.os.target() is .Windows {
        if end64 > c.m.len() { c.trip(FAULT_OOB, p); return false }
    }
    true
}
```

Four barrier invariants are mandatory:

1. **Mutability signature:** `Cx.write_ok` takes `mut c: Cx` because it calls `c.trip(...)`. Apply the same rule to every fault-recording getter or helper.
2. **Logical guest bounds remain distinct from backing slice length:** `write_ok` is an *additional* write barrier and must **never replace** `runtime/bytes.blood`'s logical guest bounds checks (`readable`: `p + n <= c.brk`; `writable`: `p >= RT_LO && p + n <= c.brk`).
3. **Full span preflight and atomic zero-write failure:** Every scalar store (`Cx.set_*`), bulk transfer (`bytes.blood`, `marshal.blood:put_bytes`, `ops.blood`), formatting/scanning store (`format.blood`, `real_text.blood`, `scan.blood`), and OS output-buffer write preflights complete source and destination spans before modifying the first byte. Failed writes modify zero bytes; empty `[ro_lo, ro_hi)` (`ro_lo == ro_hi`) never rejects any address.
4. **Disable unsafe hoists under `DEBUG_SAFETY`:** When `debug_safety: true`, `G.fn_hoist_mode` and `G.can_hoist_mem` in `unit.blood` return disabled so no generated code emits raw hoisted `m_set_*`/`m_copy_*` fast paths. When `DEBUG_SAFETY` is `false`, safety checks constant-fold out completely. Only internal allocator metadata (invariant `heap_lo > ro_hi`) accesses backing memory directly.

### 4.4 Authoritative `AllocMeta` Canaries & Quarantine

Compile-time constants `ALLOC_CANARY: bool` and `ALLOC_QUARANTINE: u32` (`0..=4096`) in `runtime/alloc.blood` fold away when disabled. Whenever `ALLOC_CANARY || ALLOC_QUARANTINE > 0`, `Cx` maintains an authoritative host-side table `c.alloc_meta: Map<u32, AllocMeta>` keyed by each allocation's base pointer `p`, eliminating any circular guest-memory lookup to recover `n`:

```blood
@derive(Copy, Eq)
pub enum AllocState { Live, Quarantined }

@derive(Copy)
pub struct AllocMeta {
    pub requested: u32,  // exact user-requested byte count n
    pub extent: u32,     // allocated span including 24B trailer when ALLOC_CANARY
    pub state: AllocState,
}
```

**Canary trailer layout (`ALLOC_CANARY == true`):** Bypass slabs and check `n.to_u64() + 24u64` overflow **once** (overflow returns `0`, `errno = ENOMEM`). User bytes occupy `[p, p + n)`, followed by 24 deterministic trailer bytes at `[p + n, p + n + 24)`:

- `p + n + 0..7`: 8-byte redzone, `tail[i] = byte_i(mix64(seed ^ ((i + 1) * 0x9E3779B97F4A7C15)))`
- `p + n + 8..15`: 8-byte little-endian guard word, `mix64(seed ^ 0xA5A5A5A5A5A5A5A5)`
- `p + n + 16..19`: little-endian `u32` requested length `n`
- `p + n + 20..23`: little-endian `u32` magic `0xCA35EED0 ^ p ^ (n * 0x9E3779B1)` (wrapping)

where `seed = (p.to_u64() << 32) | n.to_u64()` and `mix64` is SplitMix64 finalizer mixing. `malloc(0)` allocates a unique non-null block with a 24-byte trailer (`requested = 0`).

**Validation and lifecycle semantics:**

1. **Authoritative lookup first:** On `free(p)`, `realloc(p, new_n)`, or `malloc_usable_size(p)`, look up `p` in `c.alloc_meta` before reading guest memory. Missing `p` trips `FAULT_BAD_FREE` at `p`; `state == .Quarantined` trips `FAULT_DOUBLE_FREE` at `p` (`realloc` returns `0`).
2. **Full-span ordered trailer validation:** For `.Live` entries when `ALLOC_CANARY` is true, verify the entire span `[p, p + requested + 24)` lies inside logical heap bounds `[heap_lo, c.brk]` and backing slice length before reading any trailer byte. Compare all 24 bytes strictly in ascending address order (`+0..+23`, with `magic` at `+20..+23`), tripping `FAULT_CANARY` at the exact first mismatched byte and leaving the block intact and unreleased.
3. **Quarantine with or without canaries (`ALLOC_QUARANTINE > 0`):**
   - *With canaries (`ALLOC_CANARY == true`):* Validated `free(p)` sets `state = .Quarantined`, poisons `[p, p + requested)` with `0xDD` (when `DEBUG_SAFETY`), and pushes `p` onto `c.quarantine`. When full, FIFO eviction pops the oldest pointer `q` and re-validates its 24-byte trailer; intact blocks release and leave `alloc_meta`, while corrupted blocks trip `FAULT_CANARY` and stay quarantined (never returned to the allocator).
   - *Without canaries (`ALLOC_CANARY == false`):* `c.alloc_meta` still tracks `{ requested, extent, state }`. `free(p)` marks `state = .Quarantined`, poisons `[p, p + requested)` with `0xDD` (when `DEBUG_SAFETY`), and pushes `p` onto `c.quarantine`. Duplicate `free`/`realloc` trips `FAULT_DOUBLE_FREE`; FIFO eviction releases backing storage and removes `q` from `alloc_meta`.
4. **Failed `realloc` preservation:** Validate `p` first. For `new_n == 0`, execute validated `free(p)` and return `malloc(0)`. Otherwise allocate a fresh block (checking overhead once), copy `min(old_n, new_n)` bytes, and only then release or quarantine the old block. If allocation fails, return `0` with `errno = ENOMEM` while keeping the original allocation live and intact. `malloc_usable_size(p)` returns exact `meta.requested`.
5. **Guaranteed-mismatch corruption tests:** Always corrupt bytes with `orig ^ 0xFF` (never writing `0x00` onto a byte that may already be `0x00`). Cover sizes `0, 1, 7, 8, 15, 16, 17, 1024, 1025`, corruption at each offset `0..23`, shrink/grow/failed `realloc`, quarantine with and without canaries, eviction corruption, and `--opt 0/3`.

---

## 5. Independent Verification, `C2R2`, Replay & Release Rehearsal (v0.2)

### 5.1 `C2R2` Streaming Wire Protocol

Replace the anonymous `[u32 len][payload]` probe framing in `tools/harness.py` and `tests/harness/main.blood` with bidirectional, little-endian **`C2R2`**:

```text
Stream Header (8 bytes):
  0  magic[4]       = "C2R2" (43 32 52 32)
  4  record_count   : u32

Record (12-byte header + payload, 0..64 MiB cap):
  0  index          : u32   (strictly ascending 0 .. record_count - 1)
  4  tag            : u8
  5  reserved[3]    : u8[3] (must be 0)
  8  payload_len    : u32
 12  payload        : u8[payload_len]
```

Request records use `tag = 0` with payload `{ op: u32, arg: u32, dlen: u32, data: u8[dlen] }`. Response tags:

| Tag | Name | Exact Framing & Trigger Rule |
|---:|---|---|
| `0` | `Ok` | Normal operation result bytes (`0..64 MiB`). |
| `1` | `Rejected` | Expected domain rejection bytes (replaces `0xffffffff` sentinel). |
| `2` | `GuestFault` | **Exactly 36 bytes** (fixed header below). Emitted whenever `c.fault_code != FAULT_NONE`, **including non-unwinding recorded sentinel faults even when `Thrown` did not unwind**. |
| `3` | `GuestException` | **36-byte fixed header + optional UTF-8 diagnostic message.** Emitted **only** for fault-free guest exceptions (`c.fault_code == FAULT_NONE`). Ordinary guest `exit(status)` / `_Exit(status)` is framed here with `fault_code = 0`, `exc_group = EXIT_GROUP (0x65786974)`, `exc_code = status.to_u32()`, and optional message `"guest_exit"`. |
| `4` | `HostError` | Valid UTF-8 message. Used for harness setup/parse errors AND for every remaining batch record after the guest machine enters terminal state (after any tag 2 or tag 3 record), carrying `"state_terminal"` so the stream preserves exact `record_count` without reusing a dead machine. |

**Exact 36-byte little-endian `GuestFault` / `GuestException` header:**

```text
offset  0 : fault_code  (u8)
offset  1 : reserved[3] (u8[3], must be 0)
offset  4 : fault_addr  (u32)
offset  8 : sp          (u32)
offset 12 : brk         (u64)
offset 20 : exc_group   (u32)
offset 24 : exc_code    (u32)
offset 28 : exc_msg     (u32)
offset 32 : exc_data    (u32)
total  36 bytes
```

Probes flush at complete record boundaries whenever buffered output reaches `65,536` bytes and at batch end, exiting `0` after emitting all `record_count` records (including after tag 2 or tag 3). Non-zero exit is reserved for malformed request streams or I/O failures.

### 5.2 Python `Driver`, Honest Replay/Bisection & `tools/repro.py`

`Driver` spawns each probe in its own process group (`start_new_session=True`), drains stdout and stderr concurrently via non-blocking selectors while feeding stdin in `<= 64 KiB` chunks, caps stderr at `1 MiB` (never mixed into stdout), and terminates timeouts via `SIGTERM` to the process group, 2 s grace, then `SIGKILL` (default 45 s). Native reference builds compile with `-fsanitize=address,undefined -fno-sanitize-recover=all` where supported and execute inside an **isolated subprocess separate from the Python controller**; sanitizer traps classify distinctly as `native_reference_failure` and are never accepted as expected output.

**Buffered-stream crash honesty:** Because probes buffer up to 64 KiB between flushes, an abrupt crash or timeout cannot reliably identify the active unacknowledged operation unless explicit per-operation start acknowledgements are enabled. When a stream terminates early, preserve the complete original `batch.bin`, record `committed_record_count` (fully parsed records received prior to termination), and record `unknown_failing_index: true` rather than guessing an index.

**Canonical failure signature (`c2r2-sig-v1`):** Compact sorted-keys JSON capturing **both expected and actual outcomes**: `phase` (`build | stream | classify | compare`), `original_op` (`op`, `arg`), `expected` (`kind`, `tag`, `payload_sha256`, `exit_code`, `signal`), and `actual` (`kind`, `tag`, `payload_sha256`, 36-byte header fields for fault/exception, `message_sha256`, `stderr_sha256`, `exit_code`, `signal`).

**Bisection protocol (rerunning fresh native and translated references for every candidate):**

1. **Determinism check:** Replay the failing prefix `items[0..N]` three times in fresh processes. Any signature discrepancy sets `deterministic: false`, `minimized: false`, `minimal: false`, `verified: false`, writes the bundle, and stops.
2. **Prefix binary search:** Find the smallest prefix length `k` (`1 <= k <= N`) reproducing the exact signature. Use **`k`** consistently in all subsequent steps.
3. **Single-record check:** Test `[items[k - 1]]` alone. If it reproduces the exact signature, write `case.bin` and set `single_record: true`, `minimized: true`, `minimal: true`.
4. **Bounded stateful `ddmin`:** Otherwise run `ddmin` (`<= 200` trials) over `items[0..k - 1]` with `items[k - 1]` fixed, preserving relative order. Write `prefix.bin` with `minimized = (final_len < k)` and `minimal: false` (never claiming global minimality on stateful programs).
5. **Verification & owner-only bundle creation:** Replay the final artifact in a fresh driver (`verified: true`) and write `.local/build/failures/<group>/<id>/` (`0700` dirs, `0600` files, never overwriting existing bundles) containing `manifest.json`, `batch.bin`, `prefix.bin`, optional `case.bin`, `records.jsonl`, `stdout.partial.bin`, `stderr.txt`, `native_expected.bin`, and `repro.json`.

`manifest.json` (`schema: "c2blood-failure-bundle-v1"`):

```json
{
  "schema": "c2blood-failure-bundle-v1",
  "id": "<unique-id>", "group": "<group>", "created_utc": "<ISO-8601>",
  "tool": { "c2blood_version": "...", "blood_version": "0.0.26", "host": "...", "opt": 3 },
  "target": { "package": "...", "recipe_sha256": "...", "oracle_json_sha256": null },
  "batch": { "record_count": 0, "committed_record_count": 0, "sha256": "..." },
  "failure": { "index": 0, "unknown_failing_index": false, "signature": {} },
  "bisection": {
    "deterministic": true, "determinism_trials": 3, "prefix_len": 0,
    "single_record": false, "minimized": true, "minimal": false,
    "trials": 0, "verified": true, "artifact": "prefix.bin"
  },
  "files": { "batch.bin": "<sha256>", "prefix.bin": "<sha256>" }
}
```

`python3 -B tools/repro.py <bundle>` validates paths/symlinks and `files` digests, rebuilds into a fresh temp directory when needed, replays the artifact, asserts exact signature match, and prints a one-line diagnosis.

### 5.3 Conformance Corpus Ledger, `abi_fuzz.py`, Boundary `--cross-check` & `oracle.json`

- **Non-shrinking corpus admission ledger (`tests/corpus_ledger.json`):** Pin `c2rust/tests/unit` commit and tarball SHA-256 in `sources.lock.json`. Every upstream file carries exactly one ledger entry `{ path, sha256, status: "admitted" | "excluded" | "skipped", reason_code, note }` with fixed reason codes (`E_HOST_ONLY`, `E_UNSUPPORTED_LANG`, `E_UNSUPPORTED_LIBC`, `E_UB_OR_ENV`, `E_MULTI_TU`, `E_DUPLICATE`, `E_FIXTURE`, `E_DRIVER`). CI verifies 100% file coverage, matches archive hashes, rejects silent skips of admitted tests, and blocks unapproved shrinkage of admitted corpus membership.
- **Expanded `tools/abi_fuzz.py` & bounded fuzzing:** Add generators for bitfields and packed structs, mixed variadic `long double`, aggregate returns and callbacks, `--opt 0/3` + `compact_memory` + `debug_safety`/`alloc_canary` parity, and (once v0.4 weak linking lands) multi-TU static/weak/extern linking. Run continuous nightly differential fuzzing plus a bounded **1–2 hour** release soak (no 72-hour blocking gate).
- **Declarative `oracle.json` v1 (`<recipe_dir>/oracle.json`):** Opt-in specification of public function cases with explicit buffer lengths, ownership, aliasing, nullability, and error-validity rules — never inferred from C prototypes:
  ```json
  {
    "schema": 1,
    "cross_check": { "mode": "boundary", "functions": ["c_fn_name"] },
    "functions": {
      "c_fn_name": {
        "cases": [{
          "id": "case-1",
          "args": [{
            "name": "buf", "direction": "inout", "length": { "bytes": 16 },
            "nullable": false, "ownership": "caller", "alias": [], "valid_on_error": false
          }],
          "result": { "length": { "bytes": 16 }, "nullable": true, "ownership": "callee", "valid_on_error": false },
          "errno": "ignore"
        }]
      }
    }
  }
  ```
  Missing pointer lengths, variadics, callbacks, unions by value, bitfields, VLAs, pointer depth > 1, output-dependent lengths, or conflicting alias/ownership declarations fail closed before harness generation with `E_ORACLE_*` (§3.6).
- **Tree-based `--cross-check` (replaces cut LLVM-IR rewriter):** Default **`boundary`** mode generates C and Blood wrappers from `oracle.json` and public headers, normalizing integer widths, canonical NaNs, field-by-field structs (excluding padding), and declared buffer bytes (excluding raw addresses, `sp`, `brk`, and hidden `sret` struct-return pointers). Opt-in **`trace`** mode inserts `enter`/`exit` hooks into a copy of source-mapped, non-inline user functions via Clang `Tree` spans (rejecting macro-expanded or `always_inline` targets with `E_CROSS_CHECK_UNALIGNABLE`). Boundary output mismatch is always a **`divergence`**. When declared boundary outputs agree, trace-only differences (unspecified argument evaluation order, host `qsort` callback order, injected runtime/libc helpers, `sret` lowering, nonlocal exits, or optimization) remain strictly **`inconclusive`** (diagnostic only) unless an independently specified observable behavior differs.

### 5.4 Deterministic Release Rehearsal

`tools/release.py --rehearse` (and `tools/rehearse.py`) executes four blocking gates:

1. **Asset & archive audit:** Regenerate `compiler/src/assets_*.blood` and `oracle_assets.blood` in a temporary workspace and require byte-for-byte equality with checkout; run `tools/release.py --self-test`; audit archive paths, budgets, and notices.
2. **Offline installation:** Extract the release tarball to `<release-dir>` and install into a clean prefix outside the checkout:
   ```sh
   install.sh --from-dir <release-dir> --dir <prefix>/bin
   ```
   Run installed commands with checkout paths (`PYTHONPATH`, `C2BLOOD_RECIPE_DIR`) stripped while preserving access to required toolchains (`blood`, `clang`) on `PATH`.
3. **Semantic checkout-vs-installed parity:** Execute the installed binary on both a zero-cap recipe and an OS recipe, asserting exact embedded asset parity, oracle extraction, `tools/repro.py` replay on a synthetic bundle, and byte-for-byte equivalence of **semantic generated artifacts** (`tree_sha256`), compared independently from truthful provenance fields recording checkout versus installed origin.
4. **Cleanliness verification:** Assert the extracted archive and caller working directory remain unmodified.

---

## 6. Strict Importer v2, Reproducible Capture & Macro Recovery (v0.3)

### 6.1 Non-Intrusive Build Capture (`c2blood-cc`, `c2blood-ar`)

Ship `c2blood-cc` and `c2blood-ar` alongside `c2blood` (embedded in `assets_wrappers.blood`). When `C2BLOOD_CAPTURE_DIR` is unset, wrappers transparently `exec` the real tool. When active, they preserve exact `argv`, stdio, signals, and exit status while atomically recording immutable manifests under `<capture_dir>/{session.json, actions/<seq>.json, deps/<seq>.d, response/<sha256>}`:

```json
{
  "schema": 1, "seq": 1, "session_id": "<hex>",
  "tool": "cc", "real_tool": "/usr/bin/clang",
  "argv": ["cc", "@flags.rsp", "-c", "src/a.c", "-o", "build/a.o"],
  "cwd": "/proj", "kind": "compile",
  "outputs": ["/proj/build/a.o"], "sources": ["/proj/src/a.c"],
  "link_inputs": [], "archive_members": [],
  "depfile": { "origin": "probe", "path": "deps/000001.d", "sha256": "<sha256>" },
  "response_snapshots": [{ "token": "@flags.rsp", "path": "/proj/flags.rsp", "sha256": "<sha256>" }],
  "exit": { "code": 0, "signal": null }
}
```

Four capture integrity rules govern trusted imports:

1. **Non-mutating dependency snapshots:** Never inject `-MD`/`-MF`/`-MT` onto a host build invocation (which breaks `-MMD` or multi-input builds). Copy existing depfiles after exit 0; otherwise, for successful single-source `-c` actions only, run an isolated `-MM -MF <capture>/deps/<seq>.d` probe (30 s timeout) using exact preprocessor flags.
2. **Identical response-file tokenization (Blood and Python):** Expand `@file` tokens recursively left-to-right (ASCII whitespace delimiters, literal `'...'`, `\`-escaped `"..."` and unquoted bytes, no shell/env/glob expansion; limits: `<= 1 MiB`/file, `<= 4 MiB` total, depth `<= 8`, `<= 4096` tokens, no NUL bytes, strictly within allowed roots -> `E_RESPONSE_FILE`) and snapshot every reachable response file by SHA-256.
3. **Complete session & final target selection:** Trusted-import status requires a complete, successful capture session where every selected unit traces cleanly through the compile/archive/link graph to explicitly selected final build targets with verified content and response-file digests.
4. **Strict variant disambiguation:** Compute `variant_key` as the SHA-256 of canonical JSON over `(dir, source, ordered flags, ordered include_paths, ordered forced_includes, ordered macro_ops, target_profile)`. Exact duplicates merge; distinct variants resolve uniquely through the selected link/archive graph or fail closed with `E_AMBIGUOUS_VARIANT`. Ambiguous archive membership or invoking `--variant first` marks the translation report `trusted_import: false` (`unverified`) and cannot earn trusted-import status.

### 6.2 Strict Flag Policy & Multi-Context ABI Verification

1. **No flag or forced-include deduplication:** Preserve exact ordered `flags` and exact ordered `forced_includes` (`-include`, `-imacros`). Sequences such as `-std=c99 -std=c11 -std=c99` and repeated unguarded forced headers have order-dependent C semantics; deduplicating them silently changes program meaning.
2. **Strict flag classification (never blanket-drop `-W*`):**
   - **Parse `-Wp,...` and `-Xpreprocessor` explicitly** before warning classification so `-Wp,-D...` or `-Wp,-U...` is never dropped by a warning filter.
   - **Profile-fixed (replaced by `TargetProfile`, recorded):** `-target`, `--target`, `-arch`, `-isysroot`, `-m32`/`-m64`, `-march`/`-mcpu`/`-mtune`, host SDK `-isystem`.
   - **Recipe-allowed (preserved in order):** `-std=c99|c11|c17|gnu99|gnu11|gnu17`, `-fwrapv`, `-fno-strict-aliasing`, `-fno-math-errno`, `-Wno-deprecated-declarations`, `-Wno-unknown-pragmas`.
   - **Unsound — fail closed (`E_UNSUPPORTED_FLAG`):** `-funsigned-char`, `-fsigned-char`, `-fshort-enums`, `-fpack-struct*`, `-fms-extensions`, `-fplan9-extensions`, `-fshort-wchar`, `-funsigned-bitfields`, `-fsigned-bitfields`, `-pthread`, and any unrecognized semantic `-f*`/`-m*` flag.
   - **Preprocessor-affecting driver flags (`-O*`, `-ffreestanding`, `-fPIC`/`-fpic`/`-fPIE`/`-fpie`, `-fstack-protector*`):** Because these alter predefined macros (`__OPTIMIZE__`, `__STDC_HOSTED__`, `__PIC__`/`__PIE__`, `__SSP*`), never drop them silently. Reject them in trusted mode unless explicitly qualified (recording exact predefined-macro deltas and proving no active preprocessor branch depends on them, or marking the import unverified).
   - **Purely non-semantic driver flags (`-g*`, `-pipe`, verified warning-only `-W*` excluding `-Wp,*`, `-c/-S/-E`, `-o`, `-M*`, `-Wl,*`, `-L*/-l*`):** Drop and record in `dropped_flags`.
3. **Multi-context ABI verification without post-include `#undef`:**
   - Run the target profile self-probe (`E_TARGET_PROFILE`) first.
   - Probe **every distinct relevant preprocessing context independently** (grouped by canonical unit options plus source-relative include directory, never first-unit-only), preserving source-relative `#include "..."` lookup.
   - Emit read-only `_Static_assert` probes checking configured target expectations (`SIZEOF_*`, `HAVE_INT128*`, `HAVE_MMAP*`, `HAVE_FORK*`, `WORDS_BIGENDIAN`, `HAVE_LONG_DOUBLE`). Any discrepancy fails closed with `E_ABI_MISMATCH` reporting header, macro, context, found value, and expected value.
   - **No post-include `#undef` override mechanism:** Undefining macros after `#include "config.h"` cannot undo earlier typedefs, struct declarations, or `#ifdef` branches, and `#define HAVE_FORK 0` remains true under `#ifdef HAVE_FORK`. Users must either regenerate target configuration for ILP32/wasm32 or explicitly mark the import unverified (`trusted_import: false`) in the translation report.

### 6.3 Generated-File Isolation & Native Oracle Preservation

Captured generated files under `build_root` (or explicit `--generated-root`) stage strictly under `src/__generated/` with `generated[].kind` in `"source" | "header" | "macro_constants"`, verified SHA-256 digests, no-symlink-escape checks, host system-path deny lists, and caps (`<= 16 MiB`/file, `<= 256 MiB` total).

Fix `compiler/src/recipe.blood:641` so native oracle staging (`translated = false`) preserves original unmodified generated sources and headers separately from translated-only recipe overlays (`extra`/`patches`), keeping native reference comparisons authentic.

### 6.4 Opt-In Integer-Constant Macro Recovery

Build-time macro probing defaults to `macro_recovery: "off"`. Recovery runs only on explicit opt-in at `import`/`scaffold` time (`--macro-recovery explicit --recover NAME[,NAME...]`; caps: `<= 64` names, `<= 32` distinct contexts, 30 s per context, 120 s total, 64 MiB AST -> `E_MACRO_BUDGET`).

**Sound validation (replacing two-evaluation probing):**

1. **Clang ICE & type check:** Validate each macro in a Clang integer-constant-expression context (such as `enum` / `_Static_assert`) paired with `_Generic` restricted to `int`, `unsigned int`, `long`, `unsigned long`, `long long`, `unsigned long long`. Non-ICE expressions, function-like macros, floats, strings, pointers, aggregates, `_Complex`, and 128-bit types fail closed (`E_MACRO_NOT_CONSTANT` / `E_MACRO_UNSUPPORTED_TYPE`).
2. **Builtin exclusion across expansion:** Inspect the macro definition and transitive expansion tokens and fail closed with `E_MACRO_NONDETERMINISTIC` if `__COUNTER__`, `__LINE__`, `__FILE__`, `__DATE__`, or `__TIME__` appears anywhere in the expansion (blocking expressions such as `__COUNTER__ / 4` that can produce equal results on two consecutive evaluations).
3. **Cross-context consistency:** Every distinct TU context must define the macro with identical C type, signedness, width, and constant value (`E_MACRO_UNDEFINED` / `E_MACRO_INCONSISTENT`).
4. **Typed literal reconstruction & deterministic naming:** Freeze results in `src/__generated/macros.json` (`kind: "macro_constants"`):
   ```json
   {
     "schema": 1,
     "target_profile": "wasm32-ilp32-ld64-v1",
     "macros": [{
       "name": "FOO", "blood_name": "FOO", "c_type": "unsigned int",
       "blood_type": "u32", "signed": false, "width": 32,
       "value": "4294967295", "literal": "4294967295u32", "origin": "include/foo.h"
     }]
   }
   ```
   Builds verify `macros.json`'s SHA-256 and reconstruct typed Blood literals (`i32`, `u32`, `i64`, `u64`, including `-2147483648i32`, `-9223372036854775808i64`, and `18446744073709551615u64`) into `generated/code_macros.blood` (`namespace c2gen.macros`). Apply deterministic `safe()` Blood keyword/collision sanitization (`match` -> `match_`; colliding `match_` -> `match__2`, recorded in `blood_name`).

---

## 7. Language Completeness, `link-v2`, Qualified Libc & Honest OS Subset (v0.4)

### 7.1 `link-v2` Grammar, Strict Parser & Sound Weak/Alias/Static Linking

Strict `link-v2` parsing lands in **v0.2**; full weak/alias/static-constructor linking lands in **v0.4**.

**Byte-exact EBNF (`version 2`, UTF-8, LF-terminated, no BOM/CR/tabs/blank lines):**

```ebnf
file        = "version 2" LF unit_rec size_rec { record } ;
unit_rec    = "unit" SP ident SP abi_profile LF ;
abi_profile = "wasm32-ilp32-ld64-v1" ;
size_rec    = "size" SP u32 SP u32 SP u32 SP align SP align LF ;
              (* ro_len rw_len local_cb_count ro_align rw_align *)
align       = "1" | "2" | "4" | "8" | "16" ;
record      = avail_rec | var_rec | fn_rec | alias_rec | want_rec | take_rec
            | ctor_rec | dtor_rec | reloc_rec | root_rec | ef_rec | ef_catch_rec
            | sig_rec | type_rec | site_rec ;

avail_rec   = "avail" SP ("fn" | "var") SP ident SP strength LF ;
var_rec     = "var" SP ident SP section SP u32 SP ident SP strength SP visibility LF ;
fn_rec      = "fn" SP key SP ident SP strength SP visibility SP enc_sig LF ;
alias_rec   = "alias" SP key SP key SP strength SP ("fn" | "var") LF ;
want_rec    = "want" SP ("fn" | "var") SP ident SP strength LF ;
take_rec    = "take" SP u32 SP ident SP strength LF ;
ctor_rec    = "ctor" SP priority SP u32 SP key LF ;        (* priority source_ordinal key *)
dtor_rec    = "dtor" SP priority SP u32 SP key LF ;        (* priority source_ordinal key *)
reloc_rec   = "reloc" SP section SP u32 SP kind SP width SP u32 SP sym_ref SP ref_strength LF ;
root_rec    = "root" SP root_kind SP key LF ;
ef_rec      = "ef" SP key SP ("0" | "1") { SP key } LF ;   (* fn_key direct_throw unguarded_callees... *)
ef_catch_rec= "ef_catch" SP key SP u32 { SP key } LF ;     (* fn_key region_id protected_callees... *)
sig_rec     = "sig" SP key SP enc_sig LF ;
type_rec    = "type" SP key SP enc_type LF ;
site_rec    = "site" SP key SP source_loc LF ;

section     = "ro" | "rw" ;
strength    = "strong" | "weak" ;
ref_strength= "strong" | "weak" | "-" ;                    (* "-" iff kind in {1,2,5} *)
visibility  = "default" | "hidden" ;
kind        = "1" | "2" | "3" | "4" | "5" ;
width       = "4" | "8" ;                                  (* only "4" accepted in ILP32 *)
sym_ref     = ident | "-" ;                                (* "-" iff kind in {1,2,5} *)
root_kind   = "export" | "ctor" | "dtor" | "dl" ;
priority    = u32 ;                                        (* 0..65535; default 65535 *)
key         = ident [ ":" ident ] ;                        (* external sym OR <unit>:<mangled> *)
```

Every consumer (`link.blood`, `driver.blood`, `suggest.blood`) uses the same strict parser, aborting before writing outputs on unknown versions (`E_LINK_VERSION`), syntax/unknown records (`E_LINK_SYNTAX`), ABI mismatches (`E_LINK_ABI`), bad relocations (`E_LINK_RELOC`), type mismatches (`E_LINK_TYPE`), duplicate strong definitions (`E_LINK_DUPLICATE`), or unresolved strong references (`E_LINK_UNRESOLVED`).

**Ten mandatory resolution invariants:**

1. **Reference strength preserved everywhere:** Every external `want`, external `reloc` (kinds `3` and `4`), and `take` carries `strong | weak`. Only explicit `strong` references and mandatory `root` records force resolution. Unresolved weak-only variable or function addresses resolve to `0u32` (excluded from callback tables); unresolved weak direct-call stubs emit `{ let _ = c.bad_call(0u32)?; <zero> }`. Reject nonzero addends on function-pointer relocations (`kind 4` and `kind 5`) with `E_LINK_RELOC`.
2. **Qualified TU-local identities:** `static` functions, constructors, destructors, aliases, effects, and unit-local callbacks carry `<unit>:<mangled>` keys so separate TUs can define `static void init(void)` without colliding.
3. **Separate local callback count from external `take` ordinals:** `size` records unit-local callback count (`local_cb_count`), independent from external `take <ordinal> <sym> <strength>` ordinals (`0, 1, ...`).
4. **Real Clang AST attribute evidence & `weakref`:** Update `compiler/src/tree.blood:295` to parse real Clang AST `AliasAttr`, `WeakAttr`, `ConstructorAttr`, and `DestructorAttr` nodes (including macro-generated attributes and integer priorities). Defer `weakref` explicitly (`E_UNSUPPORTED`) rather than conflating it with exported `alias` definitions.
5. **Inventory all eligible definitions before pruning; resolve winners before following references:** Collect every unit's `avail <fn|var> <sym> <strong|weak>` inventory before pruning (fixing `compiler/src/driver.blood:1350`, where a pruned strong winner could be overlooked behind a weak definition). Resolve winners across the full program first (`>= 2` strong -> `E_LINK_DUPLICATE`; strong beats weak; multiple weak -> first in deterministic `(unit_order, record_index)`), and only then follow winning definitions' outgoing references.
6. **Disable local address folding for weak globals:** `unit.blood:place_constant` and `global_place` must never fold weak globals to unit-local `R_RO`/`R_RW`; emit `(R_VAR, name, 0)` so static initializers carry kind-3 relocations targeting the winner.
7. **Blood `0.0.26`-legal cross-unit bindings (`language.md:44`):** Because Blood `0.0.26` forbids qualifying another file's `priv fn` by namespace, emit non-static C function implementations as package-visible `pub fn <mangled>(mut c: rt.Cx, ...)` inside `namespace c2gen.<unit>`. Post-link `linked/bind.blood` emits one canonical `pub fn rt.Cx.<method(sym)>` wrapper per referenced/exported symbol and alias forwarding to `c2gen.<winner.unit>.<winner.mangled>`. Aliases share their target's callback index (`&alias == &target`).
8. **Link-time structural checks & always-on WebAssembly-style indirect-call shape checks:** Validate strict cross-TU structural `type` signatures at link time even when Blood-level `sig` strings match, preserving `ld64` vs `f64` and distinct pointee types. At runtime on every indirect call, enforce **always-on WebAssembly-style calling-shape checking** (`call_indirect` semantics: exact parameter count, integer/pointer vs `f32` vs `f64` slot classes, variadic/sret shape, treating all 32-bit pointers identically and same-width signed/unsigned integers identically). Pack or pass the expected calling-shape ID alongside `f` and trip `c.bad_call(f)?` (`FAULT_CALL`) immediately on any calling-shape mismatch.
9. **Constructor & destructor ordering:** Filter losing weak definitions **before** priority validation. Sort surviving constructors ascending by `(priority, unit_order, source_ordinal)` and surviving destructors in exact reverse `(descending priority, reverse unit_order, reverse source_ordinal)`.
10. **Structural throw & protected-region effect tracking (`ef` + `ef_catch`):** Emit direct-throw bits, unguarded callee edges (`ef`), and per-region protected-catch callees (`ef_catch`) simultaneously (deleting `?` text scans in `unit.blood:2624` and `deliver.blood`). Solve throwability by least fixpoint (unknown/unresolved/indirect callees throw; recursive strongly connected components without direct throws are non-throwing) while preserving each protected `try`/`catch` region's throw state so catch blocks stay compile-valid after non-throwing optimization.

Mandatory regressions: unresolved weak-only addresses (resolve to `0`), mixed weak+strong unresolved references (fail `E_LINK_UNRESOLVED`), weak global in static initializer overridden by strong global, pruned strong definition winning over weak definition, alias pointer equality, independently named `static` constructors across two TUs, priority-ordered ctors/dtors with weak override, and malformed `.link` / structural signature mismatches.

### 7.2 Control Flow, Dynamic Stack & `R1` Compiler Memory Barrier

**Three-tier frame prologue (`compiler/src/unit.blood`):** Keep hot plain C functions free of `Vec` push/pop overhead:

1. **Tier 1 — Plain static frame (no cleanup, no `setjmp`, no VLA/`alloca`):** Existing inline `c.sp` bump and `c.sp = fp` restore.
2. **Tier 2 — Static frame with `__attribute__((cleanup))` only:** Inline `c.sp` bump + `defer c.leave(fp)` registered first (runs *after* cleanup defers, zero `Vec` ops). Delete pre-defer `c.sp = fp` return rewrites so cleanup functions run above the still-live caller frame.
3. **Tier 3 — Activation with `setjmp`, VLA, or `alloca`:**
   ```blood
   let fp = c.enter_frame(aligned_min_16)?
   let $dyn0 = c.dyn.len()
   defer c.leave_frame(fp, $dyn0)
   // Plus, when the activation calls setjmp:
   let $mk0 = c.mark_floor()
   defer c.release_marks($mk0)
   ```

**`__attribute__((cleanup))` (Blood `0.0.26`-verified):** Blood `0.0.26` allows `defer guard(mut c, p)?` for `Thrown`-failing calls while evaluating `defer` argument expressions at **scope exit**, not registration (`references/errors.md:100`). Force every cleanup variable into frame memory (`mem = true`, excluded from register promotion) so `<l.name>` is an immutable address binding. Co-locate one same-file guard helper `priv fn c2_cleanup_N(mut c: rt.Cx, p: u32)` per cleanup target checking `if c.exc_group == 0u32` before invoking the cleanup function. Normal structured exits run cleanups LIFO before frame rewind; `longjmp` (`JUMP_GROUP`), `exit`/`_Exit` (`EXIT_GROUP`), and fatal faults (`FAULT_GROUP`) skip user cleanups while infallible bookkeeping defers unwind frames. Fail closed on static/global/VLA cleanup variables and `goto`/`switch` crossing cleanup scopes.

**Activation-scoped `setjmp`/`longjmp`:**
- `jmp_buf` stores a 16-byte header (`JMP_MAGIC`, 64-bit `seq` low/high, reserved `0`).
- **Activation lifetime (never lexical `switch` or block exit):** Marks release only via function-level `defer c.release_marks($mk0)` on activation exit, keeping marks live after `switch (setjmp(env))` finishes and across repeated re-entries.
- **Complete continuation coverage:** Lowering must cover the entire remainder of the activation after `setjmp(env)` (including nested control flow) or fail closed on unsupported contexts (`&&`/`||`, non-zero comparisons, call arguments, flattened CFGs, `sigsetjmp`/`siglongjmp`).
- **Full 64-bit `seq`, bounds, cap, and teardown checks:** `Cx.longjmp` validates logical guest bounds (`env >= RT_LO && env + 16 <= c.brk` and backing length), `JMP_MAGIC`, active mark ownership on `c.frames`, and rejects jumps escaping teardown (`c.finalizing != 0 || c.finalized`) with `FAULT_BAD_JMP`. Store target `seq` in `c.jump_target_seq: u64` on `Cx` (avoiding 32-bit truncation). Enforce `<= 256` active marks per activation (`FAULT_STACK` on overflow).
- **Blood `0.0.26`-safe `Cx.landed` (explicit `match`, never `Option` early-return `?`):**
  ```blood
  pub fn Cx.landed(mut c: Cx, k: Mark, env: u32) -> i32 fails { Thrown } {
      let top = match c.frames.last() {
          .Some(f) => f,
          .None => { fail Thrown {} }
      }
      if c.exc_group != JUMP_GROUP || c.exc_data != env || c.jump_target_seq != k.seq
          || k.env != env || k.frame != top {
          fail Thrown {}
      }
      // Verify live MarkSlot for (k.seq, k.env), restore c.sp = k.sp, truncate c.dyn = k.dyn_len,
      // retain k while truncating inner marks, clear exc_* and jump_target_seq, return value (0 -> 1).
  }
  ```

**Dynamic stack (`VLA` and `alloca`) with generation-checked handles:** Each `c.dyn` slot carries a monotonic generation (`DynAlloc { base: u32, end: u32, gen: u32, live: bool, frame: u32 }`). `Cx.enter_dyn_handle(mut c, n: u64)` returns `(base: u32, handle: DynHandle { idx: u32, gen: u32 })`; `Cx.release_dyn(mut c, h: DynHandle)` verifies `c.dyn[h.idx].gen == h.gen` before marking dead, preventing stale releases from freeing reused addresses. Popping dead top slots sets `c.sp = popped.base`. Bounds evaluate once in source order (`<= 0` or checked 64-bit product overflow -> `FAULT_STACK` leaving `sp`/`dyn` unchanged; direct VLA subscript OOB -> non-unwinding `FAULT_OOB`). `alloca(0)` returns 16-aligned `c.sp`; `alloca(n)` lives until `leave_frame`. Accept only `VarDecl` `T[ident]` with one unambiguous local/parameter scalar integer bound and positive constant element size; reject complex bounds, erased VLA parameters (`void f(int a[n])`), pointer-to-VLA, VLA typedefs, multidimensional VLAs, `sizeof(vla)`, flattened-CFG VLAs, and `goto`/`switch` crossing VLA scope.

**`R1` compiler-level memory barrier only (`R2` deferred):** Accept only exact statement-level `GCCAsmStmt` forms `asm [volatile]("" ::: "memory")` (allowing `__asm`/`__asm__`/`__volatile`/`__volatile__`, empty template `""`, empty outputs, empty inputs, single `"memory"` clobber, zero operands). Reject any operand (including volatile or atomic operands), `MSAsmStmt`, `FileScopeAsmDecl`, `asm goto`, and **`R2` (`"+r"`/`"+g"`)** (deferred out of v0.4/v1.0). Explicitly scope `R1` to suppressing `c2blood`'s own hoisting and common-subexpression elimination (CSE) across the barrier, without claiming hardware ordering or downstream Blood/LLVM optimizer fences.

### 7.3 Qualified Pinned `musl` Libc Pilot

Vendor selected upstream files strictly under `runtime/musl/1.2.6/` (no top-level `vendor/` area), pinned in `sources.lock.json` (`musl-1.2.6`, tarball SHA-256 `d585fd3b613c66151fc3249e8ed44f77020cb5e6c1e635a616d3f9f82460512a`). Independently re-verify upstream release signatures and current security advisories before any release publication.

1. **Stage 1 — Qualify `fnmatch` first:** Module `fnmatch` (`src/regex/fnmatch.c`, public `include/fnmatch.h`), `requires: ["core", "text", "wchar"]`, `caps: []`. Isolate c2blood-authored private compatibility shims under virtual `__c2private__/<unit>/` exposed solely in that unit's `-ivfsoverlay` and `-I __c2private__/<unit>` argv. User TUs in the same package cannot see private headers (mandatory negative test: user `#include "locale_impl.h"` fails while `<fnmatch.h>` compiles). Reject depfiles referencing another unit's private overlay and hash private shims with owner unit in `unit-cache-v2`. Qualify via an independent differential oracle comparing translated `fnmatch` against native host compilation of the same vendored `fnmatch.c` across flags, `[[:class:]]`, escapes, multi-byte UTF-8, invalid bytes, `FNM_CASEFOLD`, `errno`, `--opt 0/3`, `debug_safety`, and `alloc_canary`.
2. **Stage 2 — Add `getopt` / `getopt_long` only after prerequisites pass:** Gated on verified `link-v2` weak aliases (`weak_alias(getopt, __posix_getopt)`, `weak_alias(__optreset, optreset)`) and a **legitimate diagnostic sink** (`stdio`, `os_stdio`, or `capture`). Never ship a success-shaped silent no-op sink: selecting `getopt` without one of those three sinks fails closed at recipe validation. Qualify via differential oracle across `optind`, `optarg` borrowed pointer identity, `optopt`, `opterr`, `optreset`, alias address equality, multi-TU shared state, and diagnostic output per sink.
3. **Notices & manifests:** Attach `notices/musl.txt` (verbatim `COPYRIGHT`, tarball SHA-256, vendored file digests, shim attribution, verified advisory status) whenever any musl source or header ships. Exclude `MANIFEST.json` from its own digest table.
4. **Scope boundary:** Six-module expansion (`search`, `strptime`, `regex`, `glob`) stays outside the mandatory v1.0 gate (§10.1).

### 7.4 Honest OS Tier-2 Subset & Executable Capability Gate

**1. Zero-cap static `dl` registry (`dl`, `caps: []`):** Implements `dlopen`, `dlsym`, `dlclose`, `dlerror` over compile-time `dl_symbols` and `dl_plugins` in `RT_DL` (`[0xec00, 0xf000)`), seeded as `root dl` in `link-v2`. Unregistered paths fail cleanly via `dlerror()`; host dynamic libraries are never loaded.

**2. Trimmed `os_process` (`caps: [.Process]`):**
- Standalone `["core", "os_process"]` requires **`.Process` only**, with zero `os_fd`, `SockCaps`, or `FsCaps` dependencies.
- **`system(cmd)`:** Never return `1` unconditionally for `system(NULL)`; verify real shell availability (`/bin/sh` on POSIX, `cmd.exe` on Windows) and return `1` only when available, else `0`. For non-null `cmd`, validate guest C string (`<= 4096`, NUL-terminated), invoke `/bin/sh -c <cmd>` or `cmd.exe /C <cmd>` via `std.sys.Process.run_status` with inherited stdio (avoiding `shell_command`, which requires `.Env`), and match Blood `0.0.26`'s exact `Exit.Signal { number }` field name.
- **`getpid()`:** Call Blood `0.0.26`'s built-in `std.sys.Process.pid()` directly (zero hardcoding: returns the real host OS process ID under `std.sys.SystemProcess` and deterministic `1` automatically under Blood's `std.sys.Process.Test` / `SimHost`).
- **Functional `popen` / `pclose` deferred outside v1.0:** Blood `0.0.26` `Output.stdout` decodes lossy UTF-8 (corrupting binary streams) and synchronous buffering alters child timing and risks deadlock. Remove duplicate `Cx.popen`/`Cx.pclose` definitions from `runtime/stdio.blood` and `runtime/os_stdio.blood`; stage `popen_stub.blood` (`ENOSYS`) only when `stdio`, `os_stdio`, or `os_process` is selected so bare `["core"]` packages never collide with user C functions named `popen`.
- **Unsupported process creation:** `fork`, `vfork`, and `exec*` return `-1` with `errno = ENOSYS`. If `posix_spawn`/`posix_spawnp` is exposed, it returns `ENOSYS` directly as its integer return value per POSIX (without setting `errno`). Test `system` with real compiled helper binaries (`c2_helper_exit`, `c2_helper_echo`).

**3. `fcntl` byte-range locks (`runtime/os_fd.blood`, `runtime/os_fs.blood`, `include/fcntl.h`):**
- Blood `0.0.26` `std.sys.Fs.lock` provides atomic, non-blocking **Open File Description** byte-range locks (`RangeShared`, `RangeExclusive`, `RangeUnlock`, and binary query `RangeTestExclusive`, requiring `len > 0` and `start + len <= MAX_FILE_LEN`). Because OFD locks contend across sibling FDs in the same process and do not drop on sibling-FD close, they cannot emulate classic POSIX process-scoped locks.
- **Deterministic pre-validation:** For every range-lock command, verify `fd` is a live file descriptor, verify `va != 0` and the 4-byte variadic slot at `va` is readable, load `let fp = c.u32(va)`, verify `[fp, fp + 24)` is a valid guest `struct flock`, and validate `l_type` and `l_whence` (`EFAULT`/`EINVAL`).
- **Classic POSIX `F_GETLK` (7), `F_SETLK` (8), `F_SETLKW` (9):** Strictly fail closed returning `-1` with `errno = ENOSYS` after validation.
- **POSIX.1-2024 OFD constants (`include/fcntl.h`):** Define `F_OFD_SETLK = 90`, `F_OFD_SETLKW = 91`, `F_OFD_GETLK = 92`.
  - **`F_OFD_SETLK` (supported):** Require `kind == FILE` and `l_pid == 0` (else `EINVAL`). Resolve `l_whence` (`SEEK_SET`, `SEEK_CUR` via authoritative offset, `SEEK_END` via `Fs.size`), normalize `l_len < 0` with checked `i64` arithmetic (`real_start = base + l_len`, `real_len = -l_len`; reject negative start/overflow with `EINVAL`), fail closed `ENOSYS` if `l_len == 0` (to-EOF unsupported by Blood `Range*`), and dispatch 1:1 onto Blood `0.0.26` `FlockMode.RangeShared` / `RangeExclusive` / `RangeUnlock` (mapping `WouldBlock` to `EAGAIN`).
  - **`F_OFD_GETLK` and `F_OFD_SETLKW`:** Strictly fail closed with `ENOSYS` after validation.
- **Whole-file `flock(2)`:** Preserve `Cx.flock` independently (`Shared`, `SharedNonBlocking`, `Exclusive`, `ExclusiveNonBlocking`, `Unlock`).

**4. Executable capability compile-check gate:** Verify minimal `caps: [...]` positive tests and missing-grant negative tests through **executable entrypoints** with concrete ambient `provide { ... }` providers (since library functions declaring `needs` without an executable provider can legally defer wiring to callers). Keep mutually exclusive modules split across separate fixtures (never combining `stdio` and `capture`; always pairing `capture`, `scan`, and `os_stdio` with `text`) and assert `os_net` triggers non-shareable `Calls` downgrade via `std.sys.Unix`.

---

## 8. Windows Preview Track (Post-v1.0 — Deferred Until After POSIX v1.0 Freeze)

Windows preview is deferred until after POSIX `v1.0` freezes so macOS/Linux hardening stays focused and unblocked. When activated post-v1.0, Windows preview parity is advertised only after all three gates below pass.

### 8.1 Crash-Safe Package Swap Protocol

`std.sys.Fs.exchange` is atomic on POSIX but returns `ENOTSUP` on Windows. All hosts share one destination lock and startup repair entry point, retaining the single-syscall `Fs.exchange` fast path where supported and executing the journaled swap protocol on Windows (or any filesystem returning `ENOTSUP`):

1. **Canonical destination identity & `.Fs`-only lock:** Canonicalize `<parent>` and `<dest>` (rejecting symlink/junction/reparse parents via no-follow `lstat`). Derive lock, stage, backup, preserve, and journal names from a SHA-256 prefix of the **canonical destination path** (`<dest_id>`), preventing collisions across packages or sibling paths. Acquire blocking `std.sys.Fs.lock_path(lock_file, .Exclusive)` for publication/repair and `.Shared` for readers (`verify`, staging copy). Blocking `Fs.lock_path` uses `.Fs` only — **do not add `.Clock` to `compiler/package.blood`**.
2. **Outside-`dest` sibling paths:** Place `stage`, `bak`, `journal`, and `preserve` in `<parent>` strictly outside `<dest>` so interrupted cleanup never leaves `.blood` files inside `<dest>` to break `blood check`.
3. **Honest recovery scope (available Blood `0.0.26` APIs only):** Persist journal transitions atomically via temporary file + `std.sys.Fs.write_durable` + `Fs.rename`. Because Windows directory synchronization is a no-op, explicitly scope the guarantee to **tested process-crash recovery**, not hardware power-loss durability.
4. **Journal schema (strict unknown-key rejection):**
   ```json
   {
     "schema": 1, "txid": "<16-hex>", "dest_id": "<16-hex>", "package": "<pkg>",
     "state": "STAGING|COMMITTING|ROLLING_BACK|CLEANUP|ROLLBACK_FAILED",
     "initial": false, "had_old_generated": true, "installed_package_blood": false,
     "stage": "<sibling>", "bak": "<sibling>",
     "old_tree_hash": "<sha256>", "new_tree_hash": "<sha256>",
     "old_package_blood_sha": "<sha256>", "new_package_blood_sha": "<sha256>"
   }
   ```
5. **Pre-validation & preservation:** Before promoting or deleting any tree, validate complete staged contents and no-follow ownership (`provenance.json` is a regular file, generator `"c2blood"`, package matches, complete tree hash matches manifest, zero extra files or symlinks/junctions). Move any ambiguous or unowned tree to `preserve` outside `dest` and abort rather than deleting it.
6. **Complete state transitions:**
   - *First install (`initial: true`, `dest` absent):* Validate complete `stage`, persist `COMMITTING`, rename `stage -> dest`, verify `dest`, remove journal.
   - *Existing `dest` without old `generated/` (`had_old_generated: false`):* Preserve user wrappers and any existing `package.blood`; install `stage/package.blood` only when absent (`installed_package_blood: true`); rename `stage/generated -> dest/generated`.
   - *Update with existing `generated/` (`had_old_generated: true`):* Persist `STAGING` -> persist `COMMITTING` -> install `stage/package.blood` only if absent -> rename `dest/generated -> bak` -> rename `stage/generated -> dest/generated` -> verify complete `dest/generated` ownership and `new_tree_hash`.
   - *Success path:* Persist `CLEANUP`, verify `bak` ownership and `old_tree_hash`, delete `bak` and `stage`, remove journal (if partial delete leaves unverified residue, move residue to `preserve` outside `dest` and remove journal).
   - *Rollback path (validation failure):* **Persist `ROLLING_BACK` in the journal BEFORE executing any reverse operation** so crash recovery cannot flip back to forward commit. Restore in order: if `dest/generated` matches `new_tree_hash`, rename `dest/generated -> stage/generated`; if `bak` matches `old_tree_hash` and `dest/generated` is absent, rename **`bak -> dest/generated`**; remove `dest/package.blood` only if `installed_package_blood` is true and its SHA matches `new_package_blood_sha`. On any reverse failure, persist `ROLLBACK_FAILED`, preserve all trees outside `dest`, and report exact paths.
7. **Fault-injection gate:** Using an injectable `SwapFs` test double, fail before and after every journal write, `package.blood` move, `dest/generated -> bak`, `stage/generated -> dest`, verification failure, `ROLLING_BACK` persist, mid-`remove_tree(bak)`, corrupt/truncated journal, and symlink/junction injection, then run fresh startup repair and verify destination integrity.

### 8.2 Hardened Pure-Blood PE32+ Import Inspector (`compiler/src/pe.blood`)

Implement a zero-FFI pure-Blood parser over `[u8]` using checked `u64` arithmetic everywhere:

1. **PE32+ strict header validation:** Validate DOS header (`len >= 0x40`, magic `0x5A4D`, `e_lfanew >= 0x40` in bounds), `PE\0\0` signature, COFF machine in `{ 0x8664 (x64), 0xAA64 (ARM64) }`, `nsections` in `1..=96`, optional header magic strictly **`0x20B` (PE32+)** (reject PE32 `0x10B` with `E_PE_BAD_OPTIONAL`), `NumberOfRvaAndSizes` in `2..=16`, and complete data-directory bounds inside `opt_size` and file length.
2. **Consistent zero RVA/size pairs & unique file-backed section mappings:** Reject any inspected data directory where `RVA != 0 && Size == 0` or `RVA == 0 && Size != 0` (`E_PE_BAD_RVA`). Reject overlapping virtual section ranges; require every RVA lookup to map uniquely to a file-backed slice within `[PointerToRawData, PointerToRawData + SizeOfRawData]` and `<= data.len()`.
3. **Import directory (index 1) & in-bounds terminator:** If `ImportRVA == 0 && ImportSize == 0`, report zero imports. Otherwise walk at most 256 20-byte descriptors within `ImportSize`, require an **all-zero 20-byte terminator strictly inside both `ImportSize` and the mapped section bytes** (`E_PE_UNTERMINATED`), require `NameRVA != 0` on non-terminators, validate printable ASCII DLL names (`<= 255` bytes, NUL-terminated inside the mapped section, rejecting `/`, `\`, `:`, trailing `.`/space), and bounds-check 8-byte PE32+ thunk tables (`<= 65,536` entries/DLL).
4. **Delay-load imports (index 13):** When `NumberOfRvaAndSizes > 13`, explicitly inspect Data Directory index 13 — either parsing and enforcing the same allowlist and `.Net` policy on all delay-loaded DLLs, or rejecting nonzero delay-import directories fail-closed with `E_PE_DELAY_IMPORT`.
5. **`ws2_32.dll` calibration against real Windows links:** Base lowercase allowlist: `kernel32.dll`, `synchronization.dll`, `bcrypt.dll`, `vcruntime140.dll`, `vcruntime140_1.dll`, `ucrtbase.dll`, `msvcrt.dll`, `api-ms-win-core-[a-z0-9-]+.dll`, `api-ms-win-crt-[a-z0-9-]+.dll`. Gate `ws2_32.dll` on `.Net` (`E_UNEXPECTED_IMPORT_NET` when absent) and **calibrate the rule empirically against real Windows-linked `.exe` binaries** (`lld-link` / MSVC linker) in `windows-smoke` CI rather than relying on LLVM IR inspection alone.

### 8.3 Runtime Parity & Preview Readiness Gate

Resolve all four requirements together before advertising Windows preview parity:

1. Replace `c.m[0u64..c.mem_len()]` and `c.m.slice_mut(0u64, c.mem_len())` in `unit.blood:1373-1374` and `stmt.blood:294,794-796` with `c.all()` and `c.all_mut()`.
2. Preserve `runtime/bytes.blood`'s logical `c.brk` and `RT_LO` checks across default, `compact_memory`, and Windows modes; retain `IoKind.Other { code: i32 }`.
3. Resolve both **`SyncMode.Stable` fallback** and **`\\?\` `realpath` normalization** across host path validation, Importer v2 response files, and Windows runtime I/O (rejecting drive-relative ambiguity, reserved device names `CON`/`NUL`/etc., trailing dots/spaces, and junction escapes).
4. Pass `windows-smoke` CI on a real Windows runner using pinned Blood `0.0.26` (core + `os_process`, PE32+ positive/negative `ws2_32.dll` checks on real linked executables, and the complete swap fault-injection suite).

---

## 9. v1.0 Production Hardening & Freeze

### 9.1 Host-Owned Resource Isolation (`HostResources` on `Cx`)

In v0.2–v0.4, `runtime/os_fd.blood` and `runtime/os_net.blood` still store raw host descriptors inside guest-writable `RT_LO` memory. For **v1.0**, authoritative host-resource ownership moves entirely into non-overridable core module `runtime/host_res.blood`, stored directly as `pub res: HostResources` on `Cx` (never inside `struct Host`). `Cx` remains non-linear (no `linear` fields on `Cx` or `HostResources`).

```blood
@derive(Copy, Eq)
pub enum FdKind { None, File, Stdin, Stdout, Stderr, Socket }

@derive(Copy, Eq)
pub enum HandleProvider { None, BorrowedStd, Fs, Net }

@derive(Copy)
pub struct HostFdSlot {
    pub live: bool,
    pub cloexec: bool,            // strictly per-FD (independent across dup)
    pub ofde_idx: u32,            // index into HostResources.ofds (0..63)
    pub gen: u32,
}

@derive(Copy)
pub struct HostOfd {
    pub live: bool,
    pub kind: FdKind,
    pub raw_fd: i32,              // authoritative host descriptor; never read from guest memory
    pub offset: u64,              // shared file offset across dup'd FDs
    pub status_flags: u32,        // shared O_NONBLOCK / O_APPEND / access mode
    pub refcount: u32,            // live HostFdSlot count; close raw_fd iff refcount == 0
    pub borrowed: bool,           // true for host stdin/stdout/stderr; never closed by guest
    pub provider: HandleProvider, // pins responsible service provider over handle lifetime
}

@derive(Copy)
pub struct HostSockSlot {
    pub live: bool,
    pub fd_idx: u32,
    pub state: u32,
    pub flags: u32,
    pub gen: u32,
}

pub struct HostResources {
    pub fds: Vec<HostFdSlot>,     // 64 slots
    pub ofds: Vec<HostOfd>,       // 64 slots
    pub socks: Vec<HostSockSlot>, // 64 slots
    pub next_gen: u32,
}
```

Five isolation invariants govern v1.0 execution:

1. **Opaque guest descriptor index (`0..63`):** Every OS syscall resolves `fd` via `c.res.fds[fd]` -> `c.res.ofds[slot.ofde_idx]` and borrows `std.os.Fd` solely from `HostOfd.raw_fd`. Delete every code path that reads a raw host descriptor from guest memory.
2. **Exact single-close & POSIX `dup` split:** `dup`/`dup2` allocates a new `HostFdSlot` with `cloexec = false` targeting the same `ofde_idx` and increments `ofde.refcount`. Seeking and `F_SETFL` update `HostOfd` (shared across duplicates); `F_SETFD` updates `HostFdSlot.cloexec` (per-FD). Closing an FD marks the `HostFdSlot` dead and decrements `ofde.refcount`; only when `refcount == 0` and `!ofde.borrowed` does the runtime close `raw_fd` via its pinned `provider` (`Fs.close_quiet` or `Net.close_quiet`) and clear `HostOfd`.
3. **Provider pinning & unconditional teardown:** `host_close_all(mut c)` inside `Cx.finalize()` iterates `c.res.ofds`, skips borrowed standard streams, and closes every remaining live host handle exactly once through its pinned provider. Guest memory corruption cannot forge foreign host handles or bypass cleanup.
4. **Snapshot safety:** Guest memory snapshots never serialize or restore live raw host handles; restoring a snapshot requires a clean closed `HostResources` state.
5. **`RT_LO` shadow retirement:** Document `RT_OS_FD` (`[0xba00, 0xc400)`) and `RT_NET` socket table (`[0x5100, 0x6900)`) in `runtime/memmap.blood` as non-authoritative guest caches/reserved once `HostResources` lands.

### 9.2 Frozen Compatibility Contract & Qualification Gates

v1.0 freezes and publishes:

1. **Supported C subset & published exclusion ledger:** `docs/compatibility.md` enumerates every supported C11/GNU11 construct, ABI guarantee, runtime module, OS call, and explicit exclusion, backed by positive and negative tests.
2. **Reproducible cross-host qualification:** Offline `install.sh --from-dir` rehearsal, deterministic `unit-cache-v2` rebuilds, `C2R2` + `tools/repro.py` bundles, non-shrinking `tests/corpus_ledger.json`, and bounded 1–2 hour release fuzz soak pass across Tier-1 POSIX hosts (macOS arm64, Linux x86_64/arm64).
3. **Strict genericity verification:** Audit `compiler/src/` and `runtime/` to confirm zero library-specific branches, hidden flags, or silent compatibility shims.

---

## 10. Post-v1.0 Optional Expansions, Upstream Blood RFCs & Permanent Non-Goals

### 10.1 Post-v1.0 Optional / Non-Blocking Expansions

None of the capabilities below blocks v1.0; each graduates independently once verified:

- **Six-module musl libc expansion:** Add `search`, `strptime`, `regex` (requiring patched `CVE-2026-107891`), and `glob` (requiring explicit recipe opt-in to `os_fs` + `os_env` and keeping any `getuid`/`passwd` fallback strictly TU-internal without exporting a fake `getuid()`). `iconv` remains a separate fetched pin rather than embedded assets.
- **Streaming, binary-safe `popen`:** Built on Blood `0.0.26` `std.sys.spawn_io` with raw byte draining (avoiding `Output.stdout`'s lossy UTF-8 decoding), bounded streaming lifecycle, inherited stderr, and non-deadlocking child teardown.
- **Host-side Multi-Instance `Pool` (`scaffold.blood`):** Deferred outside v1.0 until end-to-end **generated-guest** execution under `std.tasks.run_workers` (`PoolTasks`, `.Scheduler`, `compact_memory: true`) passes with fresh compact pure contexts per worker, concrete `rt.World` provider wiring (`rt.World` is a requirements bundle, not a provider), checked channel sends, exactly one reply per job, bounded cancellation, and unconditional `Cx.finalize()` teardown.
- **v0.5 Demand-Driven Extended Types & SIMD:** Built on reserved `ctype.blood` IDs `14..17` and `FeatureSet`: `__int128` (`rt.W128`, limb-shift test literals); `_Complex float`/`_Complex double` (`rt.C32`/`rt.C64`, keeping `_Complex long double` rejected); computed `goto` with pre-dispatch `1..N` bounds checking (`FAULT_BAD_JMP`); generic `vector_size` + Tier A `wasm_simd128.h` with coordinated `> 16`-byte alignment across `unit.blood`, `link.blood`, stack frames, `enter_dyn`, and `aligned_alloc`. Blood `0.0.26` already ships `std.simd.u64x2`/`u64x4`/`u64x8`; scalar fallback covers genuine 0.0.26 gaps (`i64x2`, `u16x8`, `simd_bitcast`, saturating/dot ops) until RFC #2 lands.
- **Windows Tier-1 Graduation:** Port Python verification tooling (`tools/platform.py`, `tools/pe.py`, `tools/measure.py`), `windows-verify` CI (`smoke` + `negative`), Windows release zip + `install.ps1 --from-dir` rehearsal, and PowerShell completions.
- **Blood-Native Clang Cutover & `wasm2blood` v2.0:** Keep Clang behind `compiler/src/frontend.blood` comparing semantic artifacts independently from truthful provenance; build `wasm2blood` as a separate typed Wasm IR (`compiler/src/wasm/`) reusing `Thrown` exception handling and C header `layouts` (no DWARF).

### 10.2 Upstream Blood RFCs

| RFC | Requested Blood Primitives | Why `c2blood` Needs Them |
|---|---|---|
| **RFC #1 — Concurrent Memory & Futex** | `std.Vec.zeroed_atomic_u8(n)`, `shareable struct std.sync.SharedBytes` / `BytesView` (checked 1/2/4/8-byte aligned atomics, zero non-atomic `[u8]` aliasing), address-keyed `std.sync.wait_u32_at` / `notify_at`. | Unlocks real multi-threaded `pthreads`, `_Thread_local`, and C11 `<stdatomic.h>` on Blood's existing `std.sys.Threads` under `.Scheduler`. |
| **RFC #2 — Range Locks, Networking, SIMD & Scale** | (a) `std.sys.Fs` blocking byte-range locks (`RangeSharedBlocking`, `RangeExclusiveBlocking`), `len == 0` to-EOF range support, and metadata-returning `RangeQueryLock` (`{ kind, start, len, pid }`) — noting non-blocking `RangeShared`/`RangeExclusive` already ship in Blood `0.0.26`. (b) `std.sys.Net.accept_peer` and typed cross-platform socket options (`Live` + `SimNet`). (c) Missing `std.simd` primitives: `i64x2`, `u16x8`, and zero-cost `simd_bitcast` (noting `u64x2`/`u64x4`/`u64x8` already ship in Blood `0.0.26`). (d) Permanent tracking lane (`docs/upstream-blood-watch.md`) for Blood `#3423` (inlining at scale) and `#12125` (ThinLTO shard skew). | Enables `F_OFD_SETLKW`, `F_OFD_GETLK`, and to-EOF locks without races; completes socket/SIMD parity; prevents release-mode compiler regressions. |
| **RFC #3 — Blood-Clang AST Bridge** | Native in-process C AST bridge behind `compiler/src/frontend.blood` preserving identical `TargetProfile` semantics. | Eliminates Clang JSON subprocess overhead while keeping external Clang as a permanent differential oracle. |

### 10.3 Explicit Cuts & Permanent Non-Goals

| Permanently Excluded / Cut | Rationale & Supported Alternative |
|---|---|
| **Inline assembly `R2`–`R15` (value barriers, x86/ARM instructions, `cpuid`, `rdtsc`, `rep stosb`, naked functions)** | `R3`–`R15` are invalid/unreachable under `wasm32`; `R2` no-ops cannot establish downstream optimizer barriers. Only verified `R1` compiler-level memory barriers (`asm [volatile]("" ::: "memory")`) are accepted. |
| **Writable shared host `mmap` (`c2_shm`, zero-copy shared `Vec<u8>`)** | Unsound aliasing and lost concurrent updates. Use explicit bounds-checked copy I/O or post-v1.0 `SharedBytes`. |
| **Guest `fork()`, `vfork()`, `exec*`, and synchronous `posix_spawn` emulation** | Cannot clone host processes honestly; synchronous `posix_spawn` deadlocks parent/child protocols. Use trimmed `os_process` (`system`) or post-v1.0 host `Pool` / `pthreads`. |
| **Live host signal delivery (`os_signal`)** | `std.sys.SignalWatcher` is `linear` and cannot live on `Cx`; loop-edge polling ruins hoisting and complicates `longjmp`/mask restoration. |
| **Native `.so`/`.dylib`/`.dll` loading & arbitrary host FFI** | Breaks pure-Blood safety and capability isolation. Use static `link-v2` weak/alias symbols and zero-cap compile-time `dl` registries. |
| **Textual LLVM-IR `--cross-check` rewriter** | Fragile against ABI coercions, evaluation order, and `qsort`. Replaced by `Tree`-based boundary/shadow cross-check. |
| **Beyond-Relooper CFG structurer** | `flat.blood` already structures ordinary `goto` exits cleanly; no bottleneck justifies a second CFG structurer. |
| **Tier B ISA SIMD headers (`emmintrin.h`, `arm_neon.h`)** | High ISA-specific maintenance cost; portable SIMD uses scalar code or post-v1.0 `wasm_simd128.h`. |
| **DWARF debug-info layout parser** | High parser attack/bug surface; C header `layouts` probes already recover exact layouts. |
| **LP64 guest target & Wasm backend expansion** | LP64 rewrites 30+ runtime files and doubles verification surface; Wasm backend stays outside v1.0. |
| **Source-level C++ AST transpilation & 72-hour blocking release soaks** | Frontend remains pure C11/GNU11; continuous nightly fuzzing + bounded 1–2 hour release soak replaces blocking multi-day soaks. |
| **Post-include `#undef` overrides, blind regex `config.h` rewriting, and unsound flag allowlists** | Silently alter C semantics and invalidate native reference comparisons. Require genuine target configuration or fail closed. |

---

## 11. Milestone Execution & Verification Checklist

Engineers implement and verify the four production milestones in strict order:

1. **v0.2 Execution Order:**
   - Land `TargetProfile` (`frontend.blood`), `T_LDOUBLE = 13` (`ctype.blood`, `abi.blood`, `unit.blood`), `L`-suffixed `include/float.h`, `*l`/`strtold`, and the full `long double` differential suite.
   - Land `runtime/memmap.blood`, strict `var_*` parsing (`link.blood`), non-tautological `validate_memmap`, `RuntimeRegistry` (`recipe.blood` + `tools/inputs.py`), and five-file `assets_*.blood` split (deleting `assets.blood`).
   - Land strict `link-v2` parser base, `unit-cache-v2` (deleting `driver.blood:1258` bypass), and `ro_lo`/`ro_hi` (`at.blood`).
   - Land `FAULT_*` `0..12`, `bad_call(f)`/`unreachable()` fixes, host-controlled terminal state on `Cx`, `FaultInfo` + `Context.fault()`, constructor failure snapshots, and collision fixtures (`fault`, `finalize`, `enter_dyn`).
   - Land semantic `Q_CONST`/`Q_VOLATILE` (deleting `is_const_text`), `Cx.write_ok(mut c, ...)`, hoist suppression under `DEBUG_SAFETY`, and authoritative `AllocMeta` canaries + quarantine (both with and without canaries).
   - Land `C2R2` 36-byte wire format, isolated native ASan/UBSan `Driver`, honest replay/bisection (`k` fix, `committed_record_count`, `unknown_failing_index`), `tools/repro.py`, `oracle.json` v1, `tests/corpus_ledger.json`, and offline `install.sh --from-dir <release-dir> --dir <prefix>/bin` rehearsal.
2. **v0.3 Execution Order:**
   - Land `c2blood-cc`/`c2blood-ar` wrappers in `assets_wrappers.blood`, response-file snapshot/tokenization, non-mutating `-MM` dep probes, and complete-session final-target selection.
   - Land `recipe.json` `schema: 2` (`macro_ops`, `include_paths` with `idirafter`, ordered repeated `forced_includes`, `src/__generated/`, coordinated 4-consumer `stack_size`), unified CLI `--json` error envelopes (`E_UNSUPPORTED_FLAG`, `details` inside `error`, unhealthy `doctor --json` exiting `1`), and native original staging fix (`recipe.blood:641`).
   - Land multi-context ABI `_Static_assert` verification (no post-include `#undef`), strict flag classification (explicit `-Wp,...`, qualified/rejected `-O*`/`-ffreestanding`/PIC/PIE/stack-protector), and opt-in Clang-ICE macro recovery excluding context-dependent builtins across expansion.
3. **v0.4 Execution Order:**
   - Land full `link-v2` weak/strong/alias/static-ctor/winner-before-prune resolution, real Clang AST attribute parsing (`tree.blood:295`), package-visible cross-unit bindings (`language.md:44`), always-on WebAssembly-style calling-shape checks on indirect calls, and `ef`/`ef_catch` structural throw tracking.
   - Land three-tier frame prologues, `__attribute__((cleanup))`, activation-scoped `setjmp`/`longjmp` (64-bit `c.jump_target_seq`, explicit `match` in `landed`, bounded marks, teardown-escape rejection), generation-checked VLA/`alloca`, and `R1`-only compiler memory barrier.
   - Land qualified `fnmatch` (`runtime/musl/1.2.6/`, `__c2private__/<unit>/` VFS isolation, `notices/musl.txt`, differential oracle), then `getopt` once weak aliases and real diagnostic sinks (`stdio`/`os_stdio`/`capture`) pass.
   - Land static zero-cap `dl`, trimmed `os_process` (`.Process` only, `Process.pid()`, `system(NULL)` real check, deferred `popen` returning `ENOSYS` without core collisions), `F_OFD_SETLK` + fail-closed classic POSIX locks, and executable capability compile-check tests.
4. **v1.0 Execution Order:**
   - Land `runtime/host_res.blood` (`HostResources` directly on `Cx` with split `HostFdSlot`/`HostOfd`, pinned providers, exact single close, snapshot isolation, retiring guest `RT_LO` FD/socket authority) while preserving custom `support/host.blood` recipes (`recipes/lua`).
   - Freeze `docs/compatibility.md`, pass full Tier-1 POSIX release rehearsal, non-shrinking corpus ledger, bounded release fuzz soak, and strict genericity audit.

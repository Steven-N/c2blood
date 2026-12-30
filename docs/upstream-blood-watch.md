# Upstream Blood Watch Lane

This document is `c2blood`'s permanent tracking lane for upstream [Blood](https://github.com/anomalyco/blood) standard library primitives, runtime capabilities, and compiler scaling work (per Section 10.2 of [docs/production-spec.md](production-spec.md)).

**Pinned Baseline:** Blood `0.0.28` (`#43475fb3`, store vintage `#b6a0044a`).

None of the items tracked here block `c2blood` `v1.0`. Each capability graduates into a post-v1.0 release only after the corresponding upstream Blood primitive ships, passes `c2blood`'s qualification tests, and updates `TESTED_BLOOD_VERSION` cleanly.

---

## 1. Already Shipped in Blood `0.0.28` (Verified Ground Truth)

To keep upstream requests accurate and avoid duplicating shipped capabilities, the following primitives are already present in Blood `0.0.28` and actively relied on by `c2blood`:

| Blood `0.0.28` Primitive | Current Use or Readiness in `c2blood` |
| --- | --- |
| `std.sys.Fs.lock` non-blocking Open File Description (OFD) range modes: `FlockMode.RangeShared`, `RangeExclusive`, `RangeUnlock`, and binary query `RangeTestExclusive` (`len > 0`, `start + len <= MAX_FILE_LEN`) | Directly backs POSIX.1-2024 `F_OFD_SETLK` in `runtime/os_fs.blood` and `runtime/os_fd.blood`. |
| `std.simd.u64x2`, `std.simd.u64x4`, `std.simd.u64x8` | Single Instruction, Multiple Data (SIMD) 64-bit unsigned vectors already available for future post-v1.0 `wasm_simd128.h` lowering; only the genuinely missing vector primitives remain in RFC #2 below. |
| `std.sys.Process.pid()` and `Exit.Signal { number }` | Directly backs `getpid()` and `system()` in `.Process`-only `runtime/os_process.blood` (live host PID under `SystemProcess`, deterministic `1` under `std.sys.Process.Test` / `SimHost`). |
| `std.sys.spawn_io` | Available foundation for future post-v1.0 binary-safe streaming `popen` (avoiding `Output.stdout`'s lossy UTF-8 decoding). |

---

## 2. Structured Upstream Blood RFCs

### RFC #1 — Concurrent Memory and Futex Primitives

**Status:** Requested upstream (post-v1.0 blocker for true multi-threaded `pthreads`).

**Requested Blood Primitives:**
- `std.Vec.zeroed_atomic_u8(n)` for allocating zero-initialized atomic byte storage.
- `shareable struct std.sync.SharedBytes` and `BytesView` providing checked 1-, 2-, 4-, and 8-byte aligned atomic operations with zero non-atomic `[u8]` aliasing.
- Address-keyed futex wait/wake operations `std.sync.wait_u32_at` and `std.sync.notify_at`.

**Why `c2blood` Needs This:** Blood `0.0.28` already ships `std.sys.Threads` under `.Scheduler`, but guest linear memory (`Cx.m: Vec<u8>`) cannot be shared safely across OS threads without atomic byte backing and wait/wake primitives. RFC #1 unlocks true multi-threaded `pthreads`, `_Thread_local`, and concurrent C11 `<stdatomic.h>` without unsound non-atomic aliasing.

**Current `v1.0` Behavior:** `c2blood` remains strictly single-threaded (`st_pthread` fails closed with `ENOSYS` on `pthread_create`, `-pthread` fails with `E_UNSUPPORTED_FLAG`, and opt-in `single_threaded_atomics` serves single-threaded guests only).

---

### RFC #2 — Blocking Range Locks, Networking Parity, Remaining SIMD, and Compiler Scale

**Status:** Requested upstream and tracked permanently across four sub-items.

| Sub-Item | Requested Upstream Addition or Fix | Current `v1.0` Behavior and Impact |
| --- | --- | --- |
| **2a. Blocking & queryable byte-range locks (`std.sys.Fs`)** | Add `FlockMode.RangeSharedBlocking` and `RangeExclusiveBlocking`, support `len == 0` meaning "through end of file", and add a metadata-returning `RangeQueryLock` returning `{ kind, start, len, pid }`. *(Non-blocking `RangeShared`/`RangeExclusive`/`RangeUnlock` with `len > 0` already shipped in Blood `0.0.26` and verified in `0.0.28`.)* | `F_OFD_SETLK` (`len > 0`) works in `v1.0`; `F_OFD_SETLKW`, `F_OFD_GETLK`, and `l_len == 0` to-EOF requests fail closed with `errno = ENOSYS` until RFC #2a lands. |
| **2b. Socket parity (`std.sys.Net`)** | Add `std.sys.Net.accept_peer` and typed cross-platform socket options implemented consistently across both `Live` and `SimNet`. | Removes host-specific workarounds in `runtime/os_net.blood` and enables deterministic simulated-network tests for peer addresses and socket options. |
| **2c. Remaining `std.simd` primitives** | Add `i64x2`, `u16x8`, zero-cost `simd_bitcast`, and saturating/dot-product operations. *(64-bit unsigned `u64x2`/`u64x4`/`u64x8` already shipped in Blood `0.0.26` and verified in `0.0.28`.)* | Enables full hardware-backed lowering for post-v1.0 `wasm_simd128.h` without scalar fallback paths for the missing integer vector lanes and bitcasts. |
| **2d. Compiler scaling watch: Blood `#3423` (inlining at scale)** | Track Blood optimizer inlining behavior on large generated C translation units (such as SQLite's amalgamation and large multi-unit packages) under `--opt 3`. | Prevents compile-time and code-size cliffs on large ports. Today `c2blood` mitigates compiler scaling cliffs by capping generated asset helper functions at `<= 256 KiB` and match arms at `<= 128 KiB`. |
| **2e. Compiler scaling watch: Blood `#12125` (ThinLTO shard skew)** | Track uneven LLVM ThinLTO (parallel link-time optimization) codegen shard distribution when linking large generated Blood packages under `--opt 3`. | Eliminates parallel link tail latency on large multi-unit translated C libraries where one heavy codegen shard dominates total wall time. |

---

### RFC #3 — Blood-Native Clang AST Bridge

**Status:** Architectural target behind `compiler/src/frontend.blood`.

**Requested Capability:** An in-process Blood-native C frontend / Clang AST bridge that implements `c2blood`'s `Frontend` seam and populates `Tree` intermediate representation (IR), documented in [docs/frontend-ir.md](frontend-ir.md), while preserving exact `wasm32-ilp32-ld64-v1` target semantics.

**Why `c2blood` Needs This:** Eliminates external `clang -ast-dump=json` subprocess spawning and large JSON parsing overhead during incremental and cold builds. Even after a native bridge lands, external Clang remains a permanent differential oracle verifying that semantic generated outputs (`tree_sha256`, excluding provenance metadata) remain identical.

---

## 3. Blood Toolchain Upgrade Checklist

Before bumping `TESTED_BLOOD_VERSION` in `compiler/src/driver.blood` to a newer Blood release, verify every item below in order:

1. Re-audit Blood's `std.sig` and `blood guide packages` against `package_capability_tokens()` and `service_registry()` in `compiler/src/recipe.blood` (and `tools/inputs.py`) to confirm exact capability tokens and shareable vs non-shareable service classification.
2. Check whether any RFC #1, #2, or #3 primitive or Blood `#3423`/`#12125` fix landed, and update Section 1 and Section 2 of this file to match empirical behavior.
3. Run `./ci full`, `./ci sanitized`, `./ci slt`, `python3 -B tools/audit_genericity.py`, and `python3 -B tools/release.py --rehearse`, recording measured compile times and binary sizes for large multi-unit packages (`lua` and `sqlite`) to catch `#3423`/`#12125` regressions early.

# `c2blood` v1.0 Compatibility Contract

This document is the frozen `v1.0` compatibility contract for `c2blood` on pinned **Blood `0.0.28`** (`#43475fb3`, store vintage `#b6a0044a`). `c2blood` translates reviewed, portable C11 and GNU11 libraries into self-contained pure Blood packages with no foreign function interface (FFI) and no C shared libraries linked into the final binary.

Tier-1 POSIX hosts are macOS arm64, Linux x86_64, and Linux arm64. A clean compile verifies syntax, types, and cross-unit linkage, not full C behavioral equivalence; qualify every port against native C using differential tests on the exact inputs, flags, and configuration you intend to ship.

`c2blood` separates three distinct security and authority mechanisms so callers can reason about each independently:

- **Guest memory fault trapping** records invalid guest memory operations, stack exhaustion, bad indirect calls, allocator errors, and bad jumps through structured `FAULT_*` codes and Blood's `Thrown` exception channel.
- **Blood package capabilities** restrict ambient host access via `caps: [...]` in `package.blood`. Pure generated packages emit `caps: []`, which denies ambient host capabilities without preventing a caller from passing an explicit service implementation through `needs`. Omitting `caps` in a Blood manifest grants all ambient host capabilities.
- **Host-owned resource isolation (`HostResources`)** keeps authoritative OS file descriptors, open file descriptions, and socket handles on host fields of `Cx` rather than in guest-writable memory.

Translated C still runs inside a flat 32-bit byte vector (`Vec<u8>`) without per-object bounds proofs. `c2blood` is not a hostile-code sandbox; translate reviewed C code and enforce public input limits in your Blood wrapper.

---

## 1. Target Data Layout (`wasm32-ilp32-ld64-v1`)

`compiler/src/frontend.blood` defines one frozen target profile, `wasm32-ilp32-ld64-v1`, enforced identically across AST parsing, preprocessing probes, layout extraction, libc compilation, and incremental unit caches (`unit-cache-v2`). `c2blood` passes `-target wasm32-unknown-unknown -Xclang -mlong-double-64` together with `-x c -std=gnu11 -nostdinc -fno-builtin`, `-U__SIZEOF_INT128__`, `-isystem __c2include`, and strict `-Werror=*` flags. Clang dumps a JSON abstract syntax tree and never emits WebAssembly code; the synthetic target exists solely to guarantee one host-independent little-endian **ILP32** (32-bit `int`, `long`, and pointers) data layout across macOS and Linux.

| C Type or Property | Size (Bytes) | Alignment (Bytes) | Contract |
| --- | ---: | ---: | --- |
| `_Bool`, `char`, `signed char`, `unsigned char` | 1 | 1 | Little-endian; plain `char` is signed. |
| `short`, `unsigned short` | 2 | 2 | Standard two's-complement integer layout. |
| `int`, `unsigned int`, `long`, `unsigned long` | 4 | 4 | ILP32 width regardless of host LP64 (64-bit `long` and pointers) layout. |
| `void *`, function pointers, `size_t`, `ptrdiff_t`, `wchar_t`, `wint_t` | 4 | 4 | Object addresses are 32-bit offsets into `Cx.m`; function pointers use dispatch IDs in the upper 256 MiB. |
| `long long`, `unsigned long long` | 8 | 8 | 64-bit little-endian integer. |
| `enum` (default) | 4 | 4 | Default enums are 4 bytes; `__attribute__((packed))`, fixed underlying types, and wide enums exceeding 32 bits are preserved. |
| `float` | 4 | 4 | IEEE-754 binary32. |
| `double` | 8 | 8 | IEEE-754 binary64. |
| `long double` | 8 | 8 | Full IEEE-754 binary64 (`mant_dig = 53`, `dig = 15`, `min_exp = -1021`, `max_exp = 1024`, `decimal_dig = 17`). |

`long double` is represented in the compiler as a distinct type (`T_LDOUBLE`, structural link signature `ld64`) rather than aliased to `double` (`f64`). Public `include/float.h` defines `LDBL_MAX`, `LDBL_MIN`, `LDBL_EPSILON`, and `LDBL_TRUE_MIN` with explicit `L`-suffixed literals so `_Generic(LDBL_MAX, long double: 1, double: 2)` selects `long double`. Runtime support includes all declared `*l` wrappers in `runtime/math.blood`, `strtold` in `runtime/number.blood`, `%Lf`/`%Le`/`%Lg`/`%La` formatting and scanning, 8-byte variadic slots (`va_arg(ap, long double)`), and `_Atomic(long double)` when `single_threaded_atomics` is enabled.

### Guest Address Space Layout

Each live guest instance (`Cx` in `runtime/cx.blood`) owns an isolated 32-bit address space partitioned by `runtime/memmap.blood`. By default on POSIX hosts, `Cx.m` reserves `0x100000010` bytes (just over 4 GiB) of demand-paged virtual address space so resident memory reflects only pages actually written. Setting `"compact_memory": true` in `recipe.json` starts at 16 MiB and grows dynamically when running many concurrent instances.

| Guest Range | Default Size | Region | Contract |
| --- | --- | --- | --- |
| `[0x0000, 0x1000)` | 4 KiB | Null guard page | Always zero; writes trap with `FAULT_NULL_DEREF` under `debug_safety: true`. |
| `[0x1000, 0x10000)` | 60 KiB | `RT_LO` fixed runtime window | Contiguous, non-overlapping zones declared in `runtime/memmap.blood` (`errno`, allocator bins, scratch buffers, `stdio`, `time`, `wchar`, `dl`, etc.). |
| `[0x10000, STACK_HI)` | 8 MiB (configurable) | Shadow stack | Holds frames, 16-byte-aligned call frames, variadic slots, variable-length arrays (VLAs), and `alloca`. Configurable in `recipe.json` `schema: 2` via `stack_size` (`65536..=67108864`, 4 KiB-aligned), which updates `STACK_HI` and `DATA_LO` across runtime, linker, allocator, and units. |
| `[DATA_LO, rw_end)` | Up to 64 MiB | Static image | Up to 16 MiB per static object. Semantic read-only data `[ro_lo, ro_hi)` precedes writable globals starting on a 4 KiB boundary (`ro_lo == ro_hi` when a program has zero read-only data). |
| `[heap_lo, 0xf0000000)` | Up to ~3.75 GiB | Guest heap | Managed by a segregated-fit (TLSF) and slab heap allocator; optional logical cap via `Cx.set_memory_limit(bytes)` returns `NULL` with `errno = ENOMEM`. |
| `[0xf0000000, 0xffffffff]` | 256 MiB | Function-pointer IDs | Package-scoped indirect dispatch identifiers; IDs from one package have no meaning in another and cannot cross Blood's typed `Calls` service boundary. |

---

## 2. Supported C11/GNU11 Subset and Linker (`link-v2`)

`c2blood` defaults to GNU11 and accepts `-std=c99`, `-std=c11`, `-std=c17`, `-std=gnu99`, `-std=gnu11`, and `-std=gnu17`, along with `-fwrapv`, `-fno-strict-aliasing`, `-fno-math-errno`, `-Wno-deprecated-declarations`, and `-Wno-unknown-pragmas`. Unsupported flags fail closed with `E_UNSUPPORTED_FLAG`. Preprocessor-affecting driver flags (`-O*`, `-ffreestanding`, `-fPIC`/`-fpic`/`-fPIE`/`-fpie`, `-fstack-protector*`) are never silently dropped during import.

| Area | Supported in `v1.0` | Fail-Closed Boundaries |
| --- | --- | --- |
| Multi-file linking (`link-v2`) | Versioned `.link` metadata (`version 2`); strong and weak symbol definitions and references; winning definitions resolved across the full program before export pruning; function and variable aliases sharing target callback identity (`&alias == &target`); `default` and `hidden` visibility; multi-file static and external constructors/destructors sorted by `(priority, unit_order, source_ordinal)` (and exact reverse for destructors). | Malformed `.link` files (`E_LINK_VERSION`, `E_LINK_SYNTAX`), ABI mismatches (`E_LINK_ABI`), duplicate strong definitions (`E_LINK_DUPLICATE`), unresolved strong references (`E_LINK_UNRESOLVED`), cross-unit structural type mismatches (`E_LINK_TYPE`), and non-zero addends on function-pointer relocations (`E_LINK_RELOC`) abort linking before output is written. Unresolved weak-only references resolve to `0`; calling a null weak function trips `FAULT_CALL`. `weakref` is rejected (`E_UNSUPPORTED`). |
| Indirect function calls | Strict cross-file structural C type checking at link time (keeping `ld64` distinct from `f64` and preserving pointee types), paired with always-on WebAssembly-style calling-shape checks at runtime on every indirect call (exact parameter count, integer/pointer vs `f32` vs `f64` slot classes, and variadic/struct-return shape). | Any null target, invalid dispatch ID, or calling-shape mismatch immediately calls `Cx.bad_call(f)`, recording `FAULT_CALL` with callee ID `f` and unwinding via `Thrown`. |
| Cleanup attributes | `__attribute__((cleanup(fn)))` runs cleanup callbacks in last-in, first-out (LIFO) order on normal block/function exit before frame rewind, without forcing heap or vector overhead onto plain functions. | Cleanup variables are forced into frame memory. `longjmp`, `exit`/`_Exit`, and fatal faults skip user cleanups while unwinding frames. Static, global, or VLA cleanup variables and `goto`/`switch` transfers crossing a cleanup scope fail closed at compile time. |
| Nonlocal jumps (`setjmp` / `longjmp`) | Activation-scoped `setjmp`/`longjmp` where jump marks remain live for the full function activation (including after `switch (setjmp(env))`, inside flattened control flow with `goto`/loops/switches, and across repeated re-entries), tracked with 64-bit monotonic sequence numbers (`c.jump_target_seq`) and `volatile` locals in guest memory. | Maximum 256 distinct active marks per activation (`FAULT_STACK` on overflow; re-arming the same `jmp_buf` supersedes its prior mark). Invalid, stale, forged, out-of-bounds, or teardown-escaping `jmp_buf` values unwind with `FAULT_BAD_JMP`. Unsupported `setjmp` expression contexts (`&&`/`||`, non-zero comparisons, call arguments) and `sigsetjmp`/`siglongjmp` fail closed at compile time. |
| Dynamic stack (`VLA` and `alloca`) | Generation-checked dynamic stack allocations (`DynAlloc` / `DynHandle`) for single-dimensional `T[ident]` VLAs with one unambiguous local or parameter integer bound evaluated once, and `alloca(n)` lasting until activation exit (`alloca(0)` returns 16-byte-aligned `c.sp`). | Bound `<= 0` or checked 64-bit byte-length overflow trips unwinding `FAULT_STACK` without moving `sp`. Direct VLA index out-of-bounds trips non-unwinding `FAULT_OOB`. Multidimensional VLAs, complex bounds, erased VLA parameters, pointer-to-VLA, VLA typedefs, `sizeof(vla)`, VLAs inside flattened control-flow graphs, and jumps crossing VLA scope fail closed at compile time. |
| Inline assembly (`R1` barrier) | Statement-level compiler memory barrier `asm [volatile]("" ::: "memory")` (and `__asm`/`__asm__`/`__volatile`/`__volatile__` spellings) suppressing `c2blood`'s own hoisting and common-subexpression elimination across the barrier. | Does not claim hardware ordering or downstream Blood/LLVM optimizer fences. Any operand, clobber other than `"memory"`, `R2`–`R15` inline assembly, `asm goto`, `MSAsmStmt`, or file-scope assembly fails closed (`E_UNSUPPORTED`). |
| Single-threaded atomics | Opt-in `"single_threaded_atomics": true` supports 1/2/4/8-byte scalar `_Atomic` types (including `_Atomic(long double)`), `<stdatomic.h>`, `__atomic_*`, and `__sync_*` read-modify-write and compare-and-swap operations in a single-threaded guest. | Disabled by default. Multi-threaded sharing is unsupported; non-scalar `_Atomic` structs and 16-byte atomics fail closed at compile time. |

---

## 3. Runtime Modules and Blood `0.0.28` Capability Matrix

Every recipe declares its runtime closure in `recipe.json` (`"runtime": [...]`), validated against one authoritative registry in `compiler/src/recipe.blood` (mirrored in `tools/inputs.py`). Blood `0.0.28` defines exactly 10 package capability tokens: `.Fs`, `.Net`, `.Process`, `.Env`, `.Stdio`, `.Tty`, `.Clock`, `.Random`, `.Db`, and `.Scheduler`.

Generated packages define a callback dispatch service `Calls`. Blood `0.0.28` distinguishes shareable standard services (`Clock`, `Process`, `Dns`, `Fs`, `Stdio`, `Net`, `Poll`, `Random`, `Threads`, `TlsRoots`) from non-shareable services (`Env`, `Unix`, `Signals`, `Tty`, `Caps`, `VolumeSwap`, `HostTelemetry`, `Tasks`). Whenever a package's runtime closure includes a non-shareable service (`std.sys.Env` via `os_env`, or `std.sys.Unix` via `os_net`), `c2blood` automatically downgrades `pub shareable service Calls` to `pub service Calls` in staged `calls.blood`.

| Module | Mode | Requires | Conflicts | Blood `0.0.28` Services | Package `caps` | Downgrades `Calls`? | Notices / Notes |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `core` | Pure | — | — | *(none)* | `[]` | No | Mandatory base: `alloc`, `bytes`, `calls`, `cx`, `errno`, `host`, `host_res`, `marshal`, `memmap`, `ops`, `world`. |
| `text` | Pure | `core` | — | *(none)* | `[]` | No | `strings`, `ctype`, `format` (`printf` family), `number` (`strtod`/`strtold`/`strtol`), `real_text`. |
| `scan` | Pure | `core`, `text` | — | *(none)* | `[]` | No | `sscanf` family (narrow and wide); ships `BSD-3-Clause-UCB.txt`. |
| `math` | Pure | `core` | — | *(none)* | `[]` | No | `f32`/`f64`/`long double` (`*l`) math backed by `std.f32`/`std.f64`, plus minimal `fenv.h`. |
| `sort` | Pure | `core` | — | *(none)* | `[]` | No | OOM-safe `qsort` and `bsearch`; ships `BSD-3-Clause-UCB.txt`. |
| `control` | Pure | `core` | — | *(none)* | `[]` | No | Structured `longjmp`, `atexit`, `exit`/`_Exit`, assertions. |
| `capture` | Pure | `core`, `text` | `stdio`, `os_stdio` | *(none)* | `[]` | No | In-memory stdout/stderr capture for tests and pure diagnostic inspection. |
| `stdio` | Pure | `core`, `text` | `capture`, `os_stdio` | *(none)* | `[]` | No | Pure in-memory `FILE*`, `fmemopen`, `open_memstream`, buffered streams. |
| `time` | Pure | `core` | `os_clock` | *(none)* | `[]` | No | Deterministic UTC calendar conversions (`gmtime`, `mktime`, `strftime`). |
| `wchar` | Pure | `core` | — | *(none)* | `[]` | No | UTF-8 multibyte and wide-character conversions (`mbstate_t`). |
| `st_pthread` | Pure | `core` | — | *(none)* | `[]` | No | Single-threaded mutex, rwlock, `pthread_once`, and key slots (`pthread_create` returns `ENOSYS`). |
| `dl` | Pure | `core` | — | *(none)* | `[]` | No | Compile-time static `dlopen`/`dlsym`/`dlclose`/`dlerror` over `dl_symbols` and `dl_plugins`; never loads host libraries. |
| `fnmatch` | Pure | `core`, `text`, `wchar` | — | *(none)* | `[]` | No | Qualified `musl 1.2.6` `fnmatch.c` with private virtual file system (VFS) shim isolation (`__c2private__/<unit>/`); ships `musl.txt`. |
| `getopt` | Pure | `core`, `text`, `wchar`, plus one of `stdio \| os_stdio \| capture` | — | *(inherited from sink)* | *(inherited)* | *(inherited)* | Qualified `musl 1.2.6` `getopt.c` and `getopt_long.c` using `link-v2` weak aliases and a real diagnostic sink; ships `musl.txt`. |
| `os_clock` | OS | `core` | `time` | `std.sys.Clock` | `[.Clock]` | No | Real host monotonic and wall clocks, `localtime`, `gettimeofday`. |
| `os_random` | OS | `core` | — | `std.sys.Random` | `[.Random]` | No | Host cryptographic randomness (`getentropy` / `getrandom`). |
| `os_env` | OS | `core` | — | `std.sys.Env` | `[.Env]` | **Yes** (`Env`) | Host environment lookup (`getenv` ring buffer in `RT_OS_ENV`). |
| `os_fs` | OS | `core` | — | `std.sys.Fs` | `[.Fs]` | No | Files, directories, metadata, `flock(2)`, and POSIX.1-2024 `F_OFD_SETLK` byte-range locks. |
| `os_net` | OS | `core` | — | `std.sys.Dns`, `std.sys.Net`, `std.sys.Poll`, `std.sys.Unix` | `[.Net]` | **Yes** (`Unix`) | TCP/UDP IPv4/IPv6 sockets, Unix domain sockets/`socketpair`, `poll`/`select`, DNS (`getaddrinfo`). |
| `os_stdio` | OS | `core`, `text` | `capture`, `stdio` | `std.sys.Fs`, `std.sys.Stdio` | `[.Fs, .Stdio]` | No | Host-backed `FILE*` streams and standard console I/O. |
| `os_process` | OS | `core` | — | `std.sys.Process` | `[.Process]` | No | `.Process`-only `getpid()` and `system()`; `fork`/`vfork`/`exec*`/`posix_spawn`/`popen` fail closed with `ENOSYS`. |

Required support stubs (`os_net_stub`, `os_fs_stub`, `popen_stub`, `host_close_stub`, `control_fini_stub`) are staged automatically from the resolved module closure. `popen_stub` is staged only when `stdio`, `os_stdio`, or `os_process` is selected so bare `["core"]` packages never collide with user C functions named `popen`.

---

## 4. Safety, Faults, and Host Isolation Model

### Structured Fault Registry (`FAULT_*` `0..12`)

Every runtime and generated fault path records `(code, addr)` through `Cx.trip(code, addr)`, preserving the first fault recorded on a context even if a later fatal unwinding fault occurs. **Exactly five fault codes (`2`, `3`, `7`, `11`, and `12`) unwind via Blood `Thrown`** with `exc_group = FAULT_GROUP` (`0x6661756c`). All other fault codes—explicitly including **`FAULT_OOB` (`1`)**—are non-unwinding sentinels that record the fault and leave destination memory untouched.

| Code | Name | Trigger | Unwinds (`Thrown`)? | Recorded `addr` and Observable Behavior |
| ---: | --- | --- | --- | --- |
| `0` | `FAULT_NONE` | No fault recorded. | No | `0`. |
| `1` | `FAULT_OOB` | Out-of-bounds memory read/write or direct VLA bounds-checked index failure. | No (Sentinel) | Effective address `p` (VLA base for index OOB). Reads return `0`; writes and bulk transfers modify zero bytes. |
| `2` | `FAULT_STACK` | Shadow stack overflow, Tier-3 frame overflow, VLA bound `<= 0` or byte-size overflow, `alloca` overflow, or `> 256` active `setjmp` marks. | **Yes (`FAULT_GROUP`)** | Current `c.sp`; `c.sp` and `c.dyn` remain unchanged before unwind. |
| `3` | `FAULT_CALL` | Null function pointer (`0`), invalid indirect dispatch ID, or calling-shape mismatch. | **Yes (`FAULT_GROUP`)** | Invalid callee ID `f` (`0` for null) passed to `Cx.bad_call(f)`. |
| `4` | `FAULT_BAD_FREE` | Unknown or unowned pointer passed to `free`, `realloc`, or `malloc_usable_size`. | No (Sentinel) | Pointer `p`. No-op; `realloc` returns `0` leaving state intact. |
| `5` | `FAULT_DOUBLE_FREE` | Duplicate free or realloc on an already freed or quarantined pointer. | No (Sentinel) | Pointer `p`. No-op; `realloc` returns `0`. |
| `6` | `FAULT_HEAP` | Allocator metadata corruption or enforced internal heap fault. | No (Sentinel) | Corrupt block address or `0`. Ordinary C out-of-memory returns `NULL` with `errno = ENOMEM` without tripping `FAULT_HEAP`. |
| `7` | `FAULT_STEP_LIMIT` | Cooperative step budget (`c.fuel`) exhausted when `step_budget: true`. | **Yes (`FAULT_GROUP`)** | `0`. |
| `8` | `FAULT_NULL_DEREF` | Write targeting null guard page `[0, RT_LO)` when `debug_safety: true`. | No (Sentinel) | Write address `p`. Zero bytes modified. |
| `9` | `FAULT_RO_WRITE` | Write overlapping semantic read-only static data `[ro_lo, ro_hi)` when `debug_safety: true`. | No (Sentinel) | Write start address `p`. Zero bytes modified. |
| `10` | `FAULT_CANARY` | Corrupted 24-byte canary redzone, guard word, length, or magic word on `free`/`realloc`/eviction when `alloc_canary: true`. | No (Sentinel) | Exact guest address of the first corrupted byte. Block remains intact and unreleased. |
| `11` | `FAULT_BAD_JMP` | Invalid, stale, forged, out-of-bounds, or teardown-escaping `jmp_buf`. | **Yes (`FAULT_GROUP`)** | `jmp_buf` address `env`. |
| `12` | `FAULT_UNREACHABLE` | `Cx.unreachable()`, `__builtin_unreachable()`, `abort()`, or `__assert_rtn()`. | **Yes (`FAULT_GROUP`)** | `0`. |

Generated Blood wrappers expose `Context.fault() -> Option<FaultInfo>`, where `FaultInfo` is a `Copy` struct `{ code: u8, addr: u32 }` with `FaultInfo.name()` and `FaultInfo.display()` formatting helpers (such as `"FAULT_RO_WRITE@0x00810004"`). When a static constructor faults or calls `exit(status)`, `Context.new()` closes host resources idempotently and returns a structured initialization error containing the fault or exit snapshot rather than dropping the diagnostic.

### Semantic Read-Only Protection, Canaries, and Quarantine

`c2blood` classifies read-only static objects using semantic C type qualifiers (`Q_CONST` without `Q_VOLATILE` on the top-level object or array element type), never string heuristics. Under `debug_safety: true`, every scalar, bulk, formatting, scanning, and OS buffer write preflights the full destination span through `Cx.write_ok(mut c, p, width)` before writing any byte, and unsafe hoisted raw-memory fast paths are disabled. When `debug_safety: false`, these checks constant-fold away.

When `alloc_canary: true` or `alloc_quarantine > 0` (up to `4096`), `Cx` maintains an authoritative host-side map `alloc_meta: Map<u32, AllocMeta>` keyed by base pointer `p` storing exact requested length, allocated extent, and live/quarantined state. Canaries bypass slabs and append a 24-byte deterministic trailer (8-byte SplitMix64 redzone, 8-byte guard word, 4-byte requested length, and 4-byte magic) validated in ascending byte order before any release or eviction; failed `realloc` preserves the original allocation intact. Quarantine delays backing reuse in a host-owned first-in, first-out (FIFO) queue (valid with or without canaries), poisoning freed user bytes with `0xDD` when `debug_safety: true` and re-validating canary trailers on eviction.

### Host-Controlled Terminal State and `HostResources` Isolation

Lifecycle and terminal state (`finalized`, `finalizing`, `exited`, `exit_status`, `ctor_state`) live directly on host fields of `Cx`, never inside custom recipe `Host` structs and never read back from guest memory. `Cx.is_terminal()` and idempotent `Cx.finalize()` live in `core`. Teardown runs `atexit` handlers in LIFO order (capped at 64 total invocations per teardown; calling `atexit` once destructors or terminal state begins returns `-1` with `errno = EPERM`), then runs static destructors in reverse priority order, and unconditionally runs `host_close_all(mut c)` via `defer` even if guest teardown throws or a fatal fault occurred.

In `v1.0`, `runtime/host_res.blood` stores all authoritative OS descriptor state directly on `Cx.res: HostResources`:

- **Per-FD table (`fds`, 64 slots):** Guest descriptor numbers `0..63` are opaque indices into `HostFdSlot { live, cloexec, ofde_idx, gen }`. `F_SETFD` modifies only the per-descriptor `cloexec` flag.
- **Shared Open File Description table (`ofds`, 64 slots):** `HostOfd { live, kind, raw_fd, offset, status_flags, refcount, borrowed, provider }` holds the authoritative host descriptor, shared file offset, and shared status flags across `dup`/`dup2`. Host descriptors are never read from guest memory, `borrowed` host standard streams are never closed by the guest, and unborrowed descriptors close exactly once through their pinned `HandleProvider` (`Fs` or `Net`) when `refcount` reaches `0` or during `host_close_all()`.
- **Socket table (`socks`, 64 slots):** Authoritative socket slot state (`HostSockSlot`) pairs with `fds`/`ofds`, retiring the legacy `RT_OS_FD` and `RT_NET` descriptor tables in guest memory to non-authoritative reservations. Guest memory corruption cannot forge foreign OS descriptors or bypass handle cleanup, and guest memory snapshots never serialize or restore live host handles.

---

## 5. Honest OS Semantics

Where Blood `0.0.28` cannot support a POSIX operation honestly, `c2blood` fails closed with an explicit error code instead of returning synthetic success values.

- **`os_process` (`caps: [.Process]` only):** Standalone `["core", "os_process"]` requires only `.Process` with zero filesystem, socket, or environment dependencies. `getpid()` calls Blood `0.0.28`'s `std.sys.Process.pid()` directly (returning the real host PID live and deterministic `1` under Blood's `std.sys.Process.Test`). `system(NULL)` actively probes shell availability (`/bin/sh -c true` on POSIX) and returns `1` only if a shell executes successfully, else `0`. `system(cmd)` validates a NUL-terminated guest string up to 4,096 bytes and runs `/bin/sh -c <cmd>` through `std.sys.Process.run_status` with inherited stdio, encoding exit codes and `Exit.Signal { number }` in wait-status format. `popen` and `pclose` are deferred outside `v1.0` and fail closed with `errno = ENOSYS`. `fork`, `vfork`, `execve`, `execv`, and `execvp` return `-1` with `errno = ENOSYS`; `posix_spawn` and `posix_spawnp` return `ENOSYS` directly without setting `errno` per POSIX.
- **Byte-range locking (`fcntl`) and whole-file `flock(2)`:** Whole-file `flock(2)` maps directly to Blood `std.sys.Fs.lock` (`Shared`, `SharedNonBlocking`, `Exclusive`, `ExclusiveNonBlocking`, `Unlock`). For byte-range locks, `include/fcntl.h` defines POSIX.1-2024 Open File Description (OFD) commands `F_OFD_SETLK` (`90`), `F_OFD_SETLKW` (`91`), and `F_OFD_GETLK` (`92`) alongside classic POSIX `F_GETLK` (`7`), `F_SETLK` (`8`), and `F_SETLKW` (`9`). Every command validates descriptor liveness, variadic `struct flock` bounds, `l_type`, and `l_whence` first. `F_OFD_SETLK` requires a regular file descriptor, `l_pid == 0`, and non-zero length (`l_len != 0`, normalizing negative `l_len` with checked 64-bit arithmetic), then dispatches 1:1 onto Blood `0.0.28` `FlockMode.RangeShared`, `RangeExclusive`, and `RangeUnlock` (mapping `WouldBlock` to `EAGAIN`; `l_len == 0` to-EOF returns `-1` with `errno = ENOSYS`). Classic POSIX `F_GETLK`, `F_SETLK`, `F_SETLKW` and OFD `F_OFD_SETLKW`, `F_OFD_GETLK` fail closed returning `-1` with `errno = ENOSYS` because non-blocking OFD locks do not emulate process-scoped POSIX lock semantics.
- **Static zero-cap `dl` (`caps: []`):** `dlopen(NULL, flags)` opens the compile-time `dl_symbols` table; `dlopen(name, flags)` opens a named table declared in `dl_plugins` (`recipe.json` `schema: 2`, rooted in `link-v2`). Unregistered names fail cleanly and report a diagnostic via `dlerror()`; `RTLD_NEXT` fails via `dlerror()`; host `.so`/`.dylib`/`.dll` files are never loaded.

---

## 6. Published Exclusion Ledger

The table below freezes every major C language, runtime, OS, and platform capability outside `v1.0`, its classification, and its exact fail-closed behavior.

| Feature or Surface | Classification | Exact `v1.0` Fail-Closed Behavior |
| --- | --- | --- |
| Multi-threaded OS `pthreads`, `_Thread_local`, shared concurrent memory | Deferred post-v1.0 (see [upstream-blood-watch.md](upstream-blood-watch.md) RFC #1) | `-pthread` rejected with `E_UNSUPPORTED_FLAG`; `_Thread_local` rejected at compile time (`E_UNSUPPORTED`); `pthread_create` in `st_pthread` returns `ENOSYS`. |
| Writable shared host `mmap`, `mremap`, `shm_*` | Permanent non-goal | `HAVE_MMAP` / `HAVE_MREMAP` / `HAVE_SYS_MMAN_H` expected `0` in ABI probes (`E_ABI_MISMATCH`); calls remain unresolved at link time (`E_LINK_UNRESOLVED`). |
| Process cloning (`fork`, `vfork`, `exec*`, `posix_spawn`) | Permanent non-goal | `fork`/`vfork`/`exec*` return `-1` with `errno = ENOSYS`; `posix_spawn`/`posix_spawnp` return `ENOSYS` directly. |
| Streaming `popen` / `pclose` | Deferred post-v1.0 | Returns `NULL` / `-1` with `errno = ENOSYS` when `stdio`, `os_stdio`, or `os_process` is staged. |
| Live host OS signal delivery (`os_signal`, `sigsetjmp`/`siglongjmp`) | Permanent non-goal | `include/signal.h` provides ISO C11 `sig_atomic_t`, standard `SIG*` constants, and `signal`/`raise` prototypes, while live signal-delivery runtime remains absent (`E_LINK_UNRESOLVED` if `signal`/`raise` are referenced); `sigsetjmp`/`siglongjmp` rejected at lowering (`E_UNSUPPORTED`). |
| Native `.so`/`.dylib`/`.dll` dynamic loading and host FFI | Permanent non-goal | `dlopen` on any path outside `dl_plugins` returns `NULL` with `dlerror()`; generated packages forbid `allow_ffi` and `extern service`. |
| Inline assembly `R2`–`R15` (value barriers, CPU instructions, `asm goto`, file-scope asm) | Permanent non-goal (`R3`–`R15`); Deferred (`R2`) | Compile-time error (`E_UNSUPPORTED`); only statement-level `asm [volatile]("" ::: "memory")` (`R1`) is accepted. |
| `_Complex`, `__int128` / `unsigned __int128`, SIMD vectors (`vector_size`, `ext_vector_type`), computed `goto` (`&&label`) | Deferred post-v1.0 (ISA intrinsics `emmintrin.h`/`arm_neon.h` are permanent non-goals) | Frontend passes `-U__SIZEOF_INT128__`; any reachable use fails closed at compile time (`E_UNSUPPORTED`). |
| `__attribute__((weakref))` | Deferred post-v1.0 | Compile-time error (`E_UNSUPPORTED`). |
| Classic POSIX `F_GETLK`/`F_SETLK`/`F_SETLKW`, OFD `F_OFD_GETLK`/`F_OFD_SETLKW`, and `l_len == 0` to-EOF locks | Classic POSIX: permanent non-goal; blocking/query/to-EOF OFD: deferred post-v1.0 (RFC #2) | Validates arguments then returns `-1` with `errno = ENOSYS`. |
| Source-level C++ translation | Permanent non-goal | Non-C translation inputs fail closed (`E_UNSUPPORTED_LANGUAGE`). |
| Windows CLI/tooling preview and PE32+ import inspection | Deferred post-v1.0 | POSIX `v1.0` freezes macOS arm64 and Linux x86_64/arm64 first; Windows preview activates only after Section 8 gates in [production-spec.md](production-spec.md) pass on Windows CI. |
| Unsound ABI flags, post-include `#undef` config overrides, and silent flag drops | Permanent non-goal | `-funsigned-char`, `-fshort-enums`, `-fpack-struct*`, `-fshort-wchar`, `-fms-extensions` fail closed (`E_UNSUPPORTED_FLAG`); config mismatches fail with `E_ABI_MISMATCH`. |

---

## 7. Included Catalog Package Interfaces

All checked-in packages under [catalog/packages](../catalog/packages) expose owned Blood values and typed errors. Generated methods and raw guest addresses are internal implementation details; discard an instance after an unexpected guest `Runtime` fault (`ctx.fault()`).

| Package | Public Contract | Documented Boundaries |
| --- | --- | --- |
| [lz4 blocks](../catalog/packages/lz4/blocks.blood) | `Codec.new()`, `compress`, `decompress`, `decompress_bounded`, plus one-shot functions. | 16 MiB raw maximum; empty input is valid; empty encoded block is invalid; shorter decode in exact mode returns `WrongSize`. |
| [lz4 frames](../catalog/packages/lz4/frames.blood) | `frame`, `unframe`, `FrameEncoder`, `FrameDecoder`. Enables block and content checksums on encode and honors incoming flags on decode. | One frame per stream; up to 16 MiB plain data and 17 MiB encoded frame bytes; rejects truncation, trailing input, bad checksums, and closed-stream reuse. |
| [qoi](../catalog/packages/qoi) | `Codec`, `encode`, `decode`, `Info`, `Image`. | Non-zero dimensions, RGB or RGBA, colorspace 0 or 1; up to 4,194,304 pixels and 20,971,542 encoded bytes; preserves upstream permissive end-marker behavior. |
| [cjson](../catalog/packages/cjson/api.blood) | `Parser`, `parse`, `stringify`, ordered `Value` trees with duplicate-key preservation. | UTF-8 single document; rejects embedded NUL, `U+0000` escapes, and malformed hex escapes; up to 1 MiB input/output, 65,536 nodes, 64 nesting levels. |
| [lua](../catalog/packages/lua/api.blood) | `State.new`, `with_callback`, `eval`, coroutine `start`/`resume`/`cancel`, `collect`, `close`. | Trusted bounded scripts (256 KiB source, 1 MiB returned string); one active coroutine; pure local callback only with no OS/file/debug libraries opened. |
| [atlas](../catalog/packages/atlas/api.blood) | `Packer.pack`, `atlas.pack` (`BottomLeft`, `BestFit`). | Non-empty target, side limit 32,767, at most 4,096 rectangles; no rotation or file I/O. |
| [sqlite](../catalog/packages/sqlite/api.blood) | `Database.open`, `open_with_memory_limit`, `exec`, `query`, `query_params`, streaming `Stmt`, `serialize`/`from_bytes`, `close`. | Zero-cap (`caps: []`) in-memory VFS (`SQLITE_OS_OTHER=1`, `SQLITE_THREADSAFE=0`, `SQLITE_OMIT_WAL=1`, `SQLITE_OMIT_LOAD_EXTENSION=1`), FTS5, R-Tree, math, JSON/JSONB; 4 MiB SQL and 16 MiB cell caps. |
| [sqlite_fs](../catalog/packages/sqlite_fs/api.blood) | Disk-backed SQLite 3.55.0 with real `.db` files and rollback-journal crash recovery. | Requests `caps: [.Clock, .Fs, .Random]`; single-threaded (`SQLITE_THREADSAFE=0`, `SQLITE_OMIT_WAL=1`, `SQLITE_OMIT_LOAD_EXTENSION=1`). |

See [REPORT.md](../REPORT.md) for verification counts and measurements, [docs/porting.md](porting.md) for the porting workflow and `recipe.json` reference, and [docs/upstream-blood-watch.md](upstream-blood-watch.md) for tracked upstream Blood primitives.

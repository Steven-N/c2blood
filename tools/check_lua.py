"""Trusted, bounded Lua programs via isolated C2R2 probes. No I/O or external scripts."""
import random
import tarfile
from common import ROOT, Problem
from harness import (
    Driver,
    NativeC2R2Driver,
    compare,
    compare_c2r2_batches,
    ubsan_enabled,
)
from inputs import Recipe, Source

SEED = 0x51A55
TEST_PIN = "lua-5.5.1-tests"
# Closed, independently runnable sections of the published tests (inclusive lines).
# Run each verbatim in its own fresh state. The remaining tests need the full
# distribution, OS or debug services, shared preamble or intentional stress.
UPSTREAM = {
    "calls": [(10, 18), (26, 38), (40, 57), (245, 277)],
    "closure": [(8, 13), (16, 35), (55, 67), (70, 112), (150, 160),
                (184, 192), (195, 223), (228, 235)],
    "constructs": [(13, 59), (100, 106)],
    "goto": [(52, 60), (124, 154)],
    "vararg": [(80, 101), (178, 197)],
    "literals": [(17, 20), (24, 34), (61, 78)],
    "bitwise": [(14, 24), (29, 39)],
    "locals": [(13, 19), (24, 35)]
}

_LUA_NATIVE_C = r'''#include "c2r2_native.h"
#include "lua.h"

extern lua_State *embed_open(void);
extern int embed_eval(lua_State *L, const char *s, size_t n);
extern int embed_start(lua_State *L, const char *s, size_t n);
extern int embed_resume(lua_State *L, lua_Integer input);
extern int embed_tag(lua_State *L);
extern lua_Integer embed_integer(lua_State *L);
extern lua_Number embed_number(lua_State *L);
extern const char *embed_string(lua_State *L, unsigned *len);

typedef struct { lua_State *L; } LuaCtx;

static void handle(C2R2Out *out, uint32_t idx, uint32_t op, uint32_t arg,
                   const uint8_t *data, uint32_t dlen, void *ud) {
    LuaCtx *ctx = (LuaCtx *)ud;
    if (op == 3 || op == 4) {
        if (ctx->L) { lua_close(ctx->L); ctx->L = NULL; }
        if (op == 3) {
            ctx->L = embed_open();
            if (!ctx->L) { c2r2_reply_host_error(out, idx, "native Lua setup failed"); return; }
        }
        c2r2_reply_ok(out, idx, NULL, 0);
        return;
    }
    if (!ctx->L) { c2r2_reply_host_error(out, idx, "native Lua state closed"); return; }
    int status = 0;
    if (op == 2) status = embed_resume(ctx->L, (lua_Integer)(uint64_t)arg);
    else if (op == 1) status = embed_start(ctx->L, (const char *)data, (size_t)dlen);
    else status = embed_eval(ctx->L, (const char *)data, (size_t)dlen);
    int tag = embed_tag(ctx->L);
    if (status != 0 && status != 1 && tag != 4) {
        const char *msg = "non-string Lua error";
        uint8_t buf[2 + 32];
        buf[0] = (uint8_t)status; buf[1] = 4;
        size_t mlen = strlen(msg);
        memcpy(buf + 2, msg, mlen);
        c2r2_reply_ok(out, idx, buf, 2 + mlen);
        return;
    }
    if (tag == 0) {
        uint8_t buf[2] = {(uint8_t)status, 0};
        c2r2_reply_ok(out, idx, buf, 2);
    } else if (tag == 1) {
        uint8_t buf[3] = {(uint8_t)status, 1, (uint8_t)embed_integer(ctx->L)};
        c2r2_reply_ok(out, idx, buf, 3);
    } else if (tag == 9) {
        uint8_t buf[10]; buf[0] = (uint8_t)status; buf[1] = 9;
        c2r2_put_u64_le(buf + 2, (uint64_t)embed_integer(ctx->L));
        c2r2_reply_ok(out, idx, buf, 10);
    } else if (tag == 3) {
        uint8_t buf[10]; buf[0] = (uint8_t)status; buf[1] = 3;
        double d = (double)embed_number(ctx->L);
        uint64_t bits = 0; memcpy(&bits, &d, 8);
        c2r2_put_u64_le(buf + 2, bits);
        c2r2_reply_ok(out, idx, buf, 10);
    } else if (tag == 4) {
        unsigned slen = 0;
        const char *sp = embed_string(ctx->L, &slen);
        uint8_t *buf = (uint8_t *)malloc(2 + (size_t)slen);
        if (!buf) { c2r2_reply_host_error(out, idx, "oom"); return; }
        buf[0] = (uint8_t)status; buf[1] = 4;
        if (slen > 0 && sp) memcpy(buf + 2, sp, slen);
        c2r2_reply_ok(out, idx, buf, 2 + (size_t)slen);
        free(buf);
    } else {
        c2r2_reply_host_error(out, idx, "unexpected reference type");
    }
}

int main(void) {
    LuaCtx ctx = {embed_open()};
    int rc = c2r2_run(handle, &ctx, ctx.L != NULL, "native Lua setup failed");
    if (ctx.L) lua_close(ctx.L);
    return rc;
}
'''


def upstream():
    tests = Source(TEST_PIN)
    tests.verify()
    with tarfile.open(tests.archive, "r:gz") as archive:
        for name, sections in UPSTREAM.items():
            info = archive.getmember(f"{tests.lock['root']}/{name}.lua")
            if not info.isfile() or info.size > 500000:
                raise Problem(f"invalid Lua test {name}")
            lines = archive.extractfile(info).read().splitlines(keepends=True)
            for lo, hi in sections:
                # The explicit global declaration for fact also enables strict
                # globals. Keep the file's own declaration for inherited names.
                context = name == "calls" and lo == 26
                prefix = lines[3] if context else b""
                label = "4+" if context else ""
                yield f"{name}.lua:{label}{lo}-{hi}", prefix + b"".join(lines[lo - 1:hi])


def programs(n):
    rng = random.Random(SEED)
    for idx in range(n):
        x, y, k = rng.randint(-1000000, 1000000), rng.randint(1, 9999), rng.randint(3, 45)
        t = idx % 16
        code = [
            f"local x={x}; return host(x)*{y} + x//{k} - x%{k}",
            f"local n={x}; local function f(y) n=n+y; return n end; return f({y})+f({k})",
            f"local t={{}}; for i=1,{k} do t[i]=i*({x}) end; return #t+t[{k}]",
            f"local t={{}}; t.k={y}; t[1.25]={x}; return t[5/4] + t.k",
            f"local x={x}; return ((x~{y}) << {k}) | (x >> {k})",
            f"local function f(...) local a={{...}}; return #a*a[2] end; return f(1,{x},{y})",
            f"local x={x}; return x/{y} + {k}.125",
            f"local x={x}; return '🌿:' .. x .. '\\0' .. ({y} % {k})",
            f"local x={x}; return x < {y} and (x%{k} ~= 0) or false",
            f"local function fib(n,a,b) if n==0 then return a end return fib(n-1,b,a+b) end; return fib({k},{x},{y})",
            f"local a,b=pcall(function() error('inner{x}') end); return not a and b",
            f"local t={{}}; for i=1,{k} do t[i]=function() return host(i+({x})) end end; collectgarbage(); return t[{k}]()",
            f"local x={x}; return (x+{y})^2 + 0x1.8p-{k}",
            f"local x={x}; while x<{x+k} do x=x+1 end; return x",
            f"local x={x}; error('failure:'..x)",
            f"local v={x}; return v + )"
        ][t]
        yield code.encode(), 2 if t == 14 else 3 if t == 15 else 0


def check(src, count=96, package=None):
    use_san = ubsan_enabled()
    recipe = Recipe("lua")
    units = [src / name for _, name, _, _ in recipe.units if name.startswith("src/")]
    records, wants, names = [], [], []

    def add(name, request, want):
        records.append(request)
        wants.append(want)
        names.append(name)

    cases = []
    invalid = 0
    threads = count // 16
    for name, text in upstream():
        cases.append(name)
        add("reset", (3, 0, b""), 0)
        add(name, (0, 0, text), 0)
    add("reset", (3, 0, b""), 0)
    for i, (code, status) in enumerate(programs(count)):
        add(f"{SEED}-{i}", (0, 0, code), status)
        invalid += int(status != 0)
    for i in range(threads):
        code = f"local x=yield(host({i})); local y=yield(x+{i}); return x+host(y)".encode()
        add(f"start-{i}", (1, 0, code), 1)
        add(f"resume-{i}", (2, i + 1, b""), 1)
        add(f"done-{i}", (2, i + 2, b""), 0)
    add("close", (4, 0, b""), 0)

    with NativeC2R2Driver(
        "lua",
        _LUA_NATIVE_C,
        [*units, recipe.path / "src/embed.c", ROOT / "tests/native/lua_host.c"],
        ["-I" + str(src / "src"), "-Dl_signalT=int", "-DLUA_USE_JUMPTABLE=0", "-ffp-contract=off"],
        ubsan=use_san,
        link_math=True,
    ) as ref:
        driver = Driver("lua", package)
        nat_out, _ = compare_c2r2_batches(
            "lua", records,
            native_runner=ref.run_batch, blood_runner=driver.run_batch,
            package="lua", opt=driver.opt, repro_meta=driver.repro_metadata(),
        )
        for label, request, want, rec in zip(names, records, wants, nat_out.responses):
            actual = rec["payload"]
            status = actual[0] if actual else 0
            if status != want:
                compare("lua-reference", label, request[2], want, actual)
        result = dict(
            seed=SEED, generated_valid=count - invalid, errors=invalid, coroutines=threads,
            upstream=cases, records=len(records), mismatches=0,
            comparison="result tag, integer or double bits, strings and error text",
        )
        if use_san:
            result["native_sanitizer"] = ref.sanitizer_mode
        return result


def suite(src, package, full):
    return dict(scripts=check(src, 2560 if full else 96, package))

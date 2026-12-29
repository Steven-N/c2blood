"""Trusted, bounded Lua programs. No I/O libraries or externally supplied scripts."""
import ctypes as ct
import random
import struct
import tarfile
from common import ROOT, Problem
from harness import Driver, compare, native, signature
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


class Reference:
    """Original core units with the same portable configuration and embedding API."""
    def __init__(self, src):
        recipe = Recipe("lua")
        units = [src / name for _, name, _, _ in recipe.units if name.startswith("src/")]
        lib = native("lua", [*units, recipe.path / "src/embed.c", ROOT / "tests/native/lua_host.c"],
                     ["-I" + str(src / "src"), "-Dl_signalT=int", "-DLUA_USE_JUMPTABLE=0",
                      "-ffp-contract=off"])
        ptr, i, ll = ct.c_void_p, ct.c_int, ct.c_longlong
        self.open = signature(lib, 'embed_open', ptr)
        self.close = signature(lib, 'lua_close', None, ptr)
        self.eval = signature(lib, 'embed_eval', i, ptr, ct.c_char_p, ct.c_size_t)
        self.start = signature(lib, 'embed_start', i, ptr, ct.c_char_p, ct.c_size_t)
        self.resume = signature(lib, 'embed_resume', i, ptr, ll)
        self.tag = signature(lib, 'embed_tag', i, ptr)
        self.integer = signature(lib, 'embed_integer', ll, ptr)
        self.number = signature(lib, 'embed_number', ct.c_double, ptr)
        self.string = signature(lib, 'embed_string', ptr, ptr, ct.POINTER(ct.c_uint))
        self.state = self.create()

    def create(self):
        state = self.open()
        if not state:
            raise Problem("native Lua setup failed")
        return state

    def finish(self):
        if self.state:
            self.close(self.state)
            self.state = None

    def __call__(self, op, arg, data):
        if op in (3, 4):
            self.finish()
            if op == 3:
                self.state = self.create()
            return b''
        L = self.state
        if op == 2:
            status = self.resume(L, arg)
        else:
            status = (self.start if op == 1 else self.eval)(L, data, len(data))
        tag = self.tag(L)
        if status not in (0, 1) and tag != 4:
            return bytes((status, 4)) + b'non-string Lua error'
        if tag == 0:
            value = b''
        elif tag == 1:
            value = bytes((self.integer(L),))
        elif tag == 9:
            value = struct.pack("<q", self.integer(L))
        elif tag == 3:
            value = struct.pack("<d", self.number(L))
        elif tag == 4:
            n = ct.c_uint()
            p = self.string(L, ct.byref(n))
            value = ct.string_at(p, n.value)
        else:
            raise Problem(f"unexpected reference type {tag}")
        return bytes((status, tag)) + value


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
    ref = Reference(src)
    records, expected, names = [], [], []
    def add(name, request, want):
        actual = ref(*request)
        status = actual[0] if actual else 0
        if status != want:
            compare("lua-reference", name, request[2], want, actual)
        records.append(request)
        expected.append(actual)
        names.append(name)
    cases = []
    invalid = 0
    threads = count // 16
    try:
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
            add(f"resume-{i}", (2, i+1, b""), 1)
            add(f"done-{i}", (2, i+2, b""), 0)
        add("close", (4, 0, b""), 0)
    finally:
        ref.finish()
    replies = Driver("lua", package)(records)
    for label, request, want, actual in zip(names, records, expected, replies):
        compare("lua", label, request, want, actual)
    return dict(seed=SEED, generated_valid=count-invalid, errors=invalid, coroutines=threads,
                upstream=cases, records=len(records), mismatches=0,
                comparison="result tag, integer or double bits, strings and error text")


def suite(src, package, full):
    return dict(scripts=check(src, 2560 if full else 96, package))

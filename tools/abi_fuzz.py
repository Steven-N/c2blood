"""Offline differential ABI, record-layout, and `long double` fuzzer.

Validates `c2blood` against two independent oracles under canonical profile
`wasm32-ilp32-ld64-v1`:

1. Clang `-target wasm32-unknown-unknown -Xclang -mlong-double-64` ground truth for
   `sizeof`, `_Alignof`, and `offsetof` across seeded random and curated records
   (structs, unions, nested anonymous records, signed/unsigned bitfields including wide
   64-bit packed bitfields crossing byte boundaries, zero-width bitfields, packed and
   aligned attributes, aligned/array typedefs, and `long double` fields/unions).
2. Host native C reference oracle (§2.4) compiled with `-ffp-contract=off` and probed
   8-byte binary64 `long double` flags (`[]` first on macOS arm64, then
   `["-mlong-double-64"]` on Linux x86_64; if neither provides 8-byte binary64
   `long double`, `long double` differential cases report `inconclusive` rather than
   comparing against 16-byte host values). Cross-boundary communication uses strictly
   raw byte streams / `double` / `int64_t` / `uint64_t` values (never
   `ctypes.c_longdouble`). Guest `%Lf`/`%Le`/`%Lg`/`%La`, `sscanf("%Lf")`, `strtold`,
   and `*l` math are compared against native `%f`/`%e`/`%g`/`%a` on `(double)x`,
   `sscanf("%lf")`, `strtod`, and native `double` `libm` functions.

Supports build-mode matrix flags (`--opt 0`/`--opt 3`, `--opt-parity`,
`--compact-memory`, `--debug-safety`, `--alloc-canary`, `--matrix`) and an offline
`--self-test` mode that validates host `long double` probing, Clang wasm32 syntax/layout
extraction, host reference execution, and differential comparison without invoking
`./c2blood`.
"""
import argparse
import json
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from common import BUILD, ENV, ROOT, TOOLS, Problem, run

TARGET_PROFILE_ID = "wasm32-ilp32-ld64-v1"
TARGET_TRIPLE = "wasm32-unknown-unknown"
TARGET_ABI_FLAGS = ["-target", TARGET_TRIPLE, "-Xclang", "-mlong-double-64"]
TARGET_SYNTAX_BASE_FLAGS = [
    *TARGET_ABI_FLAGS,
    "-x", "c",
    "-std=gnu11",
    "-nostdinc",
    "-fno-builtin",
    "-fno-color-diagnostics",
    "-Werror=undefined-internal",
    "-Werror=unknown-attributes",
    "-Werror=unsequenced",
    "-Werror=implicit-function-declaration",
    "-Werror=incompatible-function-pointer-types",
    "-Werror=ignored-attributes",
    "-U__SIZEOF_INT128__",
]

SCALARS = [
    "int8_t", "uint8_t", "int16_t", "uint16_t",
    "int32_t", "uint32_t", "int64_t", "uint64_t",
    "float", "double", "long double", "void *", "_Bool",
]

BF_TYPES = [
    ("uint8_t", 8),
    ("int8_t", 8),
    ("uint16_t", 16),
    ("int16_t", 16),
    ("uint32_t", 32),
    ("int32_t", 32),
    ("uint64_t", 64),
    ("int64_t", 64),
]

HOST_LD64_PROBE_C = r"""
#include <float.h>
#include <stdint.h>
#include <string.h>

_Static_assert(sizeof(long double) == 8, "host long double must be 8 bytes");
_Static_assert(__LDBL_MANT_DIG__ == 53, "host long double must be IEEE 754 binary64");
_Static_assert(__LDBL_MAX_EXP__ == 1024, "host long double max_exp must be 1024");
_Static_assert(__LDBL_MIN_EXP__ == -1021, "host long double min_exp must be -1021");
_Static_assert(sizeof(double) == 8, "host double must be 8 bytes");
_Static_assert(_Generic(LDBL_MAX, long double: 1, double: 2) == 1, "LDBL_MAX must have type long double");

int main(void) {
    long double x = 1.5L;
    uint64_t bits = 0;
    if (sizeof(long double) != 8) return 1;
    memcpy(&bits, &x, 8);
    if (bits != 0x3ff8000000000000ULL) return 2;
    return 0;
}
"""


def probe_host_long_double(cc=None, candidates=None, runner=None):
    """Probe host C compiler for 8-byte binary64 `long double` per spec §2.4.

    Tries `[]` first (macOS arm64 has native binary64 `long double`), then
    `["-mlong-double-64"]` (Linux x86_64), always passing `-ffp-contract=off`.
    If neither succeeds, returns `status="inconclusive"` so callers never
    compare against 16-byte host values.
    """
    compiler = str(cc or TOOLS["clang"])
    cand_list = [[], ["-mlong-double-64"]] if candidates is None else [list(c) for c in candidates]
    attempts = []

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="c2blood-ld64-probe-") as tmp:
        t = Path(tmp)
        src = t / "ld64_probe.c"
        src.write_text(HOST_LD64_PROBE_C)
        for idx, cand in enumerate(cand_list):
            flags = [*cand, "-ffp-contract=off"]
            exe = t / f"ld64_probe_{idx}"
            cmd = [compiler, "-std=c11", "-O0", *flags, str(src), "-o", str(exe)]
            if runner is not None:
                ok, detail = runner(cmd, exe)
            else:
                comp = subprocess.run(cmd, cwd=t, env=ENV, capture_output=True, text=True, timeout=30)
                if comp.returncode != 0:
                    ok, detail = False, (comp.stderr or comp.stdout).strip()[:400]
                else:
                    ex = subprocess.run([str(exe)], cwd=t, env=ENV, capture_output=True, text=True, timeout=15)
                    ok = ex.returncode == 0
                    detail = "" if ok else f"probe binary exited {ex.returncode}: {ex.stderr.strip()[:200]}"
            attempts.append({"candidate": cand, "flags": flags, "ok": ok, "detail": detail})
            if ok:
                return {
                    "status": "supported",
                    "cc": compiler,
                    "candidate": cand,
                    "flags": flags,
                    "sizeof_long_double": 8,
                    "ldbl_mant_dig": 53,
                    "reason": "host compiler provides 8-byte IEEE 754 binary64 long double",
                    "attempts": attempts,
                }

    return {
        "status": "inconclusive",
        "cc": compiler,
        "candidate": None,
        "flags": None,
        "sizeof_long_double": None,
        "ldbl_mant_dig": None,
        "reason": (
            "host compiler does not provide 8-byte binary64 long double with [] or "
            "[-mlong-double-64]; marking long double host comparisons inconclusive"
        ),
        "attempts": attempts,
    }


def gen_cases(seed: int, count: int):
    """Generate seeded random + curated C layout records (structs, unions, bitfields, ld64)."""
    rng = random.Random(seed)
    decls = [
        "#include <stddef.h>",
        "#include <stdint.h>",
        "#include <stdbool.h>",
        "typedef int32_t aligned8_i32 __attribute__((aligned(8)));",
        "typedef uint16_t aligned4_u16 __attribute__((aligned(4)));",
        "typedef long double aligned16_ld __attribute__((aligned(16)));",
        "typedef struct { uint8_t a; uint32_t b; } Inner;",
        "typedef struct { uint16_t k; uint8_t v; } InnerArr3[3];",
        "typedef union { long double ld; uint64_t u64; uint8_t raw[8]; } InnerLdUnion;",
    ]
    records = []  # (name, kind, fields: list[(fname, is_bitfield)])

    for idx in range(count):
        kind = "union" if rng.random() < 0.2 else "struct"
        packed = rng.random() < 0.28
        aligned = rng.choice([0, 0, 0, 0, 4, 8, 16, -1])  # -1 = argumentless aligned
        attrs = []
        if packed:
            attrs.append("__attribute__((packed))")
        if aligned == -1:
            attrs.append("__attribute__((aligned))")
        elif aligned > 0:
            attrs.append(f"__attribute__((aligned({aligned})))")
        attr_str = (" " + " ".join(attrs)) if attrs else ""
        name = f"Rec{idx}"
        nfields = rng.randint(1, 7)
        lines = [f"{kind}{attr_str} {name} {{"]
        fields = []
        has_named = False
        for fi in range(nfields):
            r = rng.random()
            if r < 0.34:
                bty, maxw = rng.choice(BF_TYPES)
                if rng.random() < 0.16 and kind == "struct":
                    lines.append(f"    {bty} : 0;")
                elif rng.random() < 0.18:
                    w = rng.randint(1, min(maxw, 16))
                    lines.append(f"    {bty} : {w};")
                else:
                    # Include wide 64-bit bitfields crossing byte boundaries.
                    if maxw == 64 and rng.random() < 0.45:
                        w = rng.randint(33, 64)
                    else:
                        w = rng.randint(1, maxw)
                    fname = f"bf_{fi}"
                    fpack = " __attribute__((packed))" if (not packed and rng.random() < 0.15) else ""
                    lines.append(f"    {bty} {fname} : {w}{fpack};")
                    fields.append((fname, True))
                    has_named = True
            elif r < 0.47:
                fname = f"f_{fi}"
                arr_n = rng.randint(1, 4)
                sty = rng.choice(SCALARS)
                lines.append(f"    {sty} {fname}[{arr_n}];")
                fields.append((fname, False))
                has_named = True
            elif r < 0.60:
                fname = f"f_{fi}"
                ty = rng.choice(["aligned8_i32", "aligned4_u16", "aligned16_ld", "Inner", "InnerArr3", "InnerLdUnion"])
                lines.append(f"    {ty} {fname};")
                fields.append((fname, False))
                has_named = True
            elif r < 0.70 and kind == "struct":
                subk = rng.choice(["struct", "union"])
                a1 = f"an_{fi}_a"
                a2 = f"an_{fi}_b"
                t1, t2 = rng.choice(SCALARS), rng.choice(SCALARS)
                lines.append(f"    {subk} {{ {t1} {a1}; {t2} {a2}; }};")
                fields.append((a1, False))
                fields.append((a2, False))
                has_named = True
            else:
                fname = f"f_{fi}"
                sty = rng.choice(SCALARS)
                fattr = ""
                if rng.random() < 0.15:
                    fattr = f" __attribute__((aligned({rng.choice([2, 4, 8, 16])})))"
                lines.append(f"    {sty} {fname}{fattr};")
                fields.append((fname, False))
                has_named = True
        if not has_named:
            lines.append("    uint8_t tail;")
            fields.append(("tail", False))
        lines.append("};")
        decls.append("\n".join(lines))
        records.append((name, kind, fields))

    # Curated deterministic edge-case records covering §2.4 & §5.3 layout invariants.
    curated = [
        (
            "EdgeWidePackedU64",
            "struct",
            """struct __attribute__((packed)) EdgeWidePackedU64 {
    uint8_t a : 3;
    uint64_t b : 64;
};""",
            [("a", True), ("b", True)],
        ),
        (
            "EdgeWidePackedS60",
            "struct",
            """struct __attribute__((packed)) EdgeWidePackedS60 {
    uint8_t tag : 5;
    int64_t sval : 60;
};""",
            [("tag", True), ("sval", True)],
        ),
        (
            "EdgeZeroWidthBF",
            "struct",
            """struct EdgeZeroWidthBF {
    uint32_t a : 5;
    uint32_t : 0;
    uint32_t b : 7;
    uint16_t : 0;
    int16_t c : 5;
    uint8_t tail;
};""",
            [("a", True), ("b", True), ("c", True), ("tail", False)],
        ),
        (
            "EdgeAlignBoundary",
            "struct",
            """struct __attribute__((aligned(16))) EdgeAlignBoundary {
    uint8_t tag;
    uint16_t half;
    uint64_t wide __attribute__((aligned(8)));
    long double ld;
    uint8_t tail;
};""",
            [("tag", False), ("half", False), ("wide", False), ("ld", False), ("tail", False)],
        ),
        (
            "EdgeLdUnion",
            "union",
            """union EdgeLdUnion {
    long double ld;
    double d;
    uint64_t u64;
    uint8_t raw[8];
};""",
            [("ld", False), ("d", False), ("u64", False), ("raw", False)],
        ),
        (
            "EdgeLdEnvelope",
            "struct",
            """struct EdgeLdEnvelope {
    uint8_t start;
    union EdgeLdUnion item;
    int32_t code;
    long double extra;
    uint8_t end;
};""",
            [("start", False), ("item", False), ("code", False), ("extra", False), ("end", False)],
        ),
        (
            "EdgePackedLd",
            "struct",
            """struct __attribute__((packed)) EdgePackedLd {
    uint8_t tag;
    long double val;
    uint8_t tail;
};""",
            [("tag", False), ("val", False), ("tail", False)],
        ),
    ]
    for name, kind, body, fields in curated:
        decls.append(body)
        records.append((name, kind, fields))

    header = "\n".join(decls) + "\n"
    return header, records


def clang_wasm32_truth(header_path: Path, records):
    """Extract exact wasm32-ilp32-ld64-v1 sizeof, _Alignof, and offsetof via Clang."""
    lines = [f'#include "{header_path.name}"', "const unsigned long c_truth[] = {"]
    entries = []
    for name, kind, fields in records:
        tag = f"{kind} {name}"
        entries.append((name, "sizeof", f"sizeof({tag})"))
        entries.append((name, "alignof", f"_Alignof({tag})"))
        for fname, is_bf in fields:
            if not is_bf:
                entries.append((name, fname, f"offsetof({tag}, {fname})"))
    if not entries:
        return []
    for _, _, expr in entries:
        lines.append(f"    (unsigned long)({expr}),")
    lines.append("};")
    probe_c = header_path.parent / "truth.c"
    probe_c.write_text("\n".join(lines) + "\n")
    out = run([
        TOOLS["clang"],
        *TARGET_ABI_FLAGS,
        "-x", "c", "-std=gnu11",
        "-nostdinc", "-fno-builtin",
        "-isystem", str(ROOT / "include"),
        "-I", str(header_path.parent),
        "-emit-llvm", "-S", "-O0", "-o", "-", str(probe_c),
    ], cwd=BUILD).decode()
    m = re.search(r"@c_truth\s*=\s*[^[]*constant\s*\[\d+\s+x\s+i32\]\s*\[([^\]]+)\]", out)
    if not m:
        raise Problem(f"failed to parse wasm32 LLVM IR truth table:\n{out[:1200]}")
    vals = [int(tok.strip().split()[-1]) for tok in m.group(1).split(",") if tok.strip()]
    if len(vals) != len(entries):
        raise Problem(f"truth count mismatch: {len(vals)} vs {len(entries)}")
    return list(zip(entries, vals))


ABI_COMMON_H = r"""#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    char *dst;
    int cap;
    int len;
    int overflow;
} AbiBuf;

static void abi_buf_init(AbiBuf *b, char *dst, int cap) {
    b->dst = dst;
    b->cap = cap;
    b->len = 0;
    b->overflow = 0;
    if (cap > 0) dst[0] = '\0';
}

static void abi_buf_puts(AbiBuf *b, const char *s) {
    if (b->overflow) return;
    size_t n = strlen(s);
    if (n > (size_t)(b->cap - b->len - 1)) {
        b->overflow = 1;
        return;
    }
    memcpy(b->dst + b->len, s, n);
    b->len += (int)n;
    b->dst[b->len] = '\0';
}

static void abi_emit_exact_str(AbiBuf *b, const char *key, const char *val) {
    char line[256];
    int n = snprintf(line, sizeof(line), "exact|%s|%s\n", key, val);
    if (n < 0 || n >= (int)sizeof(line)) {
        b->overflow = 1;
        return;
    }
    abi_buf_puts(b, line);
}

static void abi_emit_exact_i64(AbiBuf *b, const char *key, int64_t val) {
    char num[64];
    snprintf(num, sizeof(num), "%lld", (long long)val);
    abi_emit_exact_str(b, key, num);
}

static void abi_emit_exact_u64(AbiBuf *b, const char *key, uint64_t val) {
    char num[64];
    snprintf(num, sizeof(num), "0x%016llx", (unsigned long long)val);
    abi_emit_exact_str(b, key, num);
}
"""


def _gen_bitfields_c(seed: int, bf_count: int = 12) -> str:
    rng = random.Random(seed ^ 0x42465F31)
    decls = [
        '#include "abi_common.h"',
        "#include <stdlib.h>",
        "",
        "struct __attribute__((packed)) BfP1 { uint64_t a : 1; };",
        "struct __attribute__((packed)) BfP1Guard { uint8_t pre[4]; struct BfP1 v; uint8_t post[8]; };",
        "struct __attribute__((packed)) BfWideU64 { uint8_t a : 3; uint64_t b : 64; };",
        "struct __attribute__((packed)) BfWideU64Guard { uint8_t pre[4]; struct BfWideU64 v; uint8_t post[4]; };",
        "struct __attribute__((packed)) BfWideS60 { uint8_t tag : 5; int64_t sval : 60; };",
        "struct __attribute__((packed)) BfWideS60Guard { uint8_t pre[4]; struct BfWideS60 v; uint8_t post[4]; };",
        "struct BfZeroWidth {",
        "    uint32_t a : 5;",
        "    uint32_t : 0;",
        "    int32_t b : 11;",
        "    uint16_t : 0;",
        "    uint16_t c : 9;",
        "    int8_t d : 4;",
        "};",
        "struct __attribute__((aligned(16))) BfAlignedMix {",
        "    uint8_t head;",
        "    struct BfWideU64 packed_inner;",
        "    int32_t s_a : 7;",
        "    uint32_t u_b : 19;",
        "    int64_t s_c : 41;",
        "    uint8_t tail;",
        "};",
        "",
        "static int check_guard(const uint8_t *g, size_t n, uint8_t expect) {",
        "    for (size_t i = 0; i < n; i++) {",
        "        if (g[i] != expect) return 0;",
        "    }",
        "    return 1;",
        "}",
        "",
    ]

    rand_checks = []
    for idx in range(bf_count):
        packed = rng.random() < 0.55
        align_attr = "" if packed else rng.choice(["", " __attribute__((aligned(8)))", " __attribute__((aligned(16)))"])
        pack_attr = " __attribute__((packed))" if packed else ""
        sname = f"RandBf{idx}"
        gname = f"RandBfGuard{idx}"
        nfields = rng.randint(3, 6)
        flines = [f"struct{pack_attr}{align_attr} {sname} {{"]
        assigns = []
        emits = []
        for fi in range(nfields):
            if not packed and fi > 0 and rng.random() < 0.18:
                ztype = rng.choice(["uint16_t", "uint32_t"])
                flines.append(f"    {ztype} : 0;")
            bty, maxw = rng.choice(BF_TYPES)
            signed = bty.startswith("int")
            if maxw == 64 and rng.random() < 0.5:
                w = rng.randint(33, 64)
            else:
                w = rng.randint(1, maxw)
            fname = f"f{fi}"
            flines.append(f"    {bty} {fname} : {w};")
            if signed:
                lo = -(1 << (w - 1))
                hi = (1 << (w - 1)) - 1
                val = rng.choice([lo, hi, -1, 0, rng.randint(lo, hi)])
                if val == -(1 << 63):
                    lit = "INT64_MIN"
                else:
                    lit = f"{val}LL"
                assigns.append(f"        s.{fname} = ({bty})({lit});")
                emits.append(f'        abi_emit_exact_i64(&buf, "rbf{idx}_{fname}", (int64_t)s.{fname});')
            else:
                hi = (1 << w) - 1
                val = rng.choice([0, 1, hi, rng.randint(0, hi)])
                lit = f"0x{val:x}ULL"
                assigns.append(f"        s.{fname} = ({bty})({lit});")
                emits.append(f'        abi_emit_exact_u64(&buf, "rbf{idx}_{fname}", (uint64_t)s.{fname});')
        flines.append("};")
        flines.append(
            f"struct __attribute__((packed)) {gname} {{ uint8_t pre[4]; struct {sname} v; uint8_t post[4]; }};"
        )
        decls.extend(flines)
        rand_checks.append(
            "    {\n"
            f"        struct {gname} *hp = (struct {gname} *)malloc(sizeof(struct {gname}));\n"
            "        if (!hp) return -10;\n"
            f"        memset(hp, 0x5A, sizeof(struct {gname}));\n"
            f"        struct {sname} s;\n"
            f"        memset(&s, 0x3C, sizeof(s));\n"
            + "\n".join(assigns) + "\n"
            "        hp->v = s;\n"
            "        s = hp->v;\n"
            f'        abi_emit_exact_i64(&buf, "rbf{idx}_gpre", check_guard(hp->pre, 4, 0x5A));\n'
            f'        abi_emit_exact_i64(&buf, "rbf{idx}_gpost", check_guard(hp->post, 4, 0x5A));\n'
            + "\n".join(emits) + "\n"
            "        free(hp);\n"
            "    }"
        )

    body = [
        "",
        "int abi_run_bitfields(char *out, int cap) {",
        "    AbiBuf buf;",
        "    abi_buf_init(&buf, out, cap);",
        "    /* 1-byte packed uint64_t:1 guard check */",
        "    {",
        "        struct BfP1Guard pg;",
        "        memset(&pg, 0xA5, sizeof(pg));",
        "        pg.v.a = 1u;",
        '        abi_emit_exact_u64(&buf, "p1_size", (uint64_t)sizeof(struct BfP1));',
        '        abi_emit_exact_u64(&buf, "p1_a", (uint64_t)pg.v.a);',
        '        abi_emit_exact_i64(&buf, "p1_pre", check_guard(pg.pre, 4, 0xA5));',
        '        abi_emit_exact_i64(&buf, "p1_post", check_guard(pg.post, 8, 0xA5));',
        "    }",
        "    /* 9-byte packed wide 64-bit unsigned bitfield crossing byte boundaries */",
        "    {",
        "        struct BfWideU64Guard *wg = (struct BfWideU64Guard *)calloc(2, sizeof(struct BfWideU64Guard));",
        "        if (!wg) return -1;",
        "        memset(wg, 0xA5, 2 * sizeof(struct BfWideU64Guard));",
        "        wg[0].v.a = 5u;",
        "        wg[0].v.b = 0xfedcba9876543211ULL;",
        "        wg[1].v.a = 7u;",
        "        wg[1].v.b = 0x8000000000000001ULL;",
        '        abi_emit_exact_u64(&buf, "wu64_size", (uint64_t)sizeof(struct BfWideU64));',
        '        abi_emit_exact_u64(&buf, "wu64_0_a", (uint64_t)wg[0].v.a);',
        '        abi_emit_exact_u64(&buf, "wu64_0_b", (uint64_t)wg[0].v.b);',
        '        abi_emit_exact_u64(&buf, "wu64_1_a", (uint64_t)wg[1].v.a);',
        '        abi_emit_exact_u64(&buf, "wu64_1_b", (uint64_t)wg[1].v.b);',
        '        abi_emit_exact_i64(&buf, "wu64_0_guards", check_guard(wg[0].pre, 4, 0xA5) & check_guard(wg[0].post, 4, 0xA5));',
        '        abi_emit_exact_i64(&buf, "wu64_1_guards", check_guard(wg[1].pre, 4, 0xA5) & check_guard(wg[1].post, 4, 0xA5));',
        "        free(wg);",
        "    }",
        "    /* 9-byte packed wide 60-bit signed bitfield crossing byte boundaries */",
        "    {",
        "        struct BfWideS60Guard sg;",
        "        memset(&sg, 0x69, sizeof(sg));",
        "        sg.v.tag = 21u;",
        "        sg.v.sval = -((1LL << 58) + 0x123456789LL + 7LL);",
        '        abi_emit_exact_u64(&buf, "ws60_size", (uint64_t)sizeof(struct BfWideS60));',
        '        abi_emit_exact_u64(&buf, "ws60_tag", (uint64_t)sg.v.tag);',
        '        abi_emit_exact_i64(&buf, "ws60_sval", (int64_t)sg.v.sval);',
        '        abi_emit_exact_i64(&buf, "ws60_guards", check_guard(sg.pre, 4, 0x69) & check_guard(sg.post, 4, 0x69));',
        "    }",
        "    /* Zero-width bitfields & alignment boundaries */",
        "    {",
        "        struct BfZeroWidth zw;",
        "        memset(&zw, 0, sizeof(zw));",
        "        zw.a = 29u;",
        "        zw.b = -1023;",
        "        zw.c = 511u;",
        "        zw.d = -8;",
        '        abi_emit_exact_u64(&buf, "zw_size", (uint64_t)sizeof(struct BfZeroWidth));',
        '        abi_emit_exact_u64(&buf, "zw_a", (uint64_t)zw.a);',
        '        abi_emit_exact_i64(&buf, "zw_b", (int64_t)zw.b);',
        '        abi_emit_exact_u64(&buf, "zw_c", (uint64_t)zw.c);',
        '        abi_emit_exact_i64(&buf, "zw_d", (int64_t)zw.d);',
        "    }",
        "    /* Aligned outer containing packed inner + signed/unsigned bitfields */",
        "    {",
        "        struct BfAlignedMix am;",
        "        memset(&am, 0, sizeof(am));",
        "        am.head = 0x77u;",
        "        am.packed_inner.a = 6u;",
        "        am.packed_inner.b = 0x0123456789abcdefULL;",
        "        am.s_a = -64;",
        "        am.u_b = 0x54321u;",
        "        am.s_c = -((1LL << 39) + 13LL);",
        "        am.tail = 0xeeu;",
        '        abi_emit_exact_u64(&buf, "am_align", (uint64_t)_Alignof(struct BfAlignedMix));',
        '        abi_emit_exact_u64(&buf, "am_head", (uint64_t)am.head);',
        '        abi_emit_exact_u64(&buf, "am_pa", (uint64_t)am.packed_inner.a);',
        '        abi_emit_exact_u64(&buf, "am_pb", (uint64_t)am.packed_inner.b);',
        '        abi_emit_exact_i64(&buf, "am_sa", (int64_t)am.s_a);',
        '        abi_emit_exact_u64(&buf, "am_ub", (uint64_t)am.u_b);',
        '        abi_emit_exact_i64(&buf, "am_sc", (int64_t)am.s_c);',
        '        abi_emit_exact_u64(&buf, "am_tail", (uint64_t)am.tail);',
        "    }",
        *rand_checks,
        "    return buf.overflow ? -99 : buf.len;",
        "}",
    ]
    return "\n".join(decls + body) + "\n"


def _gen_aggregates_c(seed: int) -> str:
    rng = random.Random(seed ^ 0x41474752)
    k1 = rng.randint(1, 200)
    k2 = rng.randint(-5000, 5000)
    k3 = rng.randint(0x100000, 0x7fffffff)
    k4 = rng.getrandbits(56)
    return f"""#include "abi_common.h"
#include <stdlib.h>

struct AggS1 {{ uint8_t a; }};
struct AggS3 {{ uint8_t a, b, c; }};
struct AggS4 {{ uint16_t a; int16_t b; }};
struct AggS8 {{ int32_t a; uint32_t b; }};
struct AggS12 {{ uint8_t tag; int32_t x; int16_t y; uint8_t z; }};
struct AggS16 {{ uint64_t lo; double hi; }};
struct AggS32 {{ uint64_t w[4]; }};
struct AggS64 {{ int32_t a[8]; double b[4]; }};
struct AggS128 {{ uint64_t lane[16]; }};
struct __attribute__((packed)) AggPacked11 {{ uint8_t tag; uint64_t big; uint16_t end; }};
struct AggBitfield {{ uint32_t a : 5; int32_t b : 11; uint64_t c : 40; }};

static uint64_t f64_bits(double d) {{
    uint64_t u = 0;
    memcpy(&u, &d, 8);
    return u;
}}

static struct AggS1 make_s1(uint8_t x) {{ struct AggS1 r = {{ (uint8_t)(x ^ 0x5au) }}; return r; }}
static struct AggS3 make_s3(uint8_t x) {{ struct AggS3 r = {{ x, (uint8_t)(x + 3u), (uint8_t)(x ^ 0x33u) }}; return r; }}
static struct AggS4 make_s4(int16_t x) {{ struct AggS4 r = {{ (uint16_t)(x + 100), (int16_t)(-x - 7) }}; return r; }}
static struct AggS8 make_s8(int32_t x, uint32_t y) {{ struct AggS8 r = {{ x * 3 - 5, y ^ 0x12345678u }}; return r; }}

static struct AggS12 cb_s12(struct AggS12 in, int32_t delta) {{
    struct AggS12 out = in;
    out.tag = (uint8_t)(in.tag + 1u);
    out.x = in.x + delta;
    out.y = (int16_t)(in.y - 3);
    out.z = (uint8_t)(in.z ^ 0x0fu);
    return out;
}}

static struct AggS16 cb_s16(struct AggS16 in, uint64_t mask) {{
    struct AggS16 out;
    out.lo = in.lo ^ mask;
    out.hi = in.hi * 2.5 - 1.25;
    return out;
}}

static struct AggS32 cb_mix_to_s32(int32_t k, struct AggS12 s12, struct AggPacked11 pk, struct AggS64 big) {{
    struct AggS32 out;
    uint64_t acc = (uint64_t)(uint32_t)k;
    for (int i = 0; i < 8; i++) acc ^= ((uint64_t)(uint32_t)big.a[i] << ((i & 3) * 8));
    out.w[0] = pk.big ^ acc;
    out.w[1] = ((uint64_t)s12.tag << 48) | ((uint64_t)(uint32_t)s12.x << 16) | (uint64_t)pk.end;
    out.w[2] = f64_bits(big.b[0]) ^ f64_bits(big.b[3]);
    out.w[3] = ((uint64_t)(uint16_t)s12.y << 32) | ((uint64_t)s12.z << 8) | (uint64_t)pk.tag;
    return out;
}}

static struct AggS64 cb_s64(struct AggS64 in, int32_t step) {{
    struct AggS64 out = in;
    for (int i = 0; i < 8; i++) out.a[i] = in.a[i] + step * (i + 1);
    for (int i = 0; i < 4; i++) out.b[i] = in.b[i] + (double)(i + 1) * 0.25;
    return out;
}}

static struct AggS128 cb_s128(struct AggS128 in, uint64_t salt) {{
    struct AggS128 out;
    for (int i = 0; i < 16; i++) {{
        out.lane[i] = in.lane[15 - i] ^ (salt + (uint64_t)i * 0x9e3779b97f4a7c15ULL);
    }}
    return out;
}}

static struct AggPacked11 cb_packed(struct AggPacked11 in) {{
    struct AggPacked11 out;
    out.tag = (uint8_t)(in.tag ^ 0xffu);
    out.big = (in.big >> 4) | (in.big << 60);
    out.end = (uint16_t)(in.end + 0x0102u);
    return out;
}}

static struct AggBitfield cb_bf(struct AggBitfield in) {{
    struct AggBitfield out;
    out.a = (uint32_t)((in.a + 3u) & 31u);
    out.b = (int32_t)(-in.b);
    out.c = (in.c ^ 0x55aa55aa55ULL) & ((1ULL << 40) - 1ULL);
    return out;
}}

int abi_run_aggregates(char *out, int cap) {{
    AbiBuf buf;
    abi_buf_init(&buf, out, cap);

    struct AggS1 s1 = make_s1((uint8_t){k1});
    struct AggS3 s3 = make_s3((uint8_t){k1});
    struct AggS4 s4 = make_s4((int16_t){k2});
    struct AggS8 s8 = make_s8((int32_t){k2}, (uint32_t){k3}u);
    abi_emit_exact_u64(&buf, "s1_a", s1.a);
    abi_emit_exact_u64(&buf, "s3_pack", ((uint64_t)s3.a << 16) | ((uint64_t)s3.b << 8) | s3.c);
    abi_emit_exact_u64(&buf, "s4_a", s4.a);
    abi_emit_exact_i64(&buf, "s4_b", s4.b);
    abi_emit_exact_i64(&buf, "s8_a", s8.a);
    abi_emit_exact_u64(&buf, "s8_b", s8.b);

    /* Indirect callbacks returning & taking small, packed, bitfield, and large structs */
    struct AggS12 (*volatile fn12)(struct AggS12, int32_t) = cb_s12;
    struct AggS16 (*volatile fn16)(struct AggS16, uint64_t) = cb_s16;
    struct AggS32 (*volatile fn32)(int32_t, struct AggS12, struct AggPacked11, struct AggS64) = cb_mix_to_s32;
    struct AggS64 (*volatile fn64)(struct AggS64, int32_t) = cb_s64;
    struct AggS128 (*volatile fn128)(struct AggS128, uint64_t) = cb_s128;
    struct AggPacked11 (*volatile fnpk)(struct AggPacked11) = cb_packed;
    struct AggBitfield (*volatile fnbf)(struct AggBitfield) = cb_bf;

    struct AggS12 in12 = {{ 0x12u, (int32_t){k2}, -321, 0x89u }};
    struct AggS12 r12 = fn12(in12, 77);
    abi_emit_exact_u64(&buf, "r12_tag", r12.tag);
    abi_emit_exact_i64(&buf, "r12_x", r12.x);
    abi_emit_exact_i64(&buf, "r12_y", r12.y);
    abi_emit_exact_u64(&buf, "r12_z", r12.z);

    struct AggS16 in16 = {{ 0x{k4:016x}ULL, 3.75 }};
    struct AggS16 r16 = fn16(in16, 0x0f0f0f0f0f0f0f0fULL);
    abi_emit_exact_u64(&buf, "r16_lo", r16.lo);
    abi_emit_exact_u64(&buf, "r16_hi", f64_bits(r16.hi));

    struct AggPacked11 inpk = {{ 0x3au, 0x{k4:016x}ULL ^ 0x1122334455667788ULL, 0xbee0u }};
    struct AggPacked11 rpk = fnpk(inpk);
    abi_emit_exact_u64(&buf, "rpk_size", (uint64_t)sizeof(struct AggPacked11));
    abi_emit_exact_u64(&buf, "rpk_tag", rpk.tag);
    abi_emit_exact_u64(&buf, "rpk_big", rpk.big);
    abi_emit_exact_u64(&buf, "rpk_end", rpk.end);

    struct AggBitfield inbf = {{ 19u, -412, 0x000000a1b2c3d4e5ULL }};
    struct AggBitfield rbf = fnbf(inbf);
    abi_emit_exact_u64(&buf, "rbf_a", rbf.a);
    abi_emit_exact_i64(&buf, "rbf_b", rbf.b);
    abi_emit_exact_u64(&buf, "rbf_c", rbf.c);

    /* Heap-allocated large aggregates (exercises alloc_canary & debug_safety too) */
    struct AggS64 *h64 = (struct AggS64 *)malloc(sizeof(struct AggS64));
    struct AggS128 *h128 = (struct AggS128 *)malloc(sizeof(struct AggS128));
    if (!h64 || !h128) {{
        free(h64);
        free(h128);
        return -2;
    }}
    for (int i = 0; i < 8; i++) h64->a[i] = (int32_t)({k2} + i * 19);
    for (int i = 0; i < 4; i++) h64->b[i] = (double)(i - 1) * 1.5 + 0.125;
    for (int i = 0; i < 16; i++) h128->lane[i] = 0x{k4:016x}ULL + (uint64_t)i * 0x100010001ULL;

    struct AggS64 r64 = fn64(*h64, 11);
    struct AggS32 r32 = fn32(99, r12, rpk, r64);
    struct AggS128 r128 = fn128(*h128, 0x13579bdf2468ace0ULL);

    /* Also exercise realloc on aggregate heap storage */
    struct AggS64 *h64_grow = (struct AggS64 *)realloc(h64, 2 * sizeof(struct AggS64));
    if (!h64_grow) {{
        free(h64);
        free(h128);
        return -3;
    }}
    h64 = h64_grow;
    h64[1] = r64;

    uint64_t h64_chk = 0;
    for (int i = 0; i < 8; i++) h64_chk = (h64_chk * 131ULL) ^ (uint64_t)(uint32_t)h64[1].a[i];
    for (int i = 0; i < 4; i++) h64_chk ^= f64_bits(h64[1].b[i]);
    abi_emit_exact_u64(&buf, "r64_chk", h64_chk);

    for (int i = 0; i < 4; i++) {{
        char key[32];
        snprintf(key, sizeof(key), "r32_w%d", i);
        abi_emit_exact_u64(&buf, key, r32.w[i]);
    }}
    uint64_t r128_chk = 0;
    for (int i = 0; i < 16; i++) {{
        r128_chk = (r128_chk * 1099511628211ULL) ^ r128.lane[i];
    }}
    abi_emit_exact_u64(&buf, "r128_chk", r128_chk);

    free(h64);
    free(h128);
    return buf.overflow ? -99 : buf.len;
}}
"""


def _gen_long_double_c(seed: int) -> str:
    rng = random.Random(seed ^ 0x4C443634)
    # Generate seeded exact dyadic floats (powers-of-2 fractions) for deterministic arithmetic & math inputs.
    def dyadic(lo_q, hi_q):
        q = rng.randint(lo_q, hi_q)
        return f"{q / 8.0:.6f}L"

    a1 = dyadic(-64, 64)
    a2 = dyadic(1, 64)
    a3 = dyadic(-32, 32)
    t_trig = f"{rng.randint(-12, 12) / 16.0:.6f}L"
    t_pos = f"{rng.randint(2, 48) / 8.0:.6f}L"
    t_unit = f"{rng.randint(-7, 7) / 16.0:.6f}L"
    t_gt1 = f"{rng.randint(10, 40) / 8.0:.6f}L"

    return f"""#include "abi_common.h"
#include <errno.h>
#include <float.h>
#include <math.h>
#include <stdarg.h>
#include <stdlib.h>

/* Compile-time _Generic selection & binary64 LDBL_* contract (§2.3 / §2.4). */
_Static_assert(sizeof(long double) == 8, "ld64 sizeof");
_Static_assert(_Alignof(long double) == 8, "ld64 alignof");
_Static_assert(_Generic(LDBL_MAX, long double: 1, double: 2, float: 3) == 1, "LDBL_MAX is long double");
_Static_assert(_Generic(LDBL_MIN, long double: 1, double: 2, float: 3) == 1, "LDBL_MIN is long double");
_Static_assert(_Generic(LDBL_EPSILON, long double: 1, double: 2, float: 3) == 1, "LDBL_EPSILON is long double");
_Static_assert(_Generic(LDBL_TRUE_MIN, long double: 1, double: 2, float: 3) == 1, "LDBL_TRUE_MIN is long double");
_Static_assert(LDBL_MANT_DIG == 53 && LDBL_DIG == 15, "ld64 mantissa/digits");
_Static_assert(LDBL_MIN_EXP == -1021 && LDBL_MAX_EXP == 1024, "ld64 binary exp");
_Static_assert(LDBL_MIN_10_EXP == -307 && LDBL_MAX_10_EXP == 308, "ld64 decimal exp");

static uint64_t ld_to_bits(long double x) {{
    uint64_t bits = 0;
    memcpy(&bits, &x, 8);
    return bits;
}}

static long double ld_from_bits(uint64_t bits) {{
    long double x = 0.0L;
    memcpy(&x, &bits, 8);
    return x;
}}

static void emit_ld(AbiBuf *b, const char *mode, const char *key, long double x) {{
    char line[256];
    int n;
    if (isnan(x)) {{
        n = snprintf(line, sizeof(line), "%s|%s|qnan\\n", mode, key);
    }} else if (isinf(x)) {{
        n = snprintf(line, sizeof(line), "%s|%s|%s\\n", mode, key, signbit(x) ? "-inf" : "+inf");
    }} else {{
        n = snprintf(line, sizeof(line), "%s|%s|0x%016llx\\n", mode, key, (unsigned long long)ld_to_bits(x));
    }}
    if (n < 0 || n >= (int)sizeof(line)) {{
        b->overflow = 1;
        return;
    }}
    abi_buf_puts(b, line);
}}

static const char *fp_class_name(long double x) {{
    switch (fpclassify(x)) {{
        case FP_NAN: return "nan";
        case FP_INFINITE: return "inf";
        case FP_ZERO: return "zero";
        case FP_SUBNORMAL: return "subnormal";
        case FP_NORMAL: return "normal";
        default: return "other";
    }}
}}

/* §2.4 rule 3: Host reference compares guest %Lf/%Le/%Lg/%La against native %f/%e/%g/%a
 * on (double)x, guest sscanf("%Lf")/strtold against native sscanf("%lf")/strtod, and
 * guest *l math against native double libm functions. */
static int ld_fmt(char *dst, size_t sz, int kind, long double x) {{
#ifdef C2BLOOD_HOST_REF
    double d = (double)x;
    switch (kind) {{
        case 0: return snprintf(dst, sz, "%.2f", d);
        case 1: return snprintf(dst, sz, "%.4f", d);
        case 2: return snprintf(dst, sz, "%.3e", d);
        case 3: return snprintf(dst, sz, "%g", d);
        case 4: return snprintf(dst, sz, "%.1a", d);
        case 5: return snprintf(dst, sz, "%.2a", d);
        case 6: return snprintf(dst, sz, "%.2F", d);
        case 7: return snprintf(dst, sz, "%.2E", d);
        case 8: return snprintf(dst, sz, "%G", d);
        case 9: return snprintf(dst, sz, "%.1A", d);
        default: return -1;
    }}
#else
    switch (kind) {{
        case 0: return snprintf(dst, sz, "%.2Lf", x);
        case 1: return snprintf(dst, sz, "%.4Lf", x);
        case 2: return snprintf(dst, sz, "%.3Le", x);
        case 3: return snprintf(dst, sz, "%Lg", x);
        case 4: return snprintf(dst, sz, "%.1La", x);
        case 5: return snprintf(dst, sz, "%.2La", x);
        case 6: return snprintf(dst, sz, "%.2LF", x);
        case 7: return snprintf(dst, sz, "%.2LE", x);
        case 8: return snprintf(dst, sz, "%LG", x);
        case 9: return snprintf(dst, sz, "%.1LA", x);
        default: return -1;
    }}
#endif
}}

static int ld_scan4(const char *src, long double *a, long double *b, long double *c, long double *d) {{
#ifdef C2BLOOD_HOST_REF
    double da = 0.0, db = 0.0, dc = 0.0, dd = 0.0;
    int r = sscanf(src, "%lf %le %lg %la", &da, &db, &dc, &dd);
    if (r >= 1) *a = (long double)da;
    if (r >= 2) *b = (long double)db;
    if (r >= 3) *c = (long double)dc;
    if (r >= 4) *d = (long double)dd;
    return r;
#else
    return sscanf(src, "%Lf %Le %Lg %La", a, b, c, d);
#endif
}}

static long double ld_strtold(const char *s, char **endptr) {{
#ifdef C2BLOOD_HOST_REF
    return (long double)strtod(s, endptr);
#else
    return strtold(s, endptr);
#endif
}}

static long double ld_modf(long double x, long double *iptr) {{
#ifdef C2BLOOD_HOST_REF
    double ip = 0.0;
    double fr = modf((double)x, &ip);
    *iptr = (long double)ip;
    return (long double)fr;
#else
    return modfl(x, iptr);
#endif
}}

#ifdef C2BLOOD_HOST_REF
#define LD_M1(fn, x) ((long double)fn((double)(x)))
#define LD_M2(fn, x, y) ((long double)fn((double)(x), (double)(y)))
#define LD_M3(fn, x, y, z) ((long double)fn((double)(x), (double)(y), (double)(z)))
#define LD_LDEXP(x, e) ((long double)ldexp((double)(x), (e)))
#define LD_SCALBN(x, e) ((long double)scalbn((double)(x), (e)))
#define LD_FREXP(x, ep) ((long double)frexp((double)(x), (ep)))
#define LD_ILOGB(x) ilogb((double)(x))
#define LD_LLRINT(x) llrint((double)(x))
#define LD_LLROUND(x) llround((double)(x))
#else
#define LD_M1(fn, x) fn##l(x)
#define LD_M2(fn, x, y) fn##l((x), (y))
#define LD_M3(fn, x, y, z) fn##l((x), (y), (z))
#define LD_LDEXP(x, e) ldexpl((x), (e))
#define LD_SCALBN(x, e) scalbnl((x), (e))
#define LD_FREXP(x, ep) frexpl((x), (ep))
#define LD_ILOGB(x) ilogbl(x)
#define LD_LLRINT(x) llrintl(x)
#define LD_LLROUND(x) llroundl(x)
#endif

union LdAlias {{
    long double ld;
    double d;
    uint64_t u64;
    uint8_t bytes[8];
}};

struct LdEnv {{
    uint8_t tag;
    union LdAlias u;
    int32_t code;
    long double extra;
    uint8_t tail;
}};

struct __attribute__((packed)) LdPacked {{
    uint8_t tag;
    long double val;
    uint8_t tail;
}};

struct LdFmtCase {{
    int kind;
    const char *name;
    long double val;
}};

static long double ld_cb_scalar(long double x, long double y) {{
    return x * 2.5L - y + 0.125L;
}}

static long double ld_cb_mixed(int32_t k, double d, long double ld, struct LdEnv env) {{
    return (long double)k + (long double)d + ld * 1.5L + env.u.ld + env.extra + (long double)env.code;
}}

static struct LdEnv ld_cb_ret_struct(struct LdEnv env, long double scale) {{
    struct LdEnv out = env;
    out.tag = (uint8_t)(env.tag + 1u);
    out.u.ld = env.u.ld * scale;
    out.extra = env.extra + scale;
    out.code = env.code * 2;
    return out;
}}

static long double ld_mixed_variadic(int tag, ...) {{
    va_list ap, ap_copy;
    va_start(ap, tag);
    int32_t i = va_arg(ap, int32_t);
    double d = va_arg(ap, double);
    long double ld1 = va_arg(ap, long double);
    const char *s = va_arg(ap, const char *);
    va_copy(ap_copy, ap);
    struct LdEnv env1 = va_arg(ap, struct LdEnv);
    long double ld2 = va_arg(ap, long double);
    uint64_t u64 = va_arg(ap, uint64_t);
    struct LdEnv env2 = va_arg(ap_copy, struct LdEnv);
    long double ld2_copy = va_arg(ap_copy, long double);
    va_end(ap_copy);
    va_end(ap);
    long double s_sum = (long double)((unsigned char)s[0] + (unsigned char)s[1] + (unsigned char)s[2]);
    long double check = (env1.u.ld == env2.u.ld && ld2 == ld2_copy) ? 1.0L : -1000.0L;
    return (long double)(tag + i + env1.code) + s_sum + (long double)d + ld1 + env1.u.ld + env1.extra + ld2 + (long double)(u64 & 255ULL) + check;
}}

int abi_run_long_double(char *out, int cap) {{
    AbiBuf buf;
    abi_buf_init(&buf, out, cap);

    /* 1. _Generic selection & float.h binary64 constants */
    abi_emit_exact_i64(&buf, "gen_ldbl_max", _Generic(LDBL_MAX, long double: 1, double: 2, default: 3));
    abi_emit_exact_i64(&buf, "gen_ldbl_min", _Generic(LDBL_MIN, long double: 1, double: 2, default: 3));
    abi_emit_exact_i64(&buf, "gen_ldbl_eps", _Generic(LDBL_EPSILON, long double: 1, double: 2, default: 3));
    abi_emit_exact_i64(&buf, "gen_ldbl_tmin", _Generic(LDBL_TRUE_MIN, long double: 1, double: 2, default: 3));
    abi_emit_exact_i64(&buf, "gen_lit_ld", _Generic(1.0L, long double: 1, double: 2, default: 3));
    abi_emit_exact_i64(&buf, "gen_lit_d", _Generic(1.0, long double: 1, double: 2, default: 3));
    emit_ld(&buf, "exact", "const_ldbl_max", LDBL_MAX);
    emit_ld(&buf, "exact", "const_ldbl_min", LDBL_MIN);
    emit_ld(&buf, "exact", "const_ldbl_eps", LDBL_EPSILON);
    emit_ld(&buf, "exact", "const_ldbl_tmin", LDBL_TRUE_MIN);

    /* 2. Structs, unions, packed structs & heap arrays containing long double */
    struct LdEnv env;
    memset(&env, 0, sizeof(env));
    env.tag = 7u;
    env.u.ld = {a1};
    env.code = -13;
    env.extra = {a2};
    env.tail = 99u;
    abi_emit_exact_u64(&buf, "union_u64", env.u.u64);
    abi_emit_exact_u64(&buf, "union_b0_b7", ((uint64_t)env.u.bytes[7] << 8) | env.u.bytes[0]);

    struct LdPacked *hp_pk = (struct LdPacked *)malloc(2 * sizeof(struct LdPacked));
    if (!hp_pk) return -1;
    hp_pk[0].tag = 0x11u;
    hp_pk[0].val = {a1};
    hp_pk[0].tail = 0x22u;
    hp_pk[1].tag = 0x33u;
    hp_pk[1].val = {a3};
    hp_pk[1].tail = 0x44u;
    abi_emit_exact_u64(&buf, "packed_ld_sz", (uint64_t)sizeof(struct LdPacked));
    emit_ld(&buf, "exact", "packed_ld_0", hp_pk[0].val);
    emit_ld(&buf, "exact", "packed_ld_1", hp_pk[1].val);
    free(hp_pk);

    /* 3. Mixed long double variadics (int, double, long double, pointer, struct, long double, uint64_t + va_copy) */
    long double vres = ld_mixed_variadic(5, -17, 3.25, {a2}, "MIX", env, {a3}, 0x123456789abcdef5ULL);
    emit_ld(&buf, "exact", "va_mixed", vres);

    /* 4. Indirect callbacks taking & returning long double and structs with long double */
    long double (*volatile cb1)(long double, long double) = ld_cb_scalar;
    long double (*volatile cb2)(int32_t, double, long double, struct LdEnv) = ld_cb_mixed;
    struct LdEnv (*volatile cb3)(struct LdEnv, long double) = ld_cb_ret_struct;
    emit_ld(&buf, "exact", "cb_scalar", cb1({a1}, {a2}));
    emit_ld(&buf, "exact", "cb_mixed", cb2(11, -2.5, {a3}, env));
    struct LdEnv env_out = cb3(env, 1.5L);
    emit_ld(&buf, "exact", "cb_struct_u", env_out.u.ld);
    emit_ld(&buf, "exact", "cb_struct_extra", env_out.extra);
    abi_emit_exact_i64(&buf, "cb_struct_code", env_out.code);

    /* 5. %Lf/%Le/%Lg/%La (and uppercase) formatting & scanning + strtold */
    char fbuf[128];
    const struct LdFmtCase fmts[] = {{
        {{ 0, "fmt_f_pos", 3.25L }},
        {{ 1, "fmt_f_neg", -12.75L }},
        {{ 0, "fmt_f_pzero", +0.0L }},
        {{ 0, "fmt_f_nzero", -0.0L }},
        {{ 2, "fmt_e_pos", 12.5L }},
        {{ 2, "fmt_e_neg", -0.0625L }},
        {{ 3, "fmt_g_pos", 7.5L }},
        {{ 3, "fmt_g_big", 1024.25L }},
        {{ 4, "fmt_a_pos", 1.5L }},
        {{ 5, "fmt_a_neg", -6.25L }},
        {{ 6, "fmt_F_pos", 3.25L }},
        {{ 7, "fmt_E_pos", 12.5L }},
        {{ 8, "fmt_G_pos", 7.5L }},
        {{ 9, "fmt_A_pos", 1.5L }},
        {{ 0, "fmt_f_pinf", HUGE_VALL }},
        {{ 0, "fmt_f_ninf", -HUGE_VALL }},
        {{ 6, "fmt_F_pinf", HUGE_VALL }},
    }};
    for (size_t i = 0; i < sizeof(fmts) / sizeof(fmts[0]); i++) {{
        int rn = ld_fmt(fbuf, sizeof(fbuf), fmts[i].kind, fmts[i].val);
        if (rn < 0) return -11;
        abi_emit_exact_str(&buf, fmts[i].name, fbuf);
    }}
    {{
        long double fmt_qnan = ld_from_bits(0x7ff8000000000000ULL);
        if (ld_fmt(fbuf, sizeof(fbuf), 0, fmt_qnan) < 0) return -12;
        abi_emit_exact_str(&buf, "fmt_f_qnan", fbuf);
        if (ld_fmt(fbuf, sizeof(fbuf), 6, fmt_qnan) < 0) return -13;
        abi_emit_exact_str(&buf, "fmt_F_qnan", fbuf);
    }}

    long double sf = 0.0L, se = 0.0L, sg = 0.0L, sa = 0.0L;
    int sret = ld_scan4("3.25 -1.25e+01 7.5 0x1.8p+2", &sf, &se, &sg, &sa);
    abi_emit_exact_i64(&buf, "scan_count", sret);
    emit_ld(&buf, "exact", "scan_f", sf);
    emit_ld(&buf, "exact", "scan_e", se);
    emit_ld(&buf, "exact", "scan_g", sg);
    emit_ld(&buf, "exact", "scan_a", sa);

    long double snz = 1.0L, s2 = 0.0L, s3 = 0.0L, s4 = 0.0L;
    int sret2 = ld_scan4("-0.0 0.0625 -0x1.4p+3 16.0", &snz, &s2, &s3, &s4);
    abi_emit_exact_i64(&buf, "scan2_count", sret2);
    emit_ld(&buf, "exact", "scan2_nzero", snz);
    emit_ld(&buf, "exact", "scan2_dec", s2);
    emit_ld(&buf, "exact", "scan2_hex", s3);
    emit_ld(&buf, "exact", "scan2_plain", s4);

    /* strtold: normal, hex, trailing text, inf, nan, overflow ERANGE, underflow ERANGE */
    const char *st_in1 = "  -12.75xyz";
    char *st_end = NULL;
    errno = 0;
    long double st_v1 = ld_strtold(st_in1, &st_end);
    abi_emit_exact_i64(&buf, "strtold_1_errno", errno == 0 ? 0 : 1);
    abi_emit_exact_i64(&buf, "strtold_1_off", (int64_t)(st_end - st_in1));
    emit_ld(&buf, "exact", "strtold_1_val", st_v1);

    errno = 0;
    long double st_hex = ld_strtold("0x1.4p+2", NULL);
    emit_ld(&buf, "exact", "strtold_hex", st_hex);

    errno = 0;
    long double st_ovf = ld_strtold("1e400", NULL);
    abi_emit_exact_i64(&buf, "strtold_ovf_erange", errno == ERANGE ? 1 : 0);
    emit_ld(&buf, "exact", "strtold_ovf_val", st_ovf);

    errno = 0;
    long double st_unf = ld_strtold("1e-400", NULL);
    abi_emit_exact_i64(&buf, "strtold_unf_erange", errno == ERANGE ? 1 : 0);
    emit_ld(&buf, "exact", "strtold_unf_val", st_unf);

    emit_ld(&buf, "exact", "strtold_inf", ld_strtold("-inf", NULL));
    emit_ld(&buf, "exact", "strtold_nan", ld_strtold("nan", NULL));

    /* 6. Integer <-> long double conversions */
    emit_ld(&buf, "exact", "cvt_i8", (long double)(int8_t)-128);
    emit_ld(&buf, "exact", "cvt_u8", (long double)(uint8_t)255u);
    emit_ld(&buf, "exact", "cvt_i16", (long double)(int16_t)-32768);
    emit_ld(&buf, "exact", "cvt_u16", (long double)(uint16_t)65535u);
    emit_ld(&buf, "exact", "cvt_i32_min", (long double)INT32_MIN);
    emit_ld(&buf, "exact", "cvt_i32_max", (long double)INT32_MAX);
    emit_ld(&buf, "exact", "cvt_u32_max", (long double)UINT32_MAX);
    emit_ld(&buf, "exact", "cvt_i64_neg", (long double)(-(1LL << 52) - 7LL));
    emit_ld(&buf, "exact", "cvt_u64_hi", (long double)((1ULL << 53) - 1ULL));
    emit_ld(&buf, "exact", "cvt_u64_msb", (long double)0x8000000000000000ULL);

    abi_emit_exact_i64(&buf, "trunc_pos_i32", (int64_t)(int32_t)3.75L);
    abi_emit_exact_i64(&buf, "trunc_neg_i32", (int64_t)(int32_t)-3.75L);
    abi_emit_exact_i64(&buf, "trunc_i32_min", (int64_t)(int32_t)(-2147483648.0L));
    abi_emit_exact_u64(&buf, "trunc_u32_max", (uint64_t)(uint32_t)(4294967295.0L));
    abi_emit_exact_i64(&buf, "trunc_i64", (int64_t)(-4503599627370495.0L));
    abi_emit_exact_u64(&buf, "trunc_u64", (uint64_t)(9007199254740991.0L));

    /* 7. Signed zero (+0.0L vs -0.0L), quiet NaN, and infinities */
    long double pz = +0.0L;
    long double nz = -0.0L;
    long double pinf = HUGE_VALL;
    long double ninf = -HUGE_VALL;
    long double qnan = ld_from_bits(0x7ff8000000000000ULL);
    volatile long double vz_p = pz;
    volatile long double vz_n = nz;
    volatile long double vinf = pinf;

    emit_ld(&buf, "exact", "sz_pz", pz);
    emit_ld(&buf, "exact", "sz_nz", nz);
    abi_emit_exact_i64(&buf, "sz_sign_pz", signbit(pz) ? 1 : 0);
    abi_emit_exact_i64(&buf, "sz_sign_nz", signbit(nz) ? 1 : 0);
    abi_emit_exact_i64(&buf, "sz_eq", (pz == nz) ? 1 : 0);
    emit_ld(&buf, "exact", "sz_div_pz", 1.0L / vz_p);
    emit_ld(&buf, "exact", "sz_div_nz", 1.0L / vz_n);
    emit_ld(&buf, "exact", "sz_add_pn", pz + nz);
    emit_ld(&buf, "exact", "sz_add_nn", nz + nz);
    emit_ld(&buf, "exact", "sz_fmin", LD_M2(fmin, nz, pz));
    emit_ld(&buf, "exact", "sz_fmax", LD_M2(fmax, nz, pz));
    emit_ld(&buf, "exact", "sz_copysign", LD_M2(copysign, 1.0L, nz));

    abi_emit_exact_str(&buf, "cls_qnan", fp_class_name(qnan));
    abi_emit_exact_str(&buf, "cls_pinf", fp_class_name(pinf));
    abi_emit_exact_str(&buf, "cls_ninf", fp_class_name(ninf));
    abi_emit_exact_str(&buf, "cls_zero", fp_class_name(nz));
    abi_emit_exact_str(&buf, "cls_sub", fp_class_name(LDBL_TRUE_MIN));
    abi_emit_exact_str(&buf, "cls_norm", fp_class_name(1.5L));
    abi_emit_exact_i64(&buf, "qnan_isnan", isnan(qnan) ? 1 : 0);
    abi_emit_exact_i64(&buf, "qnan_eq", (qnan == qnan) ? 1 : 0);
    abi_emit_exact_i64(&buf, "qnan_ne", (qnan != qnan) ? 1 : 0);
    abi_emit_exact_i64(&buf, "pinf_isinf", isinf(pinf) ? 1 : 0);
    abi_emit_exact_i64(&buf, "ninf_sign", signbit(ninf) ? 1 : 0);
    emit_ld(&buf, "exact", "inf_minus_inf", vinf - vinf);
    emit_ld(&buf, "exact", "zero_mul_inf", vz_p * vinf);
    emit_ld(&buf, "exact", "fmin_qnan", LD_M2(fmin, qnan, 2.5L));
    emit_ld(&buf, "exact", "fmax_qnan", LD_M2(fmax, qnan, 2.5L));

    /* 8. *l math functions (exact IEEE-754 bit parity + ULP<=2 transcendental parity + edge cases) */
    errno = 0;
    emit_ld(&buf, "exact", "m_fabs", LD_M1(fabs, -4.5L));
    emit_ld(&buf, "exact", "m_floor", LD_M1(floor, -2.25L));
    emit_ld(&buf, "exact", "m_ceil", LD_M1(ceil, -2.75L));
    emit_ld(&buf, "exact", "m_trunc", LD_M1(trunc, -2.75L));
    emit_ld(&buf, "exact", "m_round", LD_M1(round, 2.5L));
    emit_ld(&buf, "exact", "m_rint", LD_M1(rint, 2.5L));
    emit_ld(&buf, "exact", "m_nearbyint", LD_M1(nearbyint, 3.5L));
    emit_ld(&buf, "exact", "m_sqrt_exact", LD_M1(sqrt, 9.0L));
    abi_emit_exact_i64(&buf, "m_valid_errno", errno == 0 ? 0 : 1);
    emit_ld(&buf, "exact", "m_pow_exact", LD_M2(pow, 2.0L, 10.0L));
    emit_ld(&buf, "exact", "m_exp2_exact", LD_M1(exp2, 3.0L));
    emit_ld(&buf, "exact", "m_log2_exact", LD_M1(log2, 8.0L));
    emit_ld(&buf, "exact", "m_log10_exact", LD_M1(log10, 1000.0L));
    emit_ld(&buf, "exact", "m_fmod", LD_M2(fmod, 7.5L, 2.0L));
    emit_ld(&buf, "exact", "m_rem_neg", LD_M2(remainder, 3.0L, 2.0L));
    emit_ld(&buf, "exact", "m_rem_pos", LD_M2(remainder, 1.0L, 2.0L));
    emit_ld(&buf, "exact", "m_fdim_pos", LD_M2(fdim, 5.25L, 2.0L));
    emit_ld(&buf, "exact", "m_fdim_zero", LD_M2(fdim, 2.0L, 5.25L));
    emit_ld(&buf, "exact", "m_ldexp", LD_LDEXP(1.5L, 3));
    emit_ld(&buf, "exact", "m_scalbn", LD_SCALBN(-1.25L, -2));
    int fexp = 0;
    long double fmant = LD_FREXP(6.0L, &fexp);
    emit_ld(&buf, "exact", "m_frexp_mant", fmant);
    abi_emit_exact_i64(&buf, "m_frexp_exp", fexp);
    long double mod_ip = 0.0L;
    long double mod_fr = ld_modf(-3.75L, &mod_ip);
    emit_ld(&buf, "exact", "m_modf_ip", mod_ip);
    emit_ld(&buf, "exact", "m_modf_fr", mod_fr);
    long double mod_inf_ip = 0.0L;
    long double mod_inf_fr = ld_modf(-HUGE_VALL, &mod_inf_ip);
    emit_ld(&buf, "exact", "m_modf_ninf_ip", mod_inf_ip);
    emit_ld(&buf, "exact", "m_modf_ninf_fr", mod_inf_fr);
    emit_ld(&buf, "exact", "m_nextafter_up", LD_M2(nextafter, 1.0L, 2.0L));
    emit_ld(&buf, "exact", "m_nextafter_z_pos", LD_M2(nextafter, 0.0L, 1.0L));
    emit_ld(&buf, "exact", "m_nextafter_z_neg", LD_M2(nextafter, 0.0L, -1.0L));
    emit_ld(&buf, "exact", "m_fma", LD_M3(fma, 2.5L, 3.0L, -1.25L));
    abi_emit_exact_i64(&buf, "m_ilogb", LD_ILOGB(12.0L));
    emit_ld(&buf, "exact", "m_logb", LD_M1(logb, 12.0L));
    abi_emit_exact_i64(&buf, "m_llround", (int64_t)LD_LLROUND(-3.5L));
    abi_emit_exact_i64(&buf, "m_llrint", (int64_t)LD_LLRINT(4.5L));

    /* Transcendental *l math (seeded inputs, compared within <= 2 ULPs) */
    emit_ld(&buf, "ulp2", "m_sin", LD_M1(sin, {t_trig}));
    emit_ld(&buf, "ulp2", "m_cos", LD_M1(cos, {t_trig}));
    emit_ld(&buf, "ulp2", "m_tan", LD_M1(tan, {t_trig}));
    emit_ld(&buf, "ulp2", "m_asin", LD_M1(asin, {t_unit}));
    emit_ld(&buf, "ulp2", "m_acos", LD_M1(acos, {t_unit}));
    emit_ld(&buf, "ulp2", "m_atan", LD_M1(atan, {t_trig}));
    emit_ld(&buf, "ulp2", "m_atan2", LD_M2(atan2, {t_trig}, {t_pos}));
    emit_ld(&buf, "ulp2", "m_sinh", LD_M1(sinh, {t_trig}));
    emit_ld(&buf, "ulp2", "m_cosh", LD_M1(cosh, {t_trig}));
    emit_ld(&buf, "ulp2", "m_tanh", LD_M1(tanh, {t_trig}));
    emit_ld(&buf, "ulp2", "m_asinh", LD_M1(asinh, {t_pos}));
    emit_ld(&buf, "ulp2", "m_acosh", LD_M1(acosh, {t_gt1}));
    emit_ld(&buf, "ulp2", "m_atanh", LD_M1(atanh, {t_unit}));
    emit_ld(&buf, "ulp2", "m_exp", LD_M1(exp, {t_trig}));
    emit_ld(&buf, "ulp2", "m_expm1", LD_M1(expm1, {t_unit}));
    emit_ld(&buf, "ulp2", "m_log", LD_M1(log, {t_pos}));
    emit_ld(&buf, "ulp2", "m_log1p", LD_M1(log1p, {t_unit}));
    emit_ld(&buf, "ulp2", "m_cbrt", LD_M1(cbrt, {t_pos}));
    emit_ld(&buf, "ulp2", "m_hypot", LD_M2(hypot, {t_pos}, 3.0L));
    emit_ld(&buf, "ulp2", "m_erf", LD_M1(erf, {t_trig}));
    emit_ld(&buf, "ulp2", "m_erfc", LD_M1(erfc, {t_trig}));
    emit_ld(&buf, "ulp2", "m_pow_gen", LD_M2(pow, {t_pos}, 1.25L));
    emit_ld(&buf, "ulp2", "m_sqrt_gen", LD_M1(sqrt, {t_pos}));

    /* Domain & range edge cases */
    emit_ld(&buf, "exact", "edge_sqrt_neg", LD_M1(sqrt, -1.0L));
    emit_ld(&buf, "exact", "edge_log_neg", LD_M1(log, -1.0L));
    emit_ld(&buf, "exact", "edge_log_zero", LD_M1(log, 0.0L));
    emit_ld(&buf, "exact", "edge_acos_gt1", LD_M1(acos, 2.0L));
    emit_ld(&buf, "exact", "edge_acosh_lt1", LD_M1(acosh, 0.5L));
    emit_ld(&buf, "exact", "edge_atanh_one", LD_M1(atanh, 1.0L));
    emit_ld(&buf, "exact", "edge_fmod_zero", LD_M2(fmod, 5.0L, 0.0L));
    emit_ld(&buf, "exact", "edge_exp_ovf", LD_M1(exp, 1000.0L));
    emit_ld(&buf, "exact", "edge_exp_unf", LD_M1(exp, -1000.0L));

    return buf.overflow ? -99 : buf.len;
}}
"""


HOST_MAIN_C = r"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern int abi_run_bitfields(char *out, int cap);
extern int abi_run_aggregates(char *out, int cap);
#ifndef C2BLOOD_SKIP_LDOUBLE
extern int abi_run_long_double(char *out, int cap);
#endif

int main(int argc, char **argv) {
    const char *which = (argc > 1) ? argv[1] : "all";
    int cap = 131072;
    char *buf = (char *)malloc((size_t)cap);
    if (!buf) return 10;

    if (strcmp(which, "bitfields") == 0 || strcmp(which, "all") == 0) {
        int n = abi_run_bitfields(buf, cap);
        if (n < 0) { free(buf); return 11; }
        fputs("===SUITE:bitfields===\n", stdout);
        fwrite(buf, 1, (size_t)n, stdout);
    }
    if (strcmp(which, "aggregates") == 0 || strcmp(which, "all") == 0) {
        int n = abi_run_aggregates(buf, cap);
        if (n < 0) { free(buf); return 12; }
        fputs("===SUITE:aggregates===\n", stdout);
        fwrite(buf, 1, (size_t)n, stdout);
    }
#ifndef C2BLOOD_SKIP_LDOUBLE
    if (strcmp(which, "long_double") == 0 || strcmp(which, "all") == 0) {
        int n = abi_run_long_double(buf, cap);
        if (n < 0) { free(buf); return 13; }
        fputs("===SUITE:long_double===\n", stdout);
        fwrite(buf, 1, (size_t)n, stdout);
    }
#endif
    free(buf);
    return 0;
}
"""


def gen_behavioral_sources(seed: int, bf_count: int = 12):
    """Generate the behavioral ABI differential C fixtures for a seed."""
    return {
        "abi_common.h": ABI_COMMON_H,
        "check_bitfields.c": _gen_bitfields_c(seed, bf_count=bf_count),
        "check_aggregates.c": _gen_aggregates_c(seed),
        "check_long_double.c": _gen_long_double_c(seed),
    }


def build_recipe_dict(*, compact_memory: bool = False, debug_safety: bool = False,
                      alloc_canary: bool = False, alloc_quarantine: int = 0,
                      behavioral: bool = True):
    """Construct the recipe.json payload for the requested build-mode matrix flags."""
    files = ["check.c", "fuzz.h"]
    units = [{"path": "check.c"}]
    exports = ["check_all_layouts"]
    runtime = ["core"]
    if behavioral:
        files.extend(["abi_common.h", "check_bitfields.c", "check_aggregates.c", "check_long_double.c"])
        units.extend([
            {"path": "check_bitfields.c"},
            {"path": "check_aggregates.c"},
            {"path": "check_long_double.c"},
        ])
        exports.extend(["abi_run_bitfields", "abi_run_aggregates", "abi_run_long_double"])
        runtime = ["core", "text", "scan", "math"]
    recipe = {
        "package": "abifuzz",
        "runtime": runtime,
        "files": files,
        "layouts": ["fuzz.h"],
        "units": units,
        "exports": exports,
    }
    if compact_memory:
        recipe["compact_memory"] = True
    if debug_safety:
        recipe["debug_safety"] = True
    if alloc_canary or alloc_quarantine > 0:
        recipe["schema"] = 2
        if alloc_canary:
            recipe["alloc_canary"] = True
        if alloc_quarantine > 0:
            recipe["alloc_quarantine"] = int(alloc_quarantine)
    return recipe


def split_suite_stream(raw_text: str):
    """Split a `===SUITE:<name>===` delimited text stream into `{suite: text}`."""
    suites = {}
    current = None
    buf = []
    for line in raw_text.splitlines(keepends=True):
        m = re.fullmatch(r"===SUITE:([a-z0-9_]+)===\n?", line)
        if m:
            if current is not None:
                suites[current] = "".join(buf)
            current = m.group(1)
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        suites[current] = "".join(buf)
    return suites


def _f64_ordered_int(bits: int) -> int:
    if bits & (1 << 63):
        return -(bits & ((1 << 63) - 1))
    return bits


def _f64_ulp_distance(bits_a: int, bits_b: int):
    # Exact signed-zero check: +0.0 and -0.0 must never silently match if sign differs.
    mag_mask = (1 << 63) - 1
    if (bits_a & mag_mask) == 0 and (bits_b & mag_mask) == 0:
        return 0 if bits_a == bits_b else 1 << 62
    return abs(_f64_ordered_int(bits_a) - _f64_ordered_int(bits_b))


def compare_suite_outputs(suite: str, host_text: str, guest_text: str, max_ulp: int = 2):
    """Compare structured `mode|key|val` lines between host reference and guest output."""
    def parse(text):
        entries = []
        for idx, line in enumerate(text.splitlines()):
            if not line:
                continue
            parts = line.split("|", 2)
            if len(parts) != 3:
                raise Problem(f"{suite}: malformed output line {idx + 1}: {line!r}")
            entries.append(tuple(parts))
        return entries

    h_entries = parse(host_text)
    g_entries = parse(guest_text)
    mismatches = []
    if len(h_entries) != len(g_entries):
        mismatches.append({
            "suite": suite,
            "key": "<record_count>",
            "host": len(h_entries),
            "guest": len(g_entries),
            "reason": "line count mismatch",
        })
        return mismatches

    for (hm, hk, hv), (gm, gk, gv) in zip(h_entries, g_entries):
        if hm != gm or hk != gk:
            mismatches.append({
                "suite": suite,
                "key": f"{hk} vs {gk}",
                "host": f"{hm}|{hv}",
                "guest": f"{gm}|{gv}",
                "reason": "key or mode mismatch",
            })
            continue
        if hm == "exact":
            if hv != gv:
                mismatches.append({
                    "suite": suite,
                    "key": hk,
                    "host": hv,
                    "guest": gv,
                    "reason": "exact value mismatch",
                })
        elif hm == "ulp2":
            if hv == gv:
                continue
            if hv in ("qnan", "+inf", "-inf") or gv in ("qnan", "+inf", "-inf"):
                mismatches.append({
                    "suite": suite,
                    "key": hk,
                    "host": hv,
                    "guest": gv,
                    "reason": "special float class mismatch",
                })
                continue
            if not (hv.startswith("0x") and gv.startswith("0x")):
                mismatches.append({
                    "suite": suite,
                    "key": hk,
                    "host": hv,
                    "guest": gv,
                    "reason": "non-hex ulp2 payload",
                })
                continue
            dist = _f64_ulp_distance(int(hv, 16), int(gv, 16))
            if dist > max_ulp:
                mismatches.append({
                    "suite": suite,
                    "key": hk,
                    "host": hv,
                    "guest": gv,
                    "ulp": dist,
                    "reason": f"ulp distance {dist} > {max_ulp}",
                })
        else:
            raise Problem(f"{suite}: unknown comparison mode {hm!r} for {hk}")
    return mismatches


def run_host_reference(src_dir: Path, probe: dict, suites):
    """Compile and run the isolated host native reference binary per §2.4."""
    include_ld = "long_double" in suites and probe.get("status") == "supported"
    cc = probe.get("cc") or TOOLS["clang"]
    extra_flags = list(probe["flags"]) if include_ld else ["-ffp-contract=off"]
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="c2blood-abihost-") as htmp:
        ht = Path(htmp)
        main_c = ht / "host_main.c"
        main_c.write_text(HOST_MAIN_C)
        exe = ht / "host_ref"
        sources = [src_dir / "check_bitfields.c", src_dir / "check_aggregates.c"]
        defines = ["-DC2BLOOD_HOST_REF"]
        if include_ld:
            sources.append(src_dir / "check_long_double.c")
        else:
            defines.append("-DC2BLOOD_SKIP_LDOUBLE")
        libm = ["-lm"] if sys.platform.startswith("linux") else []
        cmd = [
            cc, "-std=c11", "-O1", *extra_flags, *defines,
            "-I", str(src_dir),
            str(main_c), *(str(s) for s in sources),
            *libm, "-o", str(exe),
        ]
        run(cmd, cwd=ht, env=ENV, timeout=60)
        raw = run([str(exe), "all"], cwd=ht, env=ENV, timeout=30).decode()
    return split_suite_stream(raw)


def _fn_fails(pkg: Path, unit_stem: str, fn_name: str) -> bool:
    for rel in ("code_bind.blood", f"code_unit_{unit_stem}.blood"):
        p = pkg / "generated" / rel
        if not p.is_file():
            continue
        for line in p.read_text().splitlines():
            if "pub fn " in line and (f".Cx.{fn_name}(" in line or f" {fn_name}(" in line):
                return " fails " in line
    return False


def _machine_fails(pkg: Path) -> bool:
    code = (pkg / "generated" / "image.blood").read_text()
    for line in code.splitlines():
        if "fn machine(" in line:
            return " fails " in line
    return False


def _call_blood(expr: str, throws: bool, err_ret: str) -> str:
    return f"{expr} catch {{ _ => {{ return {err_ret} }} }}" if throws else expr


def _generate_blood_harness(pkg: Path, truth, behavioral: bool):
    m_throws = _machine_fails(pkg)
    layout_throws = _fn_fails(pkg, "check", "check_all_layouts")

    layout_asserts = []
    for (name, key, _), expected in truth:
        if key == "sizeof":
            layout_asserts.append(f"    assert abifuzz.code.layout.size_{name} == {expected}u32")
        elif key == "alignof":
            layout_asserts.append(f"    assert abifuzz.code.layout.align_{name} == {expected}u32")
        else:
            layout_asserts.append(f"    assert abifuzz.code.layout.{name}_{key} == {expected}u32")

    m_probe = _call_blood("machine()", m_throws, "-9998")
    c_layout = _call_blood("vm.check_all_layouts()", layout_throws, "-9999")

    probe_lines = [
        "namespace abifuzz",
        "pub fn run_probe() -> i32 {",
        "    provide { abifuzz.code.call.All } {",
        f"        let vm = {m_probe}",
        f"        let rc = {c_layout}",
        "        if vm.fault || vm.sp != abifuzz.mem.STACK_LO { return -9000 }",
        "        rc",
        "    }",
        "}",
    ]

    if behavioral:
        bf_throws = _fn_fails(pkg, "check_bitfields", "abi_run_bitfields")
        agg_throws = _fn_fails(pkg, "check_aggregates", "abi_run_aggregates")
        ld_throws = _fn_fails(pkg, "check_long_double", "abi_run_long_double")
        m_behav = _call_blood("machine()", m_throws, "(-98, Vec.new<u8>())")
        c_bf = _call_blood("vm.abi_run_bitfields(buf, cap.to_i32())", bf_throws, "(-91, Vec.new<u8>())")
        c_agg = _call_blood("vm.abi_run_aggregates(buf, cap.to_i32())", agg_throws, "(-92, Vec.new<u8>())")
        c_ld = _call_blood("vm.abi_run_long_double(buf, cap.to_i32())", ld_throws, "(-93, Vec.new<u8>())")
        probe_lines.extend([
            "pub fn run_behavior(suite: i32) -> (i32, Vec<u8>) {",
            "    provide { abifuzz.code.call.All } {",
            f"        let vm = {m_behav}",
            "        let cap: u32 = 131072u32",
            "        let buf = vm.malloc(cap)",
            "        if buf == 0u32 || vm.fault { return (-1, Vec.new<u8>()) }",
            "        let n = match suite {",
            f"            0 => {c_bf}",
            f"            1 => {c_agg}",
            f"            2 => {c_ld}",
            "            _ => -2",
            "        }",
            "        if n < 0 || vm.fault || vm.sp != abifuzz.mem.STACK_LO {",
            "            vm.free(buf)",
            "            return (if n < 0 { n } else { -3 }, Vec.new<u8>())",
            "        }",
            "        let got = abifuzz.mem.read_bytes(vm, buf, n.to_u64(), cap.to_u64())",
            "        vm.free(buf)",
            "        if vm.fault { return (-4, Vec.new<u8>()) }",
            "        match got {",
            "            .Some(bytes) => (n, bytes)",
            "            .None => (-5, Vec.new<u8>())",
            "        }",
            "    }",
            "}",
        ])

    (pkg / "probe.blood").write_text("\n".join(probe_lines) + "\n")

    test_lines = [
        "namespace abifuzz",
        'test "abi layout fuzz parity" {',
        "    assert run_probe() == 0",
    ]
    if behavioral:
        test_lines.extend([
            "    let (n0, _) = run_behavior(0)",
            "    assert n0 > 0",
            "    let (n1, _) = run_behavior(1)",
            "    assert n1 > 0",
            "    let (n2, _) = run_behavior(2)",
            "    assert n2 > 0",
        ])
    test_lines.extend(layout_asserts)
    test_lines.append("}")
    (pkg / "fuzz_test.blood").write_text("\n".join(test_lines) + "\n")


def _write_main_blood(pkg: Path, behavioral: bool):
    if behavioral:
        main_src = (
            "namespace abifuzz\n"
            "pub fn main() -> u8 needs { std.sys.Stdio } fails { std.sys.IoError } {\n"
            "    if run_probe() != 0 { return 1u8 }\n"
            "    let (n0, b0) = run_behavior(0)\n"
            "    if n0 <= 0 { return 2u8 }\n"
            '    std.sys.Stdio.write_out(std.bytes.of_str("===SUITE:bitfields===\\n"))?\n'
            "    std.sys.Stdio.write_out(b0.view_of())?\n"
            "    let (n1, b1) = run_behavior(1)\n"
            "    if n1 <= 0 { return 3u8 }\n"
            '    std.sys.Stdio.write_out(std.bytes.of_str("===SUITE:aggregates===\\n"))?\n'
            "    std.sys.Stdio.write_out(b1.view_of())?\n"
            "    let (n2, b2) = run_behavior(2)\n"
            "    if n2 <= 0 { return 4u8 }\n"
            '    std.sys.Stdio.write_out(std.bytes.of_str("===SUITE:long_double===\\n"))?\n'
            "    std.sys.Stdio.write_out(b2.view_of())?\n"
            "    0u8\n"
            "}\n"
        )
    else:
        main_src = (
            "namespace abifuzz\n"
            "pub fn main() -> u8 {\n"
            "    if run_probe() == 0 { 0u8 } else { 1u8 }\n"
            "}\n"
        )
    (pkg / "main.blood").write_text(main_src)
    pblood = pkg / "package.blood"
    text = pblood.read_text()
    if 'entry: "abifuzz.main"' not in text:
        text = text.replace('version: "0.1.0"', 'version: "0.1.0"\n    entry: "abifuzz.main"')
    if behavioral and "caps: []" in text:
        text = text.replace("caps: []", "caps: [.Stdio]")
    pblood.write_text(text)


def run_fuzz(seed: int = 20261229, count: int = 256, cross_opt: bool = True, *,
             opt=None, compact_memory: bool = False, debug_safety: bool = False,
             alloc_canary: bool = False, alloc_quarantine: int = 0,
             behavioral: bool = True):
    header, records = gen_cases(seed, count)
    behav_sources = gen_behavioral_sources(seed) if behavioral else {}
    probe = probe_host_long_double() if behavioral else None

    if opt is not None and not cross_opt:
        opt_levels = [int(opt)]
    elif opt is not None and cross_opt:
        opt_levels = sorted({0, 3, int(opt)})
    elif cross_opt:
        opt_levels = [0, 3]
    else:
        opt_levels = [3]

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="c2blood-abifuzz-") as tmp:
        t = Path(tmp)
        rdir = t / "recipe"
        sdir = rdir / "src"
        sdir.mkdir(parents=True)
        hpath = sdir / "fuzz.h"
        hpath.write_text(header)
        truth = clang_wasm32_truth(hpath, records)

        clines = ['#include "fuzz.h"', "int check_all_layouts(void) {"]
        for idx, ((name, key, expr), expected) in enumerate(truth):
            clines.append(f"    if ((unsigned long)({expr}) != {expected}UL) return {idx + 1};")
        clines.append("    return 0;")
        clines.append("}")
        (sdir / "check.c").write_text("\n".join(clines) + "\n")
        for fname, content in behav_sources.items():
            (sdir / fname).write_text(content)

        recipe = build_recipe_dict(
            compact_memory=compact_memory,
            debug_safety=debug_safety,
            alloc_canary=alloc_canary,
            alloc_quarantine=alloc_quarantine,
            behavioral=behavioral,
        )
        (rdir / "recipe.json").write_text(json.dumps(recipe, indent=2) + "\n")

        pkg = t / "pkg"
        env = dict(ENV, C2BLOOD_BLOOD=TOOLS["blood"], C2BLOOD_CLANG=TOOLS["clang"])
        run([str(ROOT / "c2blood"), "build", str(rdir / "recipe.json"), "--dest", str(pkg)],
            cwd=ROOT, env=env, timeout=180)

        _generate_blood_harness(pkg, truth, behavioral=behavioral)
        run([TOOLS["blood"], "test"], cwd=pkg, env=env, timeout=180)

        _write_main_blood(pkg, behavioral=behavioral)
        guest_outputs = {}
        for level in opt_levels:
            exe = t / f"abifuzz_opt{level}"
            run([TOOLS["blood"], "build", "abifuzz.main", "--opt", str(level), "-o", str(exe)],
                cwd=pkg, env=env, timeout=180)
            guest_outputs[level] = run([str(exe)], cwd=t, env=env, timeout=30).decode()

        if len(opt_levels) > 1:
            base_opt = opt_levels[0]
            base_out = guest_outputs[base_opt]
            for level in opt_levels[1:]:
                if guest_outputs[level] != base_out:
                    raise Problem(f"opt parity mismatch between --opt {base_opt} and --opt {level}")

        suite_report = {}
        total_mismatches = 0
        if behavioral:
            guest_suites = split_suite_stream(guest_outputs[opt_levels[0]])
            host_suites = run_host_reference(sdir, probe, ["bitfields", "aggregates", "long_double"])
            for sname in ("bitfields", "aggregates", "long_double"):
                if sname == "long_double" and probe["status"] != "supported":
                    suite_report[sname] = {
                        "status": "inconclusive",
                        "reason": probe["reason"],
                        "guest_lines": len(guest_suites.get(sname, "").splitlines()),
                    }
                    continue
                if sname not in guest_suites or sname not in host_suites:
                    raise Problem(f"missing suite {sname!r} in differential output")
                mismatches = compare_suite_outputs(sname, host_suites[sname], guest_suites[sname])
                total_mismatches += len(mismatches)
                suite_report[sname] = {
                    "status": "pass" if not mismatches else "fail",
                    "checks": len(host_suites[sname].splitlines()),
                    "mismatches": len(mismatches),
                }
                if mismatches:
                    raise Problem(f"{sname} differential mismatch: {json.dumps(mismatches[:5])}")

        return {
            "target_profile": TARGET_PROFILE_ID,
            "seed": seed,
            "records": len(records),
            "checks": len(truth),
            "cross_opt": len(opt_levels) > 1,
            "opt_levels": opt_levels,
            "modes": {
                "compact_memory": compact_memory,
                "debug_safety": debug_safety,
                "alloc_canary": alloc_canary,
                "alloc_quarantine": alloc_quarantine,
            },
            "host_long_double_probe": probe,
            "behavioral_suites": suite_report,
            "mismatches": total_mismatches,
        }


def run_self_test(seed: int = 20261229, count: int = 32):
    """Offline self-test validating host ld64 probing, wasm32 Clang syntax/truth,
    host reference execution, differential comparator, and CLI/recipe matrix logic
    WITHOUT invoking `./c2blood`.
    """
    # 1. Verify real host long double probe + synthetic fallback/inconclusive branches.
    real_probe = probe_host_long_double()
    if real_probe["status"] not in ("supported", "inconclusive"):
        raise Problem(f"unexpected probe status: {real_probe}")

    def _mock_linux_runner(cmd, _exe):
        if "-mlong-double-64" in cmd and "-ffp-contract=off" in cmd:
            return True, ""
        return False, "sizeof(long double) == 16"

    linux_probe = probe_host_long_double(cc="mock-clang", runner=_mock_linux_runner)
    if linux_probe["status"] != "supported" or linux_probe["flags"] != ["-mlong-double-64", "-ffp-contract=off"]:
        raise Problem(f"Linux -mlong-double-64 fallback probe failed: {linux_probe}")

    def _mock_fail_runner(_cmd, _exe):
        return False, "unsupported 128-bit long double"

    inc_probe = probe_host_long_double(cc="mock-clang", runner=_mock_fail_runner)
    if inc_probe["status"] != "inconclusive" or inc_probe["flags"] is not None:
        raise Problem(f"inconclusive probe fallback failed: {inc_probe}")

    # 2. Verify no ctypes / c_longdouble host-boundary crossing exists in this module (§2.4 rule 2).
    if "ctypes" in globals():
        raise Problem("abi_fuzz must not import ctypes or pass ctypes.c_longdouble across host boundaries")

    # 3. Generate layout + behavioral fixtures and syntax-check every C unit under
    #    host clang with -target wasm32-unknown-unknown -Xclang -mlong-double-64
    #    -fsyntax-only -nostdinc -isystem include.
    header, records = gen_cases(seed, count)
    behav_sources = gen_behavioral_sources(seed)

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="c2blood-abifuzz-selftest-") as tmp:
        t = Path(tmp)
        hpath = t / "fuzz.h"
        hpath.write_text(header)
        truth = clang_wasm32_truth(hpath, records)

        # Verify curated long double layout truth explicitly.
        truth_map = {(name, key): val for (name, key, _), val in truth}
        if truth_map.get(("EdgeLdUnion", "sizeof")) != 8 or truth_map.get(("EdgeLdUnion", "alignof")) != 8:
            raise Problem(f"EdgeLdUnion wasm32 ld64 layout mismatch: {truth_map.get(('EdgeLdUnion', 'sizeof'))}")
        if truth_map.get(("EdgeWidePackedU64", "sizeof")) != 9:
            raise Problem(f"EdgeWidePackedU64 expected size 9, got {truth_map.get(('EdgeWidePackedU64', 'sizeof'))}")
        if truth_map.get(("EdgeWidePackedS60", "sizeof")) != 9:
            raise Problem(f"EdgeWidePackedS60 expected size 9, got {truth_map.get(('EdgeWidePackedS60', 'sizeof'))}")
        if truth_map.get(("EdgePackedLd", "sizeof")) != 10:
            raise Problem(f"EdgePackedLd expected size 10, got {truth_map.get(('EdgePackedLd', 'sizeof'))}")

        clines = ['#include "fuzz.h"', "int check_all_layouts(void) {"]
        for idx, ((name, key, expr), expected) in enumerate(truth):
            clines.append(f"    if ((unsigned long)({expr}) != {expected}UL) return {idx + 1};")
        clines.append("    return 0;")
        clines.append("}")
        (t / "check.c").write_text("\n".join(clines) + "\n")
        for fname, content in behav_sources.items():
            (t / fname).write_text(content)

        c_units = ["check.c", "check_bitfields.c", "check_aggregates.c", "check_long_double.c"]
        syntax_checked = []
        for unit in c_units:
            run([
                TOOLS["clang"],
                *TARGET_SYNTAX_BASE_FLAGS,
                "-fsyntax-only",
                "-Wall", "-Wextra", "-Werror=format",
                "-isystem", str(ROOT / "include"),
                "-I", str(t),
                str(t / unit),
            ], cwd=t, env=ENV, timeout=60)
            syntax_checked.append(unit)

        # 4. Run host reference binary twice and verify determinism + non-empty suites.
        host_run1 = run_host_reference(t, real_probe, ["bitfields", "aggregates", "long_double"])
        host_run2 = run_host_reference(t, real_probe, ["bitfields", "aggregates", "long_double"])
        if host_run1 != host_run2:
            raise Problem("host reference binary produced nondeterministic output")
        expected_suites = ["bitfields", "aggregates"]
        if real_probe["status"] == "supported":
            expected_suites.append("long_double")
        suite_counts = {}
        for sname in expected_suites:
            if sname not in host_run1 or not host_run1[sname].strip():
                raise Problem(f"host reference missing output for suite {sname!r}")
            mismatches = compare_suite_outputs(sname, host_run1[sname], host_run2[sname])
            if mismatches:
                raise Problem(f"self-comparison mismatch in {sname}: {mismatches[:3]}")
            suite_counts[sname] = len(host_run1[sname].splitlines())

    # 5. Unit-test differential comparator edge cases (exact mismatch, ULP<=2, ULP>2, signed zero).
    if compare_suite_outputs("t", "exact|a|1\n", "exact|a|1\n"):
        raise Problem("exact match failed")
    if not compare_suite_outputs("t", "exact|a|1\n", "exact|a|2\n"):
        raise Problem("exact mismatch was missed")
    if compare_suite_outputs("t", "ulp2|x|0x3ff0000000000000\n", "ulp2|x|0x3ff0000000000002\n"):
        raise Problem("2-ULP match rejected")
    if not compare_suite_outputs("t", "ulp2|x|0x3ff0000000000000\n", "ulp2|x|0x3ff0000000000003\n"):
        raise Problem("3-ULP mismatch was missed")
    if not compare_suite_outputs("t", "ulp2|z|0x0000000000000000\n", "ulp2|z|0x8000000000000000\n"):
        raise Problem("signed zero sign mismatch was missed")
    if compare_suite_outputs("t", "ulp2|n|qnan\n", "ulp2|n|qnan\n"):
        raise Problem("qnan match rejected")

    # 6. Unit-test CLI flags & recipe schema-2 build-mode matrix generation.
    p_pos = parse_args(["12345", "64"])
    if p_pos.seed != 12345 or p_pos.count != 64 or not p_pos.opt_parity:
        raise Problem(f"positional CLI parse regression: {p_pos}")
    p_opt0 = parse_args(["--opt", "0", "--compact-memory", "--debug-safety", "--alloc-canary"])
    if p_opt0.opt != 0 or p_opt0.opt_parity or not (p_opt0.compact_memory and p_opt0.debug_safety and p_opt0.alloc_canary):
        raise Problem(f"flag CLI parse regression: {p_opt0}")
    p_both = parse_args(["--opt", "3", "--opt-parity"])
    if p_both.opt != 3 or not p_both.opt_parity:
        raise Problem(f"opt-parity CLI parse regression: {p_both}")
    r_v1 = build_recipe_dict(compact_memory=True, debug_safety=True)
    if "schema" in r_v1 or not r_v1.get("compact_memory") or not r_v1.get("debug_safety"):
        raise Problem(f"v1 recipe build error: {r_v1}")
    r_v2 = build_recipe_dict(alloc_canary=True, alloc_quarantine=16)
    if r_v2.get("schema") != 2 or not r_v2.get("alloc_canary") or r_v2.get("alloc_quarantine") != 16:
        raise Problem(f"v2 recipe build error: {r_v2}")

    return {
        "self_test": "passed",
        "target_profile": TARGET_PROFILE_ID,
        "seed": seed,
        "records": len(records),
        "layout_checks": len(truth),
        "wasm32_syntax_checked": syntax_checked,
        "host_long_double_probe": {
            "real": {k: real_probe[k] for k in ("status", "flags", "sizeof_long_double", "ldbl_mant_dig")},
            "linux_fallback_mock": linux_probe["flags"],
            "inconclusive_mock": inc_probe["status"],
        },
        "host_reference_suites": suite_counts,
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pos_seed", nargs="?", type=int, default=None,
                        help="Optional positional RNG seed (backward-compatible)")
    parser.add_argument("pos_count", nargs="?", type=int, default=None,
                        help="Optional positional random record count (backward-compatible)")
    parser.add_argument("--seed", type=int, default=None, help="RNG seed (default: 20261229)")
    parser.add_argument("--count", type=int, default=None, help="Random record count (default: 256)")
    parser.add_argument("--opt", type=int, choices=[0, 1, 2, 3], default=None,
                        help="Compile and run guest binary at a specific Blood --opt level")
    parity_group = parser.add_mutually_exclusive_group()
    parity_group.add_argument("--opt-parity", dest="opt_parity", action="store_true", default=None,
                              help="Compare --opt 0 vs --opt 3 parity (default when --opt is omitted)")
    parity_group.add_argument("--no-opt-parity", dest="opt_parity", action="store_false",
                              help="Disable --opt 0 vs --opt 3 parity check")
    parser.add_argument("--compact-memory", action="store_true",
                        help="Enable recipe compact_memory mode")
    parser.add_argument("--debug-safety", action="store_true",
                        help="Enable recipe debug_safety mode")
    parser.add_argument("--alloc-canary", action="store_true",
                        help="Enable schema-2 recipe alloc_canary mode")
    parser.add_argument("--alloc-quarantine", type=int, default=0,
                        help="Enable schema-2 recipe alloc_quarantine depth (0..4096)")
    parser.add_argument("--layout-only", action="store_true",
                        help="Run only record-layout differential checks (skip behavioral suites)")
    parser.add_argument("--matrix", action="store_true",
                        help="Run build-mode parity matrix across compact_memory/debug_safety/alloc_canary and opt 0/3")
    parser.add_argument("--self-test", action="store_true",
                        help="Validate host ld64 probe, wasm32 Clang syntax, and host oracle without invoking ./c2blood")

    ns = parser.parse_args(argv)
    ns.seed = ns.seed if ns.seed is not None else (ns.pos_seed if ns.pos_seed is not None else 20261229)
    ns.count = ns.count if ns.count is not None else (ns.pos_count if ns.pos_count is not None else 256)
    if ns.opt_parity is None:
        ns.opt_parity = ns.opt is None
    return ns


def main(argv=None):
    args = parse_args(argv)
    if args.self_test:
        print(json.dumps(run_self_test(seed=args.seed, count=min(args.count, 64)), indent=2))
        return
    if args.matrix:
        configs = [
            {"compact_memory": False, "debug_safety": False, "alloc_canary": False},
            {"compact_memory": True, "debug_safety": False, "alloc_canary": False},
            {"compact_memory": False, "debug_safety": True, "alloc_canary": False},
            {"compact_memory": True, "debug_safety": True, "alloc_canary": True},
        ]
        results = []
        for idx, cfg in enumerate(configs):
            results.append(run_fuzz(
                seed=args.seed + idx,
                count=args.count,
                cross_opt=True,
                opt=args.opt,
                behavioral=not args.layout_only,
                alloc_quarantine=args.alloc_quarantine,
                **cfg,
            ))
        print(json.dumps({"matrix": results, "mismatches": sum(r["mismatches"] for r in results)}, indent=2))
        return
    report = run_fuzz(
        seed=args.seed,
        count=args.count,
        cross_opt=args.opt_parity,
        opt=args.opt,
        compact_memory=args.compact_memory,
        debug_safety=args.debug_safety,
        alloc_canary=args.alloc_canary,
        alloc_quarantine=args.alloc_quarantine,
        behavioral=not args.layout_only,
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

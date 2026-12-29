"""Offline differential ABI & record-layout fuzzer against Clang wasm32-unknown-unknown.

Generates seeded random C records (structs, unions, nested anonymous records, named and
unnamed bitfields, zero-width bitfields, packed attributes, aligned attributes, aligned
typedefs, and array typedefs), compiles them with Clang `-target wasm32-unknown-unknown`
to extract ground-truth `sizeof`, `_Alignof`, and `offsetof`, and verifies that c2blood's
translated Blood runtime AND generated `layout.blood` constants match byte-for-byte across
both `--opt 0` and `--opt 3`.
"""
import json
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from common import BUILD, ENV, ROOT, TOOLS, Problem, run

SCALARS = [
    "int8_t", "uint8_t", "int16_t", "uint16_t",
    "int32_t", "uint32_t", "int64_t", "uint64_t",
    "float", "double", "void *", "_Bool",
]

BF_TYPES = [
    ("uint8_t", 8),
    ("uint16_t", 16),
    ("uint32_t", 32),
    ("int32_t", 32),
    ("uint64_t", 64),
]


def gen_cases(seed: int, count: int):
    rng = random.Random(seed)
    decls = [
        "#include <stddef.h>",
        "#include <stdint.h>",
        "#include <stdbool.h>",
        "typedef int32_t aligned8_i32 __attribute__((aligned(8)));",
        "typedef uint16_t aligned4_u16 __attribute__((aligned(4)));",
        "typedef struct { uint8_t a; uint32_t b; } Inner;",
        "typedef struct { uint16_t k; uint8_t v; } InnerArr3[3];",
    ]
    records = []  # (name, fields: list[(fname, is_bitfield)])

    for idx in range(count):
        kind = "union" if rng.random() < 0.2 else "struct"
        packed = rng.random() < 0.25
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
            if r < 0.30:
                bty, maxw = rng.choice(BF_TYPES)
                if rng.random() < 0.15 and kind == "struct":
                    lines.append(f"    {bty} : 0;")
                elif rng.random() < 0.20:
                    w = rng.randint(1, min(maxw, 12))
                    lines.append(f"    {bty} : {w};")
                else:
                    w = rng.randint(1, min(maxw, 29))
                    fname = f"bf_{fi}"
                    fpack = " __attribute__((packed))" if (not packed and rng.random() < 0.15) else ""
                    lines.append(f"    {bty} {fname} : {w}{fpack};")
                    fields.append((fname, True))
                    has_named = True
            elif r < 0.45:
                fname = f"f_{fi}"
                arr_n = rng.randint(1, 4)
                sty = rng.choice(SCALARS)
                lines.append(f"    {sty} {fname}[{arr_n}];")
                fields.append((fname, False))
                has_named = True
            elif r < 0.58:
                fname = f"f_{fi}"
                ty = rng.choice(["aligned8_i32", "aligned4_u16", "Inner", "InnerArr3"])
                lines.append(f"    {ty} {fname};")
                fields.append((fname, False))
                has_named = True
            elif r < 0.68 and kind == "struct":
                # Nested anonymous struct/union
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

    header = "\n".join(decls) + "\n"
    return header, records


def clang_wasm32_truth(header_path: Path, records):
    """Extract exact wasm32 sizeof, _Alignof, and offsetof via Clang constant evaluation."""
    # Emit a C file with static enum/array constants evaluated by Clang wasm32 itself!
    lines = [f'#include "{header_path.name}"', "const unsigned long c_truth[] = {"]
    entries = []
    for name, kind, fields in records:
        tag = f"{kind} {name}"
        entries.append((name, "sizeof", f"sizeof({tag})"))
        entries.append((name, "alignof", f"_Alignof({tag})"))
        for fname, is_bf in fields:
            if not is_bf:
                entries.append((name, fname, f"offsetof({tag}, {fname})"))
    for _, _, expr in entries:
        lines.append(f"    (unsigned long)({expr}),")
    lines.append("};")
    probe_c = header_path.parent / "truth.c"
    probe_c.write_text("\n".join(lines) + "\n")
    out = run([
        TOOLS["clang"], "-target", "wasm32-unknown-unknown", "-std=c11",
        "-ffreestanding", "-nostdlibinc", "-isystem", str(ROOT / "include"),
        "-I", str(header_path.parent),
        "-emit-llvm", "-S", "-O0", "-o", "-", str(probe_c),
    ], cwd=BUILD).decode()
    # Parse `@c_truth = constant [N x i32] [i32 ..., ...]` from LLVM IR!
    m = re.search(r"@c_truth\s*=\s*[^[]*constant\s*\[\d+\s+x\s+i32\]\s*\[([^\]]+)\]", out)
    if not m:
        raise Problem(f"failed to parse wasm32 LLVM IR truth table:\n{out[:1200]}")
    vals = [int(tok.strip().split()[-1]) for tok in m.group(1).split(",") if tok.strip()]
    if len(vals) != len(entries):
        raise Problem(f"truth count mismatch: {len(vals)} vs {len(entries)}")
    return list(zip(entries, vals))


def run_fuzz(seed: int = 20261229, count: int = 256, cross_opt: bool = True):
    header, records = gen_cases(seed, count)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="c2blood-abifuzz-") as tmp:
        t = Path(tmp)
        rdir = t / "recipe"
        sdir = rdir / "src"
        sdir.mkdir(parents=True)
        hpath = sdir / "fuzz.h"
        hpath.write_text(header)
        truth = clang_wasm32_truth(hpath, records)

        # Build a C function checking every sizeof, _Alignof, and offsetof inside guest C code!
        clines = ['#include "fuzz.h"', "int check_all_layouts(void) {"]
        for idx, ((name, key, expr), expected) in enumerate(truth):
            clines.append(f"    if ((unsigned long)({expr}) != {expected}UL) return {idx + 1};")
        clines.append("    return 0;")
        clines.append("}")
        (sdir / "check.c").write_text("\n".join(clines) + "\n")
        (rdir / "recipe.json").write_text(json.dumps({
            "package": "abifuzz",
            "runtime": ["core"],
            "files": ["check.c", "fuzz.h"],
            "layouts": ["fuzz.h"],
            "units": [{"path": "check.c"}],
            "exports": ["check_all_layouts"],
        }))
        pkg = t / "pkg"
        env = dict(ENV, C2BLOOD_BLOOD=TOOLS["blood"], C2BLOOD_CLANG=TOOLS["clang"])
        run([str(ROOT / "c2blood"), "build", str(rdir / "recipe.json"), "--dest", str(pkg)],
            cwd=ROOT, env=env, timeout=180)

        # Also check every generated code_layout.blood constant against Clang wasm32 truth!
        layout_asserts = []
        for (name, key, _), expected in truth:
            if key == "sizeof":
                layout_asserts.append(f"    assert abifuzz.code.layout.size_{name} == {expected}u32")
            elif key == "alignof":
                layout_asserts.append(f"    assert abifuzz.code.layout.align_{name} == {expected}u32")
            else:
                layout_asserts.append(f"    assert abifuzz.code.layout.{name}_{key} == {expected}u32")

        (pkg / "probe.blood").write_text(
            "namespace abifuzz\n"
            "pub fn run_probe() -> i32 {\n"
            "    provide { abifuzz.code.call.All } {\n"
            "        let vm = machine()\n"
            "        vm.check_all_layouts()\n"
            "    }\n"
            "}\n"
        )
        (pkg / "fuzz_test.blood").write_text(
            "namespace abifuzz\n"
            'test "abi layout fuzz parity" {\n'
            "    assert run_probe() == 0\n"
            + "\n".join(layout_asserts)
            + "\n}\n"
        )
        run([TOOLS["blood"], "test"], cwd=pkg, env=env, timeout=180)

        if cross_opt:
            # Verify --opt 0 and --opt 3 binaries both pass identically.
            (pkg / "main.blood").write_text(
                "namespace abifuzz\n"
                "pub fn main() -> u8 {\n"
                "    if run_probe() == 0 { 0u8 } else { 1u8 }\n"
                "}\n"
            )
            pblood = pkg / "package.blood"
            pblood.write_text(pblood.read_text().replace('version: "0.1.0"', 'version: "0.1.0"\n    entry: "abifuzz.main"'))
            for opt in (0, 3):
                exe = t / f"abifuzz_opt{opt}"
                run([TOOLS["blood"], "build", "abifuzz.main", "--opt", str(opt), "-o", str(exe)],
                    cwd=pkg, env=env, timeout=180)
                run([str(exe)], cwd=t, env=env, timeout=30)

        return dict(
            seed=seed,
            records=len(records),
            checks=len(truth),
            cross_opt=cross_opt,
            mismatches=0,
        )


if __name__ == "__main__":
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 20261229
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 256
    print(json.dumps(run_fuzz(seed=seed, count=count), indent=2))

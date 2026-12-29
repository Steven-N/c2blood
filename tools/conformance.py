"""Defined-behaviour native comparisons using the production builder and Blood-only harness."""
import json
from pathlib import Path
import struct
import tempfile
from build import Builder, output_for, exclusive
from common import BUILD, ROOT, STATE, Problem, run, save_json
from harness import Driver, compare
from inputs import Recipe, require

PIN = "ctests-5c7275656d751de0e68b2d340a95b5681858ed07"
SANITIZED = ["clang", "-std=gnu11", "-O1", "-ffp-contract=off", "-Werror=unsequenced",
             "-Werror=uninitialized", "-Werror=format", "-fsanitize=undefined,float-cast-overflow",
             "-fno-sanitize-recover=all"]

# Eligibility review of the entire pinned single-exec collection. No source rewrites.
EXCLUDED = {
    25: "strlen declared with incompatible return and argument types",
    32: "last post-decrement forms a pointer before the first element",
    95: "converts a function pointer to void *, outside portable C",
    103: "dereferences void * storage through an incompatible int **",
    141: "token pasting example evaluates two uninitialized locals",
    144: "reads uninitialized condition and drops pointer qualifiers",
    178: "printf %d receives size_t",
    179: "printf %d receives strlen result of type size_t",
    184: "printf %d receives size_t",
    187: "requires a host file, excluded from the in-memory runtime",
    189: "requires FILE, stdout and an indirect fprintf call",
    200: "left shifts negative signed values",
    204: "arm64 calling-convention exercise passes active long double values and aggregates as varargs",
    210: "explicit stdcall is ignored by the target",
    213: "passes unsigned long to printf %ld",
    214: "fabricates host pointer values from integers and lacks a non-void return",
    215: "passes unsigned long to printf %ld",
    216: "relies on zero-size struct extensions and target layout",
    217: "stores through an unsigned * alias into a char array without guaranteed alignment"
}


def temporary_recipe(root, name, data):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    save_json(folder / "recipe.json", data)
    return Recipe(name, recipes=root)


def build_cases(builder, recipe, out):
    builder.translate(recipe, out=out)
    return output_for(recipe, out)


def public(builder, native=True):
    eligible = [n for n in range(1, 221) if n not in EXCLUDED]
    files = {n: f"tests/single-exec/{n:05d}.c" for n in eligible}
    spec = dict(package="ctest", source=PIN, files=list(files.values()) +
                [f + ".expected" for f in files.values()],
                units=[dict(path=path, name=f"c{i}", isolate=True) for i, path in files.items()],
                runtime=["core", "text", "capture", "math", "control"],
                exports=[f"unit_c{n}_main" for n in eligible])
    (STATE / "exports").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STATE / "exports", prefix="public ") as tmp:
        root = Path(tmp)
        recipe = temporary_recipe(root, "ctest", spec)
        src = recipe.stage(root / "pristine", translated=False)
        pkg = build_cases(builder, recipe, root.name + "/package")
        lines, expected = [], []
        for n, path in files.items():
            unit = f"unit_c{n}"
            code = (pkg / f"generated/code_{unit}.blood").read_text()
            signature = next(line for line in code.splitlines() if f".Cx.{unit}_main(" in line)
            suffix = "?" if " fails " in signature else ""
            lines.append(f'            {n} => vm.{unit}_main(){suffix}')
            expected.append((src / (path + ".expected")).read_bytes())
        (pkg / "exercise.blood").write_text("""namespace ctest
pub fn execute(n: u32) -> Vec<u8> fails { ctest.mem.Thrown } {
    provide { ctest.code.call.All } {
        let vm = machine()
        let status = match n {
""" + "\n".join(lines) + """
            _ => -1
        }
        if vm.fault || vm.sp != ctest.mem.STACK_LO { fail ctest.mem.Thrown {} }
        let out = std.bytes.Bytes.new()
        out.push_u32_le(status.to_u32())
        out.push_bytes(vm.captured())
        out.into_vec()
    }
}
""")
        replies = Driver("ctest", pkg)((0, n, b"") for n in eligible)
        mismatches = []
        for n, want, got in zip(eligible, expected, replies):
            if got != bytes(4) + want:
                mismatches.append((n, got[:100], want[:100]))
        if mismatches:
            save_json(BUILD / "public-failures.json", [n for n, _, _ in mismatches])
            raise Problem(f"{len(mismatches)} public mismatches (id, exit + stdout, published stdout) {mismatches[:10]}")
        if not native:
            return dict(expected_only=len(eligible))
        for n, want in zip(eligible, expected):
            binary = root / "reference"
            run([*SANITIZED, src / files[n], "-o", binary], cwd=root)
            actual = run([binary], cwd=root, timeout=10)
            compare("public-native", n, files[n], want, actual)
    return dict(pin=PIN, total=220, passed=len(eligible), failed=0, excluded=EXCLUDED,
                checks="published output + zero exit, sanitized native, translated Blood")


def generated(builder, indices=None):
    from programs import SEED, SALTS, make_units
    import collections
    import hashlib
    import shutil
    indices = list(range(2048) if indices is None else indices)
    require(indices and min(indices) >= 0 and len(set(indices)) == len(indices), "expected unique nonnegative program IDs")
    (STATE / "exports").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STATE / "exports", prefix="generated ") as tmp:
        root = Path(tmp)
        src = root / "ctestgen/src"
        shutil.copytree(ROOT / "tests/generate", src)
        labels, bodies = make_units(src, indices)
        require(len(set(bodies.values())) == len(indices), "duplicate generated program body")
        files = sorted(f.name for f in src.glob("*.c"))
        spec = dict(package="ctestgen", files=["*.h", "*.c"],
                    units=[dict(path=f) for f in files], exports=["run_all"],
                    runtime=["core", "text", "sort", "control"])
        recipe = temporary_recipe(root, "ctestgen", spec)
        native_main = root / "native.c"
        native_main.write_text('#include "common.h"\n#include <stdio.h>\nint main(void){\n'
                               f'    U out[{len(indices)}]={{0}};\n' +
                               ''.join(f'    run_all(out,{v}u); if (fwrite(out,sizeof out,1,stdout)!=1) return 1;\n'
                                       for v in SALTS) + '    return 0;\n}\n')
        reference = root / "reference"
        inputs = ["-I", src, native_main, *[src / f for f in files], "-o", reference]
        run([*SANITIZED, *inputs], cwd=root)
        sanitized = run([reference], cwd=root)
        run(["clang", "-std=gnu11", "-O3", "-ffp-contract=off", *inputs], cwd=root)
        expected = run([reference], cwd=root)
        require(len(expected) == len(indices) * len(SALTS) * 4, "wrong native result length")
        compare("native-optimization", SEED, indices, sanitized, expected)
        pkg = build_cases(builder, recipe, root.name + "/package")
        code = (pkg / "generated/code_unit_entry.blood").read_text()
        signature = next(line for line in code.splitlines() if ".Cx.run_all(" in line)
        suffix = "?" if " fails " in signature else ""
        (pkg / "exercise.blood").write_text("""namespace ctestgen
pub fn execute(salt: u32) -> Vec<u8> fails { ctestgen.mem.Thrown } {
    provide { ctestgen.code.call.All } {
        let vm = machine()
        let buf = vm.calloc(COUNT, 4)
        if buf == 0 { fail ctestgen.mem.Thrown {} }
        defer vm.free(buf)
        vm.run_all(buf, salt)SUFFIX
        if vm.fault || vm.sp != ctestgen.mem.STACK_LO { fail ctestgen.mem.Thrown {} }
        vm.m[buf.to_u64()..buf.to_u64() + COUNT*4].to_vec()
    }
}
""".replace("COUNT", str(len(indices))).replace("SUFFIX", suffix))
        results = Driver("ctestgen", pkg)((0, salt, b'') for salt in SALTS)
        size = len(indices) * 4
        mismatches = []
        for v, (salt, got) in enumerate(zip(SALTS, results)):
            require(got is not None and len(got)==size, "wrong generated result length")
            for j, index in enumerate(indices):
                want = struct.unpack_from("<I", expected, v*size+j*4)[0]
                actual = struct.unpack_from("<I", got, j*4)[0]
                if want != actual:
                    mismatches.append(dict(program=index, family=labels[index], seed=SEED+index,
                                           salt=salt, expected=want, actual=actual))
        if mismatches:
            dest = BUILD / "failures" / "generated"
            dest.mkdir(parents=True, exist_ok=True)
            save_json(dest / "cases.json", mismatches)
            for n in set(m["program"] for m in mismatches):
                repro = dest / str(n)
                shutil.copytree(ROOT / "tests/generate", repro, dirs_exist_ok=True)
                make_units(repro, [n])
                (repro / "native.c").write_text(native_main.read_text().replace(f"out[{len(indices)}]", "out[1]"))
            raise Problem(f"{len(mismatches)} generated mismatches: {mismatches[:4]}, reproducers in {dest}")
        return dict(seed=SEED, salts=SALTS, passed=len(indices), failed=0, skipped=0,
                    comparisons=len(indices)*len(SALTS), families=dict(collections.Counter(labels.values())),
                    native_flags=["-O1 with UBSan", "-O3", "-ffp-contract=off"],
                    result_sha256=hashlib.sha256(expected).hexdigest(),
                    source_sha256=hashlib.sha256("".join(bodies.values()).encode()).hexdigest())


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Replay generated program IDs, or all 2,048 by default.")
    parser.add_argument("ids", type=int, nargs="*")
    ids = parser.parse_args().ids
    with exclusive():
        print(json.dumps(generated(Builder(), ids or None), indent=2))

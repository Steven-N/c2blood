"""Defined-behaviour native comparisons using the production builder and Blood-only harness."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import tarfile
import tempfile

from build import Builder, output_for, exclusive, scratch_export
from common import BUILD, ROOT, Problem, checked, run, save_json, sha
from harness import Driver, compare
from inputs import Recipe, Source, obj, require

PIN = "ctests-5c7275656d751de0e68b2d340a95b5681858ed07"
LEDGER = ROOT / "tests" / "corpus_ledger.json"
SANITIZED = ["clang", "-std=gnu11", "-fsigned-char", "-O1", "-ffp-contract=off", "-Werror=unsequenced",
             "-Werror=uninitialized", "-Werror=format", "-fsanitize=undefined,float-cast-overflow",
             "-fno-sanitize-recover=all"]

# Fixed §5.3 corpus admission reason codes
REASON_CODES = (
    "E_HOST_ONLY",
    "E_UNSUPPORTED_LANG",
    "E_UNSUPPORTED_LIBC",
    "E_UB_OR_ENV",
    "E_MULTI_TU",
    "E_DUPLICATE",
    "E_FIXTURE",
    "E_DRIVER",
)
VALID_STATUSES = ("admitted", "excluded", "skipped")

# Non-shrinking baseline admitted counts; only intentional upgrades may raise these floors.
BASELINE_ADMITTED_MIN = {
    "ctests": 201,
    "standalone": 20,
    "generate": 2,
}

# Eligibility review of the entire pinned single-exec collection. No source rewrites.
EXCLUDED_REASONS = {
    25: ("E_UB_OR_ENV", "strlen declared with incompatible return and argument types"),
    32: ("E_UB_OR_ENV", "last post-decrement forms a pointer before the first element"),
    95: ("E_UNSUPPORTED_LANG", "converts a function pointer to void *, outside portable C"),
    103: ("E_UB_OR_ENV", "dereferences void * storage through an incompatible int **"),
    141: ("E_UB_OR_ENV", "token pasting example evaluates two uninitialized locals"),
    144: ("E_UB_OR_ENV", "reads uninitialized condition and drops pointer qualifiers"),
    178: ("E_UB_OR_ENV", "printf %d receives size_t"),
    179: ("E_UB_OR_ENV", "printf %d receives strlen result of type size_t"),
    184: ("E_UB_OR_ENV", "printf %d receives size_t"),
    187: ("E_HOST_ONLY", "requires a host file, excluded from the in-memory runtime"),
    189: ("E_UNSUPPORTED_LIBC", "requires FILE, stdout and an indirect fprintf call"),
    200: ("E_UB_OR_ENV", "left shifts negative signed values"),
    204: ("E_HOST_ONLY", "arm64 calling-convention exercise passes active long double values and aggregates as varargs"),
    210: ("E_UNSUPPORTED_LANG", "explicit stdcall is ignored by the target"),
    213: ("E_UB_OR_ENV", "passes unsigned long to printf %ld"),
    214: ("E_UB_OR_ENV", "fabricates host pointer values from integers and lacks a non-void return"),
    215: ("E_UB_OR_ENV", "passes unsigned long to printf %ld"),
    216: ("E_UNSUPPORTED_LANG", "relies on zero-size struct extensions and target layout"),
    217: ("E_UB_OR_ENV", "stores through an unsigned * alias into a char array without guaranteed alignment"),
}
EXCLUDED = {num: note for num, (_, note) in EXCLUDED_REASONS.items()}

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SINGLE_EXEC_C = re.compile(r"^tests/single-exec/(\d{5})\.c$")


def _safe_rel_posix(raw, label):
    require(isinstance(raw, str) and bool(raw) and "\0" not in raw and "\\" not in raw,
            f"{label}: unsafe relative path {raw!r}")
    p = PurePosixPath(raw)
    require(not p.is_absolute() and bool(p.parts) and ".." not in p.parts
            and "." not in p.parts and p.as_posix() == raw,
            f"{label}: non-canonical or unsafe path {raw!r}")
    return raw


def _hash_archive_files(source):
    """Hash 100% of regular files inside a verified pinned source archive."""
    source.verify()
    prefix = source.lock["root"] + "/"
    digests = {}
    with tarfile.open(source.archive, "r:gz") as tf:
        for member in tf.getmembers():
            p = PurePosixPath(member.name)
            require(not p.is_absolute() and ".." not in p.parts and p.parts
                    and p.parts[0] == source.lock["root"],
                    f"unsafe archive member {member.name!r}")
            if member.isdir():
                continue
            require(member.isfile(), f"unsupported archive member type {member.name!r}")
            rel = member.name[len(prefix):]
            _safe_rel_posix(rel, f"{source.source} member")
            require(rel not in digests, f"duplicate archive member {rel!r}")
            with tf.extractfile(member) as fh:
                digests[rel] = hashlib.sha256(fh.read()).hexdigest()
    return digests


def _hash_local_files(root_dir):
    """Hash 100% of regular files under a local corpus directory, rejecting symlinks."""
    require(root_dir.is_dir() and not root_dir.is_symlink(), f"missing corpus directory {root_dir}")
    digests = {}
    for item in sorted(root_dir.rglob("*")):
        require(not item.is_symlink(), f"unsafe symlink in conformance corpus: {item}")
        if item.is_dir():
            continue
        require(item.is_file(), f"non-regular file in conformance corpus: {item}")
        rel = item.relative_to(root_dir).as_posix()
        digests[rel] = sha(item)
    return digests


def check_ledger(ledger_path=LEDGER, *, require_archives=False, root=ROOT):
    """Verify 100% file coverage, SHA-256 parity, zero silent skips, and non-shrinking baselines."""
    ledger_file = Path(ledger_path)
    require(ledger_file.is_file() and not ledger_file.is_symlink(),
            f"missing conformance corpus ledger {ledger_file}")
    data = obj(ledger_file)
    require(isinstance(data, dict), "corpus_ledger.json must be a JSON object")
    expected_top = {"schema", "reason_codes", "baseline", "corpora", "notes"}
    require(set(data) <= expected_top and {"schema", "reason_codes", "baseline", "corpora"} <= set(data),
            f"corpus_ledger.json has unexpected or missing top-level keys: {sorted(data)}")
    require(type(data["schema"]) is int and data["schema"] == 1,
            f"unsupported corpus ledger schema {data['schema']!r}")
    require(data["reason_codes"] == list(REASON_CODES),
            f"corpus ledger reason_codes drifted from canonical list {list(REASON_CODES)}")

    baseline = data["baseline"]
    require(isinstance(baseline, dict) and set(baseline) == {"total_admitted_min", "per_corpus_admitted_min"},
            "corpus_ledger.json baseline must have exact keys total_admitted_min and per_corpus_admitted_min")
    per_min = baseline["per_corpus_admitted_min"]
    require(type(baseline["total_admitted_min"]) is int and isinstance(per_min, dict),
            "invalid baseline types in corpus_ledger.json")

    corpora = data["corpora"]
    require(isinstance(corpora, dict) and bool(corpora), "corpus_ledger.json corpora must be nonempty")
    for req_corpus, floor in BASELINE_ADMITTED_MIN.items():
        require(req_corpus in corpora, f"corpus_ledger.json missing mandatory baseline corpus {req_corpus!r}")
        require(req_corpus in per_min and type(per_min[req_corpus]) is int,
                f"corpus_ledger.json missing baseline floor for {req_corpus!r}")
        require(per_min[req_corpus] >= floor,
                f"baseline shrinkage rejected for {req_corpus}: ledger min {per_min[req_corpus]} < floor {floor}")

    summary = {}
    admitted_paths = {}
    total_files = 0
    total_admitted = 0
    total_excluded = 0
    total_skipped = 0

    for cname, cspec in sorted(corpora.items()):
        require(isinstance(cspec, dict), f"corpus {cname!r} must be an object")
        kind = cspec.get("kind")
        require(kind in ("archive", "local"), f"corpus {cname!r}: invalid kind {kind!r}")
        entries = cspec.get("entries")
        require(isinstance(entries, list) and bool(entries), f"corpus {cname!r}: entries must be a nonempty list")

        seen_paths = {}
        admitted = []
        excluded = []
        skipped = []
        for idx, entry in enumerate(entries):
            label = f"{cname}.entries[{idx}]"
            require(isinstance(entry, dict) and set(entry) == {"path", "sha256", "status", "reason_code", "note"},
                    f"{label}: entry must have exact keys path, sha256, status, reason_code, note")
            rel = _safe_rel_posix(entry["path"], label)
            require(rel not in seen_paths, f"{label}: duplicate ledger entry {rel!r}")
            digest = entry["sha256"]
            require(isinstance(digest, str) and bool(_HEX64.match(digest)),
                    f"{label}: invalid sha256 {digest!r}")
            status = entry["status"]
            require(status in VALID_STATUSES, f"{label}: invalid status {status!r}")
            rc = entry["reason_code"]
            note = entry["note"]
            require(isinstance(note, str) and bool(note.strip()), f"{label}: note must be a nonempty string")
            if status == "admitted":
                require(rc is None, f"{label}: admitted entry must have reason_code=null, got {rc!r}")
                admitted.append(rel)
            else:
                require(rc in REASON_CODES, f"{label}: {status} entry requires valid reason_code, got {rc!r}")
                if status == "excluded":
                    excluded.append((rel, rc, note))
                else:
                    skipped.append((rel, rc, note))
            seen_paths[rel] = digest

        archive_verified = None
        if kind == "local":
            allowed_keys = {"kind", "root", "description", "entries"}
            require(set(cspec) <= allowed_keys and "root" in cspec,
                    f"corpus {cname!r}: invalid local corpus keys")
            rel_root = _safe_rel_posix(cspec["root"], f"corpus {cname}.root")
            actual_hashes = _hash_local_files(checked(root, rel_root) if root == ROOT else (Path(root) / rel_root))
            missing_in_ledger = sorted(set(actual_hashes) - set(seen_paths))
            extra_in_ledger = sorted(set(seen_paths) - set(actual_hashes))
            require(not missing_in_ledger,
                    f"corpus {cname!r}: uncovered files missing from ledger: {missing_in_ledger[:10]}")
            require(not extra_in_ledger,
                    f"corpus {cname!r}: stale ledger entries not on disk: {extra_in_ledger[:10]}")
            for rel, expected_sha in seen_paths.items():
                require(actual_hashes[rel] == expected_sha,
                        f"corpus {cname!r}: SHA-256 mismatch for {rel}: ledger={expected_sha}, disk={actual_hashes[rel]}")
        else:
            allowed_keys = {"kind", "source_pin", "archive_sha256", "description", "entries"}
            require(set(cspec) <= allowed_keys and {"source_pin", "archive_sha256"} <= set(cspec),
                    f"corpus {cname!r}: invalid archive corpus keys")
            source = Source(cspec["source_pin"])
            require(cspec["archive_sha256"] == source.lock["sha256"],
                    f"corpus {cname!r}: ledger archive_sha256 differs from sources.lock.json")
            if source.archive.is_file() or require_archives:
                actual_hashes = _hash_archive_files(source)
                missing_in_ledger = sorted(set(actual_hashes) - set(seen_paths))
                extra_in_ledger = sorted(set(seen_paths) - set(actual_hashes))
                require(not missing_in_ledger,
                        f"corpus {cname!r}: archive files missing from ledger: {missing_in_ledger[:10]}")
                require(not extra_in_ledger,
                        f"corpus {cname!r}: ledger entries missing from archive: {extra_in_ledger[:10]}")
                for rel, expected_sha in seen_paths.items():
                    require(actual_hashes[rel] == expected_sha,
                            f"corpus {cname!r}: SHA-256 mismatch for {rel}: ledger={expected_sha}, archive={actual_hashes[rel]}")
                archive_verified = True
            else:
                archive_verified = False

        # Non-shrinking baseline enforcement per corpus
        cmin = max(per_min.get(cname, 0), BASELINE_ADMITTED_MIN.get(cname, 0))
        require(len(admitted) >= cmin,
                f"corpus {cname!r}: admitted count {len(admitted)} shrank below baseline {cmin}")

        # Zero silent skips of admitted entries for wired corpora
        if cname == "ctests":
            admitted_ids = sorted(
                int(m.group(1)) for rel in admitted if (m := _SINGLE_EXEC_C.match(rel))
            )
            require(len(admitted_ids) == len(admitted),
                    "ctests ledger admitted a non-single-exec .c entry unexpectedly")
            expected_ids = [n for n in range(1, 221) if n not in EXCLUDED]
            require(admitted_ids == expected_ids,
                    f"ctests admitted set diverged from conformance runner (missing={sorted(set(admitted_ids) - set(expected_ids))[:10]}, extra={sorted(set(expected_ids) - set(admitted_ids))[:10]})")
            for rel, rc, _ in excluded:
                m = _SINGLE_EXEC_C.match(rel)
                if m:
                    num = int(m.group(1))
                    require(num in EXCLUDED_REASONS and EXCLUDED_REASONS[num][0] == rc,
                            f"ctests excluded test {num} reason_code {rc!r} disagrees with conformance runner")
        elif cname == "standalone":
            recipe_data = obj(Path(root) / "recipes/standalone/recipe.json")
            unit_paths = {u["path"] for u in recipe_data["units"]}
            silently_skipped = sorted(set(admitted) - unit_paths)
            require(not silently_skipped,
                    f"standalone admitted fixtures silently skipped in recipe.json: {silently_skipped}")

        total_files += len(seen_paths)
        total_admitted += len(admitted)
        total_excluded += len(excluded)
        total_skipped += len(skipped)
        admitted_paths[cname] = admitted
        summary[cname] = {
            "kind": kind,
            "total": len(seen_paths),
            "admitted": len(admitted),
            "excluded": len(excluded),
            "skipped": len(skipped),
            "archive_verified": archive_verified,
        }

    total_floor = max(baseline["total_admitted_min"], sum(BASELINE_ADMITTED_MIN.values()))
    require(total_admitted >= total_floor,
            f"total admitted conformance count {total_admitted} shrank below baseline {total_floor}")

    return {
        "schema": 1,
        "ledger": str(ledger_file.relative_to(ROOT)) if ledger_file.is_relative_to(ROOT) else str(ledger_file),
        "total_files": total_files,
        "total_admitted": total_admitted,
        "total_excluded": total_excluded,
        "total_skipped": total_skipped,
        "baseline_admitted_min": total_floor,
        "corpora": summary,
        "admitted_paths": admitted_paths,
    }


def ledger_self_test():
    """Verify negative corpus-ledger enforcement catches drift, shrinkage, bad codes, and skips."""
    real = check_ledger(require_archives=False)
    checks = 1
    base_data = json.loads(LEDGER.read_text(encoding="utf-8"))

    def expect_fail(mutated, needle):
        nonlocal checks
        with tempfile.TemporaryDirectory(prefix="c2blood-ledger-test-") as tmp:
            p = Path(tmp) / "corpus_ledger.json"
            p.write_text(json.dumps(mutated, indent=2) + "\n", encoding="utf-8")
            try:
                check_ledger(p, require_archives=False)
            except Problem as err:
                require(needle in str(err), f"expected {needle!r} in error, got {err}")
                checks += 1
            else:
                raise Problem(f"expected check_ledger to reject ({needle})")

    # 1. Missing file coverage in local corpus
    m1 = json.loads(json.dumps(base_data))
    m1["corpora"]["generate"]["entries"].pop()
    expect_fail(m1, "uncovered files missing from ledger")

    # 2. SHA-256 hash mismatch
    m2 = json.loads(json.dumps(base_data))
    m2["corpora"]["generate"]["entries"][0]["sha256"] = "0" * 64
    expect_fail(m2, "SHA-256 mismatch")

    # 3. Unknown reason code
    m3 = json.loads(json.dumps(base_data))
    m3["corpora"]["ctests"]["entries"][0]["status"] = "excluded"
    m3["corpora"]["ctests"]["entries"][0]["reason_code"] = "E_MADE_UP"
    expect_fail(m3, "valid reason_code")

    # 4. Baseline shrinkage (even if attacker lowers baseline JSON field!)
    m4 = json.loads(json.dumps(base_data))
    m4["baseline"]["per_corpus_admitted_min"]["standalone"] = 19
    expect_fail(m4, "baseline shrinkage rejected")

    # 5. Shrinking admitted count by marking an admitted test skipped
    m5 = json.loads(json.dumps(base_data))
    m5["corpora"]["standalone"]["entries"][0]["status"] = "skipped"
    m5["corpora"]["standalone"]["entries"][0]["reason_code"] = "E_HOST_ONLY"
    expect_fail(m5, "shrank below baseline")

    # 6. Admitted entry with non-null reason_code
    m6 = json.loads(json.dumps(base_data))
    m6["corpora"]["generate"]["entries"][0]["reason_code"] = "E_FIXTURE"
    expect_fail(m6, "reason_code=null")

    return checks, real


def temporary_recipe(root, name, data):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    save_json(folder / "recipe.json", data)
    return Recipe(name, recipes=root)


def build_cases(builder, recipe, out):
    builder.translate(recipe, out=out)
    return output_for(recipe, out)


def _find_cx_signature(pkg, unit_file, method_name):
    for rel in ("code_bind.blood", unit_file):
        p = pkg / "generated" / rel
        if not p.is_file():
            continue
        for line in p.read_text().splitlines():
            if f".Cx.{method_name}(" in line:
                return line
    raise Problem(f"missing generated signature for .Cx.{method_name} in {pkg}")


def public(builder, native=True):
    ledger = check_ledger(require_archives=True)
    admitted = ledger["admitted_paths"]["ctests"]
    eligible = sorted(int(_SINGLE_EXEC_C.match(rel).group(1)) for rel in admitted)
    files = {n: f"tests/single-exec/{n:05d}.c" for n in eligible}
    require(len(files) == len(admitted), "silent skip detected in public conformance suite")
    spec = dict(package="ctest", source=PIN, files=list(files.values()) +
                [f + ".expected" for f in files.values()],
                units=[dict(path=path, name=f"c{i}", isolate=True) for i, path in files.items()],
                runtime=["core", "text", "capture", "math", "control"],
                exports=[f"unit_c{n}_main" for n in eligible])
    with scratch_export("public") as root:
        recipe = temporary_recipe(root, "ctest", spec)
        src = recipe.stage(root / "pristine", translated=False)
        pkg = build_cases(builder, recipe, root.name + "/package")
        lines, expected = [], []
        for n, path in files.items():
            unit = f"unit_c{n}"
            signature = _find_cx_signature(pkg, f"code_{unit}.blood", f"{unit}_main")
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
        require(len(replies) == len(eligible), "silent skip: reply count differs from admitted count")
        mismatches = []
        for n, want, got in zip(eligible, expected, replies):
            if got != bytes(4) + want:
                mismatches.append((n, got[:100], want[:100]))
        if mismatches:
            save_json(BUILD / "public-failures.json", [n for n, _, _ in mismatches])
            raise Problem(f"{len(mismatches)} public mismatches (id, exit + stdout, published stdout) {mismatches[:10]}")
        if not native:
            return dict(expected_only=len(eligible))
        libm = ["-lm"] if sys.platform.startswith("linux") else []
        for n, want in zip(eligible, expected):
            binary = root / "reference"
            run([*SANITIZED, src / files[n], *libm, "-o", binary], cwd=root)
            actual = run([binary], cwd=root, timeout=10)
            compare("public-native", n, files[n], want, actual)
    return dict(pin=PIN, total=220, passed=len(eligible), failed=0, excluded=EXCLUDED,
                checks="published output + zero exit, sanitized native, translated Blood")


def generated(builder, indices=None):
    from programs import SEED, SALTS, make_units
    import collections
    import shutil
    full_suite = indices is None
    indices = list(range(2048) if full_suite else indices)
    require(indices and min(indices) >= 0 and len(set(indices)) == len(indices), "expected unique nonnegative program IDs")
    with scratch_export("generated") as root:
        if full_suite:
            check_ledger(require_archives=False)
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
        run(["clang", "-std=gnu11", "-fsigned-char", "-O3", "-ffp-contract=off", *inputs], cwd=root)
        expected = run([reference], cwd=root)
        require(len(expected) == len(indices) * len(SALTS) * 4, "wrong native result length")
        compare("native-optimization", SEED, indices, sanitized, expected)
        pkg = build_cases(builder, recipe, root.name + "/package")
        signature = _find_cx_signature(pkg, "code_unit_entry.blood", "run_all")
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
            require(got is not None and len(got) == size, "wrong generated result length")
            for j, index in enumerate(indices):
                want = struct.unpack_from("<I", expected, v * size + j * 4)[0]
                actual = struct.unpack_from("<I", got, j * 4)[0]
                if want != actual:
                    mismatches.append(dict(program=index, family=labels[index], seed=SEED + index,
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
                    comparisons=len(indices) * len(SALTS), families=dict(collections.Counter(labels.values())),
                    native_flags=["-O1 with UBSan", "-O3", "-ffp-contract=off"],
                    result_sha256=hashlib.sha256(expected).hexdigest(),
                    source_sha256=hashlib.sha256("".join(bodies.values()).encode()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Enforce conformance corpus ledger and replay generated program IDs (or all 2,048 by default)."
    )
    parser.add_argument("--check-ledger", action="store_true",
                        help="Verify tests/corpus_ledger.json coverage, hashes, reason codes, and non-shrinking baseline")
    parser.add_argument("--require-archives", action="store_true",
                        help="Fail --check-ledger if any pinned archive corpus is not yet fetched locally")
    parser.add_argument("--ledger-self-test", action="store_true",
                        help="Run negative corpus-ledger enforcement self-tests")
    parser.add_argument("ids", type=int, nargs="*")
    args = parser.parse_args()
    try:
        if args.ledger_self_test:
            count, report = ledger_self_test()
            public_report = {k: v for k, v in report.items() if k != "admitted_paths"}
            print(f"PASS conformance ledger self-test ({count} checks)")
            print(json.dumps(public_report, indent=2, sort_keys=True))
        elif args.check_ledger:
            report = check_ledger(require_archives=args.require_archives)
            public_report = {k: v for k, v in report.items() if k != "admitted_paths"}
            print(json.dumps(public_report, indent=2, sort_keys=True))
        else:
            with exclusive():
                print(json.dumps(generated(Builder(), args.ids or None), indent=2))
    except (OSError, Problem, ValueError) as error:
        parser.exit(1, f"conformance: {error}\n")

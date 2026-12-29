"""Test-only native references and a separate, Blood-only consumer process."""
import ctypes as ct
import shutil
import struct
from common import BUILD, PACKAGES, ROOT, Problem, run


def native(name, files, flags=()):
    path = BUILD / f"{name}-reference.dylib"
    run(["clang", "-std=c11", "-O3", "-fPIC", "-dynamiclib", *flags,
         *files, "-o", path])
    return ct.CDLL(str(path))


def signature(lib, symbol, result, *args):
    f = getattr(lib, symbol)
    f.argtypes, f.restype = args, result
    return f


class Driver:
    def __init__(self, name, package=None):
        # Use a fixed private workspace per driver so Blood can reuse its own store.
        work = BUILD / f"verify {name}"
        if work.exists():
            shutil.rmtree(work)
        driver = work / "verify"
        driver.mkdir(parents=True)
        (work / "workspace.blood").write_text(
            'Workspace { members: ["verify", "library"] }\n')
        shutil.copytree(package or PACKAGES / name, work / "library")
        (driver / "package.blood").write_text(
            'Package { name: "verify", entry: "verify.main", caps: [.Stdio], '
            'deps: [Dep { name: "' + name + '", source: .Path { path: "../library" }, caps: [] }] }\n')
        for src in ("main", name):
            shutil.copy(ROOT / "tests/harness" / (src + ".blood"), driver)
        self.binary = work / "probe"
        run(["blood", "build", "verify.main", "--opt", "3", "-o", self.binary], cwd=work)
        deps = run(["otool", "-L", self.binary]).decode().splitlines()[1:]
        if not deps or any(not s.strip().startswith("/usr/lib/libSystem.") for s in deps):
            raise Problem(f"unexpected consumer linkage {deps}")
        self.name = name

    def __call__(self, records):
        items = list(records)
        data = b"".join(struct.pack("<III", op, arg, len(b)) + b for op, arg, b in items)
        if len(data) > 64 * 1024 * 1024:
            raise Problem("split oversized differential batch")
        response = run([self.binary], data=data, cwd=BUILD, timeout=45)
        pos = 0
        results = []
        for _ in items:
            if pos + 4 > len(response):
                raise Problem("short differential response")
            size, = struct.unpack_from("<I", response, pos)
            pos += 4
            if size == 0xffffffff:
                results.append(None)
            else:
                results.append(response[pos:pos + size])
                pos += size
        if pos != len(response):
            raise Problem("invalid differential response length")
        return results


def compare(group, seed, given, expected, actual):
    if expected == actual:
        return
    dest = BUILD / "failures" / f"{group}-{seed}"
    dest.mkdir(parents=True, exist_ok=True)
    for k, v in (("input", given), ("expected", expected), ("actual", actual)):
        (dest / k).write_bytes(v if isinstance(v, bytes) else repr(v).encode())
    raise Problem(f"{group} mismatch at seed {seed}, saved in {dest}")

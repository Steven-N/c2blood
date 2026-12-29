"""Test-only native references and a separate, Blood-only consumer process."""
import ctypes as ct
import re
import shutil
import sys
import tempfile
import struct
from pathlib import Path
from common import BUILD, PACKAGES, ROOT, Problem, linked_libraries, run


def native(name, files, flags=()):
    # dyld/dlopen reuses a loaded image by path even if a new release replaces
    # the file during a version trial. Every oracle gets its own identity.
    with tempfile.TemporaryDirectory(dir=BUILD, prefix=f"native-{name}-") as temp:
        if sys.platform == "darwin":
            path = Path(temp) / f"{name}.dylib"
            link_flags = ["-dynamiclib"]
        elif sys.platform.startswith("linux"):
            path = Path(temp) / f"lib{name}.so"
            link_flags = ["-shared", "-lm"]
        else:
            raise Problem(f"native oracle build unsupported on {sys.platform}")
        run(["clang", "-std=c11", "-O3", "-fPIC", *flags, *files, *link_flags, "-o", path])
        return ct.CDLL(str(path))


def signature(lib, symbol, result, *args):
    f = getattr(lib, symbol)
    f.argtypes, f.restype = args, result
    return f


def check_version(header, prefix, native_text, driver):
    """Require the upstream header, loaded C and translated functions to agree."""
    source = header.read_text()
    def component(key):
        macro = f"{prefix}_VERSION_{key}"
        m = re.search(rf"(?m)^#\s*define\s+{macro}\s+([0-9]+)\b", source)
        if not m:
            raise Problem(f"version macro missing: {macro}")
        return m[1]
    release = "RELEASE" if prefix == "LZ4" else "PATCH"
    expected = ".".join(map(component, ("MAJOR", "MINOR", release)))
    guest = driver([(9, 0, b"")])[0]
    if guest != expected.encode() or native_text != guest:
        raise Problem(f"{prefix} version mismatch: header {expected}, native {native_text!r}, Blood {guest!r}")
    return expected


class Driver:
    def __init__(self, name, package=None, opt=3):
        # Use a fixed private workspace per driver so Blood can reuse its own store.
        work = BUILD / f"verify {name} opt{opt}"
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
        # This small test-only function can see the package-private machine.
        # It never becomes part of an installed package or consumer example.
        version = ROOT / "tests/harness" / (name + "_version.blood")
        if version.exists():
            shutil.copy(version, work / "library")
        self.binary = work / "probe"
        run(["blood", "build", "verify.main", "--opt", str(opt), "-o", self.binary], cwd=work)
        linked_libraries(self.binary)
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

"""Test-only native references and a separate, Blood-only consumer process."""
import ctypes as ct
import os
import re
import shutil
import sys
import tempfile
import struct
from pathlib import Path
from common import BUILD, PACKAGES, ROOT, Problem, linked_libraries, run


def ubsan_enabled(ubsan=False):
    return bool(ubsan) or os.getenv("C2BLOOD_UBSAN", "").strip().lower() in ("1", "true", "yes")


def native(name, files, flags=(), *, ubsan=False):
    # dyld/dlopen reuses a loaded image by path even if a new release replaces
    # the file during a version trial. Every oracle gets its own identity.
    use_ubsan = ubsan_enabled(ubsan)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix=f"native-{name}-") as temp:
        if sys.platform == "darwin":
            path = Path(temp) / f"{name}.dylib"
            link_flags = ["-dynamiclib"]
        elif sys.platform.startswith("linux"):
            path = Path(temp) / f"lib{name}.so"
            link_flags = ["-shared", "-lm"]
        else:
            raise Problem(f"native oracle build unsupported on {sys.platform}")
        if use_ubsan:
            # Use trapping UBSan so ctypes.CDLL loads cleanly under macOS hardened
            # runtime Python and Linux Python without LD_PRELOAD, while aborting
            # immediately on any undefined behavior. Place `flags` after sanitizer
            # flags so targeted per-library overrides take effect if needed.
            compile_flags = [
                "-O1", "-g", "-fno-omit-frame-pointer",
                "-fsanitize=undefined,float-cast-overflow",
                "-fsanitize-trap=undefined,float-cast-overflow",
                "-fno-sanitize-recover=all",
            ]
        else:
            compile_flags = ["-O3"]
        run(["clang", "-std=c11", *compile_flags, "-fPIC", *flags, *files, *link_flags, "-o", path], cwd=BUILD)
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


def _resolve_harness_main(harness_dir=None, harness_main=None):
    if harness_main is not None:
        cand = Path(harness_main)
        if not cand.is_file():
            raise Problem(f"missing Blood harness entry {cand}")
        return cand
    env_main = os.getenv("C2BLOOD_HARNESS_MAIN", "").strip()
    if env_main:
        cand = Path(env_main)
        if not cand.is_file():
            raise Problem(f"missing Blood harness entry {cand}")
        return cand
    candidates = []
    if harness_dir is not None:
        hdir = Path(harness_dir)
        candidates.extend([hdir / "main.blood", hdir / "harness_main.blood"])
    candidates.append(Path(__file__).resolve().parent / "harness_main.blood")
    candidates.append(ROOT / "tests/harness/main.blood")
    for cand in candidates:
        if cand.is_file():
            return cand
    raise Problem(f"missing Blood harness main.blood (checked {', '.join(str(c) for c in candidates)})")


def _resolve_harness_dir(name, harness_dir=None):
    if harness_dir is not None:
        d = Path(harness_dir)
        if not (d / f"{name}.blood").is_file():
            raise Problem(f"missing Blood harness driver {d / (name + '.blood')}")
        return d
    candidates = []
    recipe_dir = os.getenv("C2BLOOD_RECIPE_DIR", "").strip()
    if recipe_dir:
        candidates.append(Path(recipe_dir) / "tests" / "harness")
    candidates.append(ROOT / "tests" / "harness")
    for d in candidates:
        if (d / f"{name}.blood").is_file():
            return d
    searched = ", ".join(str(d / f"{name}.blood") for d in candidates)
    raise Problem(f"missing Blood harness driver {name}.blood (checked {searched})")


class Driver:
    def __init__(self, name, package=None, opt=3, harness_dir=None, harness_main=None,
                 caps=None, dep_caps=None):
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise Problem(f"invalid harness driver name {name!r}")
        main_src = _resolve_harness_main(harness_dir=harness_dir, harness_main=harness_main)
        hdir = _resolve_harness_dir(name, harness_dir=harness_dir)
        driver_caps = [".Stdio"] if caps is None else list(caps)
        library_caps = [] if dep_caps is None else list(dep_caps)
        # Use a fixed private workspace per driver so Blood can reuse its own store.
        work = BUILD / f"verify {name} opt{opt}"
        if work.exists():
            shutil.rmtree(work)
        driver = work / "verify"
        driver.mkdir(parents=True)
        (work / "workspace.blood").write_text(
            'Workspace { members: ["verify", "library"] }\n')
        shutil.copytree(Path(package) if package is not None else PACKAGES / name, work / "library")
        (driver / "package.blood").write_text(
            'Package { name: "verify", entry: "verify.main", caps: [' + ", ".join(driver_caps) + '], '
            'deps: [Dep { name: "' + name + '", source: .Path { path: "../library" }, caps: ['
            + ", ".join(library_caps) + '] }] }\n')
        shutil.copyfile(main_src, driver / "main.blood")
        shutil.copyfile(hdir / f"{name}.blood", driver / f"{name}.blood")
        # This small test-only function can see the package-private machine.
        # It never becomes part of an installed package or consumer example.
        version = hdir / (name + "_version.blood")
        if version.is_file():
            shutil.copyfile(version, work / "library" / (name + "_version.blood"))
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

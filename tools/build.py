"""Python test-harness adapter that delegates all package builds to the native Blood c2blood CLI."""
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter
from contextlib import contextmanager
from common import BUILD, ROOT, STATE, TOOLS, Problem, checked, run
from inputs import relative, require

VERSION = "0.1.0-rc.2"
_LOCK_DEPTH = 0


def fingerprint(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


@contextmanager
def scratch_export(label):
    """Keep transient wrappers out of the next run's candidate package."""
    base = checked(STATE, "exports")
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=label + " ", dir=base) as path:
        yield Path(path)


def output_for(recipe, out=None):
    if out is None:
        return checked(ROOT, "catalog/packages/" + recipe.package)
    root = checked(ROOT, ".local/exports")
    dest = checked(root, relative(out))
    require(all(part.lower() != "generated" for part in Path(out).parts),
            "unsafe path inside generated output")
    for parent in dest.parents:
        if parent == root:
            break
        require(not (parent / "package.blood").exists(), f"output inside a package: {dest}")
    if dest.is_dir() and any(dest.iterdir()):
        require(checked(dest, "package.blood").is_file(), f"refusing non-package export directory {dest}")
    return dest


def reject_links(root):
    for p in root.rglob("*"):
        require(not p.is_symlink() and (p.is_file() or p.is_dir()), f"unsafe package entry {p}")


def rename_exchange(old, new):
    """Exchange two complete trees atomically, including on process death."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        fn = libc.renamex_np
        fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        status = fn(os.fsencode(old), os.fsencode(new), 2)  # RENAME_SWAP
    elif hasattr(libc, "renameat2"):
        fn = libc.renameat2
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        status = fn(-100, os.fsencode(old), -100, os.fsencode(new), 2)  # AT_FDCWD, RENAME_EXCHANGE
    else:
        raise Problem("atomic directory exchange unavailable on this host")
    if status:
        raise Problem(f"atomic directory exchange failed: {os.strerror(ctypes.get_errno())}")


class Builder:
    """Delegates all translation, linking, checking, and installation to the Blood CLI."""
    def __init__(self):
        self.bin = None
        self.blood = ""
        self.clang = ""
        self.phases = {}

    def compile(self):
        if self.bin:
            return
        start = perf_counter()
        self.blood = run(["blood", "--version"]).decode().strip()
        self.clang = run(["clang", "--version"]).decode().splitlines()[0]
        cli = ROOT / "c2blood"
        run([cli, "--version"], env={"C2BLOOD_BLOOD": TOOLS["blood"], "C2BLOOD_CLANG": TOOLS["clang"]})
        self.bin = STATE / "bin" / "c2blood"
        self.phases["compiler"] = perf_counter() - start

    def translate(self, recipe, *, out=None, dest=None, analyze=False, check_only=False):
        self.compile()
        cmd = "analyze" if analyze else ("verify" if check_only else "build")
        argv = [str(self.bin)]
        if _LOCK_DEPTH > 0:
            argv.append("--no-lock")
        argv.append(cmd)
        recipes_root = ROOT / "recipes"
        try:
            rel = recipe.file.relative_to(recipes_root)
            spec = rel.parts[0] if len(rel.parts) == 2 and rel.parts[1] == "recipe.json" else str(recipe.file)
        except ValueError:
            spec = str(recipe.file)
        argv.append(spec)
        if recipe.source is not None and recipe.source != recipe.data.get("source"):
            argv.extend(["--source", recipe.source])
        if out is not None:
            argv.extend(["--out", out])
        if dest is not None:
            argv.extend(["--dest", str(dest)])
        want_phases = cmd == "build"
        if want_phases:
            argv.append("--phases")
        else:
            argv.append("--json")
        raw = run(argv, cwd=ROOT,
                  env={"C2BLOOD_BLOOD": TOOLS["blood"], "C2BLOOD_CLANG": TOOLS["clang"]},
                  timeout=600).decode().strip()
        data = json.loads(raw)
        if want_phases:
            self.blood = data.get("blood", self.blood)
            self.clang = data.get("clang", self.clang)
            for k, ms in data.get("phases", {}).items():
                self.phases[k] = ms / 1000.0
            return data["result"]
        return data


@contextmanager
def exclusive():
    global _LOCK_DEPTH
    if _LOCK_DEPTH > 0:
        _LOCK_DEPTH += 1
        try:
            yield
        finally:
            _LOCK_DEPTH -= 1
        return
    with checked(STATE, "build.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        _LOCK_DEPTH += 1
        try:
            yield
        finally:
            _LOCK_DEPTH -= 1

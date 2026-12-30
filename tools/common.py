"""Local tool execution, directory boundaries and reproducible file hashes."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "catalog" / "packages"


class Problem(Exception):
    pass


class NativeReferenceFailure(Problem):
    """Raised when an isolated native C reference probe traps (ASan/UBSan/signal/crash)."""
    classification = "native_reference_failure"

    def __init__(self, message, *, outcome=None):
        super().__init__(message)
        self.outcome = outcome


def _resolve_external_state(raw):
    if not isinstance(raw, str) or not raw or "\0" in raw or "\\" in raw:
        raise Problem(f"unsafe state path {raw!r}")
    sys_links = {"/tmp", "/var", "/etc"} if sys.platform == "darwin" else set()
    p = Path(raw)
    if p.is_absolute():
        cur = Path(p.anchor)
        parts = p.parts[1:]
    else:
        cur = Path.cwd().resolve()
        parts = p.parts
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            if str(cur) not in sys_links and cur.is_symlink():
                raise Problem(f"unsafe symlink at {cur}")
            cur = cur.parent
            continue
        cur = cur / part
        if str(cur) not in sys_links and cur.is_symlink():
            raise Problem(f"unsafe symlink at {cur}")
    return cur.resolve()


_CUSTOM_STATE = os.getenv("C2BLOOD_ORACLE_STATE", "").strip()


def checked_in(base, name):
    """Resolve a relative child inside base without traversal or following symlinks."""
    path = Path(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in str(name) or "\0" in str(name):
        raise Problem(f"unsafe path {name!r}")
    base = Path(base)
    if base.is_symlink():
        raise Problem(f"unsafe symlink at {base}")
    child = base
    for part in path.parts:
        child /= part
        if child.is_symlink():
            raise Problem(f"unsafe symlink at {child}")
    return child


def checked(base, name):
    """Resolve an existing or future child under ROOT without following symlinks."""
    try:
        parent = Path(base).relative_to(ROOT)
    except ValueError as e:
        raise Problem(f"unsafe project directory {base}") from e
    if ".." in parent.parts:
        raise Problem(f"unsafe project directory {base}")
    # Verify no symlink on the path from ROOT to base, then resolve name beneath base.
    cur = ROOT
    for part in parent.parts:
        cur /= part
        if cur.is_symlink():
            raise Problem(f"unsafe symlink at {cur}")
    return checked_in(cur, name)


def checked_state(base, name):
    """Resolve an existing or future child under STATE without following symlinks."""
    if not _CUSTOM_STATE:
        return checked(base, name)
    base_path = Path(base)
    try:
        parent = base_path.relative_to(STATE)
    except ValueError as e:
        raise Problem(f"unsafe state directory {base}") from e
    if ".." in parent.parts:
        raise Problem(f"unsafe state directory {base}")
    if STATE.is_symlink():
        raise Problem(f"unsafe symlink at {STATE}")
    cur = STATE
    for part in parent.parts:
        cur /= part
        if cur.is_symlink():
            raise Problem(f"unsafe symlink at {cur}")
    return checked_in(cur, name)


def linked_libraries(binary):
    """Verify a compiled Blood binary links only standard host runtime libraries."""
    if sys.platform == "darwin":
        libs = [s.strip().split(" (")[0] for s in run(["otool", "-L", binary]).decode().splitlines()[1:]]
        if libs != ["/usr/lib/libSystem.B.dylib"]:
            raise Problem(f"unexpected consumer linkage {libs}")
        return libs
    if sys.platform.startswith("linux"):
        libs = []
        allowed = re.compile(
            r"^(?:libc|libm|libpthread|libdl|librt|libgcc_s|libunwind|ld-linux-[^/]+|ld-musl-[^/]+|linux-vdso)\.so(?:\.[0-9]+)*$"
        )
        for line in run(["ldd", binary]).decode().splitlines():
            s = line.strip()
            if not s or "statically linked" in s:
                continue
            name = s.split()[0].rsplit("/", 1)[-1]
            if not allowed.match(name):
                raise Problem(f"unexpected consumer linkage {s}")
            libs.append(name)
        return libs
    raise Problem(f"linkage inspection unsupported on {sys.platform}")


def _init_state():
    if _CUSTOM_STATE:
        return _resolve_external_state(_CUSTOM_STATE)
    return ROOT / ".local"


def setup():
    subdirs = ("tmp", "cache", "home", "config", "data", "inputs", "build", "logs")
    if _CUSTOM_STATE:
        if STATE.is_symlink():
            raise Problem(f"unsafe symlink at {STATE}")
        STATE.mkdir(parents=True, exist_ok=True)
        for sub in subdirs:
            checked_in(STATE, sub).mkdir(parents=True, exist_ok=True)
    else:
        for sub in subdirs:
            checked(ROOT, f".local/{sub}").mkdir(parents=True, exist_ok=True)
    tmp = str(STATE / "tmp")
    tempfile.tempdir = tmp
    # Preserve explicit tool overrides only. In particular, CPATH, build flags,
    # inherited runtime paths and Blood store overrides must never affect a build.
    blood = os.getenv("C2BLOOD_BLOOD") or shutil.which("blood")
    if not blood:
        blood = str(Path.home() / ".blood/bin/blood")
    clang = os.getenv("C2BLOOD_CLANG") or shutil.which("clang") or "/usr/bin/clang"
    env = dict(HOME=str(STATE / "home"), TMPDIR=tmp + "/", TEMP=tmp, TMP=tmp,
               XDG_CACHE_HOME=str(CACHE), XDG_CONFIG_HOME=str(STATE / "config"),
               XDG_DATA_HOME=str(STATE / "data"), BLOOD_OFFLINE="1",
               BLOOD_TOOLCHAIN="local",
               CLANG_MODULE_CACHE_PATH=str(CACHE / "clang"),
               PYTHONDONTWRITEBYTECODE="1",
               LC_ALL="en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
               PATH="/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin")
    return env, {"blood": str(Path(blood).absolute()), "clang": str(Path(clang).absolute())}


try:
    STATE = _init_state()
    INPUTS = STATE / "inputs"
    BUILD = STATE / "build"
    CACHE = STATE / "cache"
    ENV, TOOLS = setup()
except (Problem, OSError) as error:
    raise SystemExit(f"c2blood: cannot initialize private workspace: {error}") from error


def run(args, *, cwd=ROOT, data=None, env=None, timeout=180, stdout=subprocess.PIPE):
    args = [str(a) for a in args]
    args[0] = TOOLS.get(args[0], args[0])
    try:
        p = subprocess.run(args, cwd=cwd, env={**ENV, **(env or {})}, input=data,
                           stdin=None if data is not None else subprocess.DEVNULL,
                           stdout=stdout, stderr=subprocess.PIPE, timeout=timeout)
    except FileNotFoundError as e:
        raise Problem(f"missing tool or input {e.filename}") from e
    except subprocess.TimeoutExpired as e:
        raise Problem(f"{Path(args[0]).name} exceeded {timeout}s") from e
    if p.returncode:
        msg = (p.stderr + (p.stdout or b"")).decode(errors="replace").strip()
        raise Problem(f"{' '.join(args)} exited {p.returncode}\n{msg[:6000]}")
    return p.stdout or b""


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(65536), b""):
            h.update(b)
    return h.hexdigest()


def hashes(folder):
    return {p.relative_to(folder).as_posix(): sha(p)
            for p in sorted(folder.rglob("*")) if p.is_file()}


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(obj, f, indent=2, sort_keys=True, allow_nan=False)
            f.write("\n")
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

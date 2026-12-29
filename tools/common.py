"""Local tool execution, directory boundaries and reproducible file hashes."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".local"
INPUTS = STATE / "inputs"
BUILD = STATE / "build"
CACHE = STATE / "cache"
PACKAGES = ROOT / "catalog" / "packages"


class Problem(Exception):
    pass


def checked(base, name):
    """Resolve an existing or future child without following symlinks."""
    path = Path(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in str(name):
        raise Problem(f"unsafe path {name!r}")
    try:
        parent = Path(base).relative_to(ROOT)
    except ValueError as e:
        raise Problem(f"unsafe project directory {base}") from e
    if ".." in parent.parts:
        raise Problem(f"unsafe project directory {base}")
    child = ROOT
    for part in parent.parts + path.parts:
        child /= part
        if child.is_symlink():
            raise Problem(f"unsafe symlink at {child}")
    return child


def setup():
    for name in (".local/tmp", ".local/cache", ".local/home", ".local/config",
                 ".local/data", ".local/inputs", ".local/build", ".local/logs"):
        checked(ROOT, name).mkdir(parents=True, exist_ok=True)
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
               PYTHONDONTWRITEBYTECODE="1", LC_ALL="en_US.UTF-8",
               PATH="/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin")
    return env, {"blood": str(Path(blood).absolute()), "clang": str(Path(clang).absolute())}


try:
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

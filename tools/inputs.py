"""Declarative input staging. Translation never fetches, edits or runs upstream tools."""
import fnmatch
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit
from common import INPUTS, ROOT, Problem, checked, checked_in, checked_state, run, sha

LOCK = ROOT / "sources.lock.json"
SYSTEM_LINKS = {"/tmp", "/var", "/etc"} if sys.platform == "darwin" else set()
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
NAME = r"[a-z][a-z0-9_]*"
SOURCE = r"[A-Za-z0-9][A-Za-z0-9._-]*"
FLAGS = {"-std=c99", "-std=c11", "-std=c17", "-std=gnu99", "-std=gnu11",
         "-std=gnu17", "-fwrapv", "-fno-strict-aliasing", "-fno-math-errno",
         "-Wno-deprecated-declarations", "-Wno-unknown-pragmas"}
MODULES = {"core": ["alloc", "bytes", "calls", "cx", "errno", "marshal", "ops", "world"],
           "text": ["strings", "ctype", "format", "number", "real_text"],
           "scan": ["scan"], "math": ["math"], "sort": ["sort"], "control": ["control"],
           "capture": ["capture"], "stdio": ["stdio"], "time": ["time"], "wchar": ["wchar"],
           "st_pthread": ["st_pthread"],
           "os_clock": ["os_clock"], "os_random": ["os_random"], "os_env": ["os_env"],
           "os_fs": ["os_fd", "os_fs"], "os_net": ["os_fd", "os_net"],
           "os_stdio": ["os_fd", "os_fs", "os_stdio"]}


def require(ok, message):
    if not ok:
        raise Problem(message)


def obj(path):
    def unique(pairs):
        d = {}
        for name, value in pairs:
            require(name not in d, f"{path}: duplicate key {name!r}")
            d[name] = value
        return d
    try:
        return json.loads(path.read_text(), object_pairs_hook=unique)
    except json.JSONDecodeError as e:
        raise Problem(f"{path}: invalid JSON: {e}") from e


def pins(lock_file=None):
    if lock_file is not None:
        target = lock_file
    elif (ROOT / LOCK.name).exists():
        target = checked(ROOT, LOCK.name)
    else:
        cwd_lock = external_path("sources.lock.json")
        require(cwd_lock.is_file() and not cwd_lock.is_symlink(),
                "missing sources.lock.json (place sources.lock.json beside the recipe or in the current directory)")
        target = cwd_lock
    result = obj(target)
    require(isinstance(result, dict) and result, f"{target.name} must be a nonempty object")
    return result


def external_path(raw):
    """Resolve an external user-supplied path without traversing symlinks."""
    require(isinstance(raw, str) and raw and "\0" not in raw and "\\" not in raw,
            f"unsafe path {raw!r}")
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
            if str(cur) not in SYSTEM_LINKS and cur.is_symlink():
                raise Problem(f"unsafe symlink at {cur}")
            cur = cur.parent
            continue
        cur = cur / part
        if str(cur) not in SYSTEM_LINKS and cur.is_symlink():
            raise Problem(f"unsafe symlink at {cur}")
    return cur.resolve()


def fields(node, keys, label):
    require(isinstance(node, dict), f"expected object for {label}")
    bad = set(node) - set(keys.split())
    require(not bad, f"{label}: unknown keys {sorted(bad)}")


def ident(val, regex=IDENT):
    require(isinstance(val, str) and re.fullmatch(regex, val), f"invalid identifier {val!r}")
    return val


def relative(s, glob=False):
    valid = r"[a-zA-Z0-9_./+ *-]+" if glob else r"[a-zA-Z0-9_./+ -]+"
    require(isinstance(s, str) and re.fullmatch(valid, s) and
            all(piece not in ("", ".", "..") and not piece.startswith("-")
                for piece in s.split("/")), f"unsafe path {s!r}")
    return s


def array(node, key, mandatory=False):
    v = node.get(key, [])
    require(isinstance(v, list) and (v or not mandatory), f"{key} must be a list" +
            (" with at least one item" if mandatory else ""))
    return v


def options(group):
    flags = array(group, "flags")
    for flag in flags:
        require(isinstance(flag, str) and flag in FLAGS, f"unsupported compiler flag {flag!r}")
    inc = ["-I" + relative(p) for p in array(group, "includes")]
    defs = group.get("defines", {})
    require(isinstance(defs, dict), "defines must be an object")
    values = []
    for k, v in sorted(defs.items()):
        ident(k)
        require(type(v) in (int, str) and re.fullmatch(r'[a-zA-Z0-9_()+ .*/"-]*', str(v)),
                f"invalid value for define {k}")
        values.append(f"-D{k}={v}")
    return flags + inc + values


class Source:
    """A locked tar archive. Fetch and verification are independent of compilation."""
    def __init__(self, source, *, lock_file=None):
        self.source = source
        self.lock_file = lock_file
        self.lock = None
        if self.source is not None:
            ident(self.source, SOURCE)
            self.lock = pins(lock_file).get(self.source)
            require(self.lock, f"unknown source pin {self.source}")
            fields(self.lock, "url root sha256 verification", self.source)
            ident(self.lock.get("root"), SOURCE)
            require(isinstance(self.lock.get("verification"), str) and self.lock["verification"],
                    f"missing verification note for {self.source}")
            require(isinstance(self.lock.get("sha256"), str) and
                    re.fullmatch("[a-f0-9]{64}", self.lock["sha256"]), "invalid SHA-256")
            url = self.lock.get("url")
            require(isinstance(url, str) and url and url.isascii() and
                    not re.search(r"[\x00-\x20\x7f]", url), "invalid source URL")
            parsed = urlsplit(url)
            require(parsed.scheme == "https" and parsed.hostname and parsed.username is None
                    and parsed.password is None, "require HTTPS URL without credentials")
            self.archive = checked_state(INPUTS, self.source + ".tar.gz")

    def verify(self):
        if not self.lock:
            return
        require(self.archive.is_file(), f"input missing: {self.archive.name}. Run ./c2blood fetch --all")
        require(sha(self.archive) == self.lock["sha256"], f"SHA-256 mismatch for {self.archive.name}")

    def fetch(self):
        if not self.lock:
            return
        if not self.archive.exists():
            with tempfile.TemporaryDirectory(dir=INPUTS) as tmp:
                part = Path(tmp) / "archive"
                run(["curl", "--disable", "--fail", "--silent", "--show-error",
                     "--location", "--proto", "=https", "--proto-redir", "=https",
                     "--retry", "2", "--max-time", "90", "--max-filesize", "67108864",
                     "-o", part, self.lock["url"]], timeout=300)
                require(sha(part) == self.lock["sha256"], f"SHA-256 mismatch for {self.source}")
                os.replace(part, self.archive)
        self.verify()


class Recipe(Source):
    def __init__(self, key, source=None, manifest_path=None, *, recipes=ROOT / "recipes", path=None):
        if manifest_path is not None:
            require(path is None, "cannot specify both manifest_path and path")
            path = external_path(str(manifest_path))
        self.external = path is not None
        if path is not None:
            target = Path(path)
            if target.is_dir():
                self.path = target
                self.file = checked_in(self.path, "recipe.json")
            else:
                require(target.suffix == ".json", f"expected recipe directory or .json file: {target}")
                self.path = target.parent
                self.file = checked_in(self.path, target.name)
            require(self.file.is_file(), f"missing recipe manifest {self.file}")
            local_lock = self.path / "sources.lock.json"
            lock_file = checked_in(self.path, "sources.lock.json") if local_lock.exists() else None
            label = str(self.file)
        else:
            self.path = checked(recipes, ident(key, NAME))
            self.file = checked(self.path, "recipe.json")
            require(self.file.is_file(), f"unknown recipe {key} (expected recipes/{key}/recipe.json)")
            lock_file = None
            label = key
        m = self.data = obj(self.file)
        fields(m, "package namespace source files units includes defines flags exports runtime "
               "patches notices extra support layouts oracle single_threaded_atomics compact_memory "
               "prune_unexported step_budget debug_safety", label)
        require(type(m.get("single_threaded_atomics", False)) is bool,
                "single_threaded_atomics must be boolean")
        require(type(m.get("compact_memory", False)) is bool,
                "compact_memory must be boolean")
        require(type(m.get("prune_unexported", False)) is bool,
                "prune_unexported must be boolean")
        require(type(m.get("step_budget", False)) is bool,
                "step_budget must be boolean")
        require(type(m.get("debug_safety", False)) is bool,
                "debug_safety must be boolean")
        self.single_threaded_atomics = m.get("single_threaded_atomics", False)
        self.compact_memory = m.get("compact_memory", False)
        self.prune_unexported = m.get("prune_unexported", False)
        self.step_budget = m.get("step_budget", False)
        self.debug_safety = m.get("debug_safety", False)
        self.oracle = None
        if "oracle" in m:
            raw_oracle = m["oracle"]
            require(isinstance(raw_oracle, str), "oracle must be a relative .py path")
            rel_oracle = relative(raw_oracle)
            require(Path(rel_oracle).suffix == ".py", f"oracle must be a .py file: {rel_oracle}")
            oracle_path = checked_in(self.path, rel_oracle)
            require(oracle_path.is_file() and not oracle_path.is_symlink(),
                    f"missing oracle script {rel_oracle}")
            self.oracle = rel_oracle
        self.package = ident(m.get("package"), NAME)
        self.namespace = ident(m.get("namespace", self.package), NAME)
        if "source" in m:
            ident(m["source"], SOURCE)
        super().__init__(source if source is not None else m.get("source"), lock_file=lock_file)
        for file in array(m, "files", True):
            relative(file, glob=True)
        for k in ("notices", "extra", "support", "patches", "layouts"):
            for file in array(m, k):
                relative(file)
        self.units = []
        names = set()
        for unit in array(m, "units", True):
            fields(unit, "name path flags includes defines isolate", "unit")
            path = relative(unit.get("path"))
            name = ident(unit.get("name", Path(path).stem), IDENT)
            require(type(unit.get("isolate", False)) is bool, "isolate must be boolean")
            require(name.lower() not in names, f"duplicate unit {name}")
            names.add(name.lower())
            self.units.append(("unit_" + name, path, options(m) + options(unit),
                               unit.get("isolate", False)))
        for symbol in array(m, "exports", True):
            ident(symbol)
        self.modules = array(m, "runtime", True)
        require("core" in self.modules, "runtime must include core")
        for module in self.modules:
            require(isinstance(module, str) and module in MODULES, f"unknown runtime {module!r}")
        require(not ("capture" in self.modules and "stdio" in self.modules),
                "runtime cannot include both capture and stdio")
        require(not ("capture" in self.modules and "os_stdio" in self.modules),
                "runtime cannot include both capture and os_stdio")
        require(not ("stdio" in self.modules and "os_stdio" in self.modules),
                "runtime cannot include both stdio and os_stdio")
        require(not ("time" in self.modules and "os_clock" in self.modules),
                "runtime cannot include both time and os_clock")
        require("stdio" not in self.modules or "text" in self.modules,
                "runtime module stdio requires text")
        require("os_stdio" not in self.modules or "text" in self.modules,
                "runtime module os_stdio requires text")

    def stage(self, dest, *, translated):
        """Copy a closed set of regular files. An oracle never sees patches or overlays."""
        self.verify()
        dest.mkdir(parents=True)
        pats = self.data["files"]
        seen = set()

        def wanted(name):
            found = [p for p in pats if fnmatch.fnmatchcase(name, p)]
            seen.update(found)
            return bool(found)

        if self.lock:
            total = 0
            with tarfile.open(self.archive, "r:gz") as tf:
                for member in tf:
                    p = PurePosixPath(member.name)
                    require(not p.is_absolute() and ".." not in p.parts and p.parts
                            and p.parts[0] == self.lock["root"], f"unsafe archive path {member.name}")
                    name = "/".join(p.parts[1:])
                    if member.isdir() or not wanted(name):
                        continue
                    total += member.size
                    require(member.isfile() and total <= 64 * 1024 * 1024, f"unsafe archive member {name}")
                    f = checked_in(dest, relative(name))
                    f.parent.mkdir(parents=True, exist_ok=True)
                    with f.open("xb") as out, tf.extractfile(member) as inp:
                        shutil.copyfileobj(inp, out)
        else:
            src = checked_in(self.path, "src")
            for f in sorted(src.rglob("*")):
                require(not f.is_symlink(), f"unsafe symlink at {f}")
                if f.is_dir():
                    continue
                name = f.relative_to(src).as_posix()
                if wanted(name):
                    self.copy(src, name, dest)
        require(seen == set(pats), f"missing source files {sorted(set(pats)-seen)}")
        if translated:
            for name in self.data.get("extra", []):
                self.copy(checked_in(self.path, "src"), name, dest)
            for patch in self.data.get("patches", []):
                edits = obj(checked_in(self.path, patch))
                require(isinstance(edits, list) and edits, f"empty patch {patch}")
                for edit in edits:
                    fields(edit, "file before after reason", "patch")
                    require(all(isinstance(edit.get(key), str) for key in ("file", "before", "after", "reason")),
                            f"{patch}: file, before, after and reason must be strings")
                    f = checked_in(dest, relative(edit["file"]))
                    before = edit["before"].encode()
                    after = edit["after"].encode()
                    raw = f.read_bytes()
                    require(edit["reason"].strip() and before and before != after and
                            0 <= raw.find(before) == raw.rfind(before),
                            f"{patch}: expected a reason and one exact match in {f.name}")
                    f.write_bytes(raw.replace(before, after, 1))
        return dest

    @staticmethod
    def copy(src, name, dest):
        f = checked_in(src, relative(name))
        out = checked_in(dest, name)
        require(f.is_file() and not out.exists(), f"missing or conflicting input {name}")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, out)


def load_recipe(spec, source=None):
    """Load either a catalog recipe name or an external recipe path."""
    if "/" in spec or spec.endswith(".json") or spec in (".", ".."):
        return Recipe(spec, source, path=external_path(spec))
    return Recipe(spec, source)

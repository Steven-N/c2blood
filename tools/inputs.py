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
DEFINE_VALUE = r'[a-zA-Z0-9_()+ .*/"-]*'
FLAGS = {"-std=c99", "-std=c11", "-std=c17", "-std=gnu99", "-std=gnu11",
         "-std=gnu17", "-fwrapv", "-fno-strict-aliasing", "-fno-math-errno",
         "-Wno-deprecated-declarations", "-Wno-unknown-pragmas"}

SUPPORTED_SCHEMAS = (1, 2)
RECIPE_V1_KEYS = frozenset({
    "schema", "package", "namespace", "source", "files", "units", "includes", "defines",
    "flags", "exports", "runtime", "patches", "notices", "extra", "support", "layouts",
    "oracle", "single_threaded_atomics", "compact_memory", "prune_unexported",
    "step_budget", "debug_safety",
})
RECIPE_V2_KEYS = RECIPE_V1_KEYS | frozenset({
    "alloc_canary", "alloc_quarantine",
    "stack_size", "macro_ops", "include_paths", "forced_includes",
    "public_headers", "generated", "macro_recovery", "auto_layouts",
    "dl_symbols", "dl_plugins",
})
UNIT_V1_KEYS = "name path flags includes defines isolate"
UNIT_V2_KEYS = "name path flags includes defines isolate include_paths forced_includes macro_ops"

INCLUDE_PATH_KINDS = frozenset({"i", "system", "quote", "idirafter"})
FORCED_INCLUDE_KINDS = frozenset({"include", "imacros"})
GENERATED_KINDS = frozenset({"source", "header", "macro_constants"})
MACRO_RECOVERY_MODES = frozenset({"off", "explicit"})

STACK_SIZE_MIN = 65536
STACK_SIZE_MAX = 67108864
STACK_SIZE_ALIGN = 4096
STACK_SIZE_DEFAULT = 8388608
GENERATED_FILE_MAX_BYTES = 16 * 1024 * 1024
GENERATED_TOTAL_MAX_BYTES = 256 * 1024 * 1024

# Exact Blood 0.0.28 10 package capability tokens (docs/production-spec.md §3.3).
PACKAGE_CAPS = (
    ".Fs", ".Net", ".Process", ".Env", ".Stdio",
    ".Tty", ".Clock", ".Random", ".Db", ".Scheduler",
)

# Verified Blood 0.0.28 service shareability registry (§3.3).
SERVICE_REGISTRY = {
    # Shareable service allowlist (10)
    "std.sys.Clock": {"shareable": True, "cap": ".Clock"},
    "std.sys.Process": {"shareable": True, "cap": ".Process"},
    "std.sys.Dns": {"shareable": True, "cap": ".Net"},
    "std.sys.Fs": {"shareable": True, "cap": ".Fs"},
    "std.sys.Stdio": {"shareable": True, "cap": ".Stdio"},
    "std.sys.Net": {"shareable": True, "cap": ".Net"},
    "std.sys.Poll": {"shareable": True, "cap": ".Net"},
    "std.sys.Random": {"shareable": True, "cap": ".Random"},
    "std.sys.Threads": {"shareable": True, "cap": ".Scheduler"},
    "std.sys.TlsRoots": {"shareable": True, "cap": ".Net"},
    # Non-shareable services verified against Blood 0.0.28 std.sig (8)
    "std.sys.Env": {"shareable": False, "cap": ".Env"},
    "std.sys.Unix": {"shareable": False, "cap": ".Net"},
    "std.sys.Signals": {"shareable": False, "cap": None},
    "std.sys.Tty": {"shareable": False, "cap": ".Tty"},
    "std.sys.Caps": {"shareable": False, "cap": None},
    "std.sys.VolumeSwap": {"shareable": False, "cap": ".Fs"},
    "std.sys.HostTelemetry": {"shareable": False, "cap": None},
    "std.tasks.Tasks": {"shareable": False, "cap": ".Scheduler"},
}

# Single authoritative v0.2 RuntimeRegistry mirrored from compiler/src/recipe.blood (§3.3).
RUNTIME_REGISTRY = {
    "core": {
        "mode": "pure",
        "files": ["alloc", "bytes", "calls", "cx", "errno", "host_res", "marshal", "memmap", "ops", "world"],
        "requires": [],
        "conflicts": [],
        "services": [],
        "caps": [],
    },
    "text": {
        "mode": "pure",
        "files": ["strings", "ctype", "format", "number", "real_text"],
        "requires": ["core"],
        "conflicts": [],
        "services": [],
        "caps": [],
    },
    "scan": {
        "mode": "pure",
        "files": ["scan"],
        "requires": ["core", "text"],
        "conflicts": [],
        "services": [],
        "caps": [],
        "notices": ["BSD-3-Clause-UCB.txt"],
    },
    "math": {
        "mode": "pure",
        "files": ["math"],
        "requires": ["core"],
        "conflicts": [],
        "services": [],
        "caps": [],
    },
    "sort": {
        "mode": "pure",
        "files": ["sort"],
        "requires": ["core"],
        "conflicts": [],
        "services": [],
        "caps": [],
        "notices": ["BSD-3-Clause-UCB.txt"],
    },
    "control": {
        "mode": "pure",
        "files": ["control"],
        "requires": ["core"],
        "conflicts": [],
        "services": [],
        "caps": [],
    },
    "capture": {
        "mode": "pure",
        "files": ["capture"],
        "requires": ["core", "text"],
        "conflicts": ["stdio", "os_stdio"],
        "services": [],
        "caps": [],
    },
    "stdio": {
        "mode": "pure",
        "files": ["stdio"],
        "requires": ["core", "text"],
        "conflicts": ["capture", "os_stdio"],
        "services": [],
        "caps": [],
    },
    "time": {
        "mode": "pure",
        "files": ["time"],
        "requires": ["core"],
        "conflicts": ["os_clock"],
        "services": [],
        "caps": [],
    },
    "wchar": {
        "mode": "pure",
        "files": ["wchar"],
        "requires": ["core"],
        "conflicts": [],
        "services": [],
        "caps": [],
    },
    "st_pthread": {
        "mode": "pure",
        "files": ["st_pthread"],
        "requires": ["core"],
        "conflicts": [],
        "services": [],
        "caps": [],
    },
    "dl": {
        "mode": "pure",
        "files": ["dl"],
        "requires": ["core"],
        "conflicts": [],
        "services": [],
        "caps": [],
    },
    "os_clock": {
        "mode": "os",
        "files": ["os_clock"],
        "requires": ["core"],
        "conflicts": ["time"],
        "services": ["std.sys.Clock"],
        "caps": [".Clock"],
    },
    "os_random": {
        "mode": "os",
        "files": ["os_random"],
        "requires": ["core"],
        "conflicts": [],
        "services": ["std.sys.Random"],
        "caps": [".Random"],
    },
    "os_env": {
        "mode": "os",
        "files": ["os_env"],
        "requires": ["core"],
        "conflicts": [],
        "services": ["std.sys.Env"],
        "caps": [".Env"],
    },
    "os_fs": {
        "mode": "os",
        "files": ["os_fd", "os_fs"],
        "requires": ["core"],
        "conflicts": [],
        "services": ["std.sys.Fs"],
        "caps": [".Fs"],
    },
    "os_net": {
        "mode": "os",
        "files": ["os_fd", "os_net"],
        "requires": ["core"],
        "conflicts": [],
        "services": ["std.sys.Dns", "std.sys.Net", "std.sys.Poll", "std.sys.Unix"],
        "caps": [".Net"],
    },
    "os_stdio": {
        "mode": "os",
        "files": ["os_fd", "os_fs", "os_stdio"],
        "requires": ["core", "text"],
        "conflicts": ["capture", "stdio"],
        "services": ["std.sys.Fs", "std.sys.Stdio"],
        "caps": [".Fs", ".Stdio"],
    },
    "os_process": {
        "mode": "os",
        "files": ["os_process"],
        "requires": ["core"],
        "conflicts": [],
        "services": ["std.sys.Process"],
        "caps": [".Process"],
    },
    "fnmatch": {
        "mode": "pure",
        "files": [],
        "requires": ["core", "text", "wchar"],
        "requires_any_of": [],
        "conflicts": [],
        "services": [],
        "caps": [],
        "libc_units": [
            {
                "name": "c2libc_fnmatch",
                "source_asset": "1.2.6/src/regex/fnmatch.c",
                "private_dir": "1.2.6/private/fnmatch",
                "flags": [],
            },
        ],
        "notices": ["musl.txt"],
    },
    "getopt": {
        "mode": "pure",
        "files": [],
        "requires": ["core", "text", "wchar"],
        "requires_any_of": [["stdio", "os_stdio", "capture"]],
        "conflicts": [],
        "services": [],
        "caps": [],
        "libc_units": [
            {
                "name": "c2libc_getopt",
                "source_asset": "1.2.6/src/misc/getopt.c",
                "private_dir": "1.2.6/private/getopt",
                "flags": [],
            },
            {
                "name": "c2libc_getopt_long",
                "source_asset": "1.2.6/src/misc/getopt_long.c",
                "private_dir": "1.2.6/private/getopt",
                "flags": [],
            },
        ],
        "notices": ["musl.txt"],
    },
}

MODULES = {name: list(spec["files"]) for name, spec in RUNTIME_REGISTRY.items()}


def service_is_shareable(service):
    spec = SERVICE_REGISTRY.get(service)
    return bool(spec and spec["shareable"])


def services_require_calls_downgrade(services):
    return any(not service_is_shareable(svc) for svc in services)


def resolve_runtime_plan(modules):
    present = set()
    dedup = []
    for mod in modules:
        require(isinstance(mod, str) and mod in RUNTIME_REGISTRY, f"E_RECIPE: unknown runtime {mod!r}")
        if mod not in present:
            present.add(mod)
            dedup.append(mod)
    require("core" in present, "E_RECIPE: runtime must include core")
    for mod in dedup:
        spec = RUNTIME_REGISTRY[mod]
        for req in spec["requires"]:
            require(req in present, f"E_RECIPE: runtime module {mod} requires {req}")
        for group in spec.get("requires_any_of", ()):
            require(
                any(alt in present for alt in group),
                f"E_RECIPE: runtime module {mod} requires one of: {', '.join(group)}",
            )
        for conf in spec["conflicts"]:
            require(conf not in present, f"E_RECIPE: runtime cannot include both {mod} and {conf}")
    files = []
    seen_files = set()
    libc_units = []
    seen_libc = set()
    notices = set()
    services = set()
    caps = set()
    valid_caps = set(PACKAGE_CAPS)
    for mod in dedup:
        spec = RUNTIME_REGISTRY[mod]
        for stem in spec["files"]:
            if stem not in seen_files:
                seen_files.add(stem)
                files.append(stem)
        for lu in spec.get("libc_units", ()):
            if lu["name"] not in seen_libc:
                seen_libc.add(lu["name"])
                libc_units.append(dict(lu))
        notices.update(spec.get("notices", ()))
        services.update(spec["services"])
        for cap in spec["caps"]:
            require(cap in valid_caps, f"E_INTERNAL: unknown package capability token {cap!r}")
            caps.add(cap)
    stubs = []
    has_fs = "os_fs" in seen_files
    has_net = "os_net" in seen_files
    if has_fs and not has_net:
        stubs.append("os_net_stub.blood")
    if has_net and not has_fs:
        stubs.append("os_fs_stub.blood")
    if "stdio" in seen_files or "os_stdio" in seen_files or "os_process" in seen_files:
        stubs.append("popen_stub.blood")
    if "os_fd" not in seen_files:
        stubs.append("host_close_stub.blood")
    if "os_fd" in seen_files and "os_stdio" not in seen_files:
        stubs.append("os_stdio_flush_stub.blood")
    if "stdio" in seen_files and not has_fs:
        stubs.append("stdio_rename_stub.blood")
    if "control" not in seen_files:
        stubs.append("control_fini_stub.blood")
    sorted_svcs = sorted(services)
    sorted_caps = sorted(caps)
    return {
        "modules": dedup,
        "files": files,
        "stubs": stubs,
        "services": sorted_svcs,
        "caps": sorted_caps,
        "downgrade_calls": services_require_calls_downgrade(sorted_svcs),
        "libc_units": libc_units,
        "notices": sorted(notices),
    }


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
    require(isinstance(node, dict), f"E_RECIPE: expected object for {label}")
    bad = set(node) - set(keys.split())
    require(not bad, f"E_RECIPE: {label}: unknown keys {sorted(bad)}")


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


def parse_include_paths(group):
    entries = []
    for item in array(group, "include_paths"):
        fields(item, "path kind", "include_paths")
        path = relative(item.get("path"))
        kind = item.get("kind")
        require(isinstance(kind, str) and kind in INCLUDE_PATH_KINDS,
                f"E_RECIPE: invalid include_paths kind {kind!r}")
        entries.append({"path": path, "kind": kind})
    return entries


def parse_forced_includes(group):
    entries = []
    for item in array(group, "forced_includes"):
        fields(item, "path kind", "forced_includes")
        path = relative(item.get("path"))
        kind = item.get("kind")
        require(isinstance(kind, str) and kind in FORCED_INCLUDE_KINDS,
                f"E_RECIPE: invalid forced_includes kind {kind!r}")
        entries.append({"path": path, "kind": kind})
    return entries


def parse_macro_ops(group):
    require(not ("defines" in group and "macro_ops" in group),
            "E_RECIPE: cannot specify both defines and macro_ops on the same object")
    ops = []
    if "macro_ops" in group:
        for item in array(group, "macro_ops"):
            require(isinstance(item, dict), "E_RECIPE: expected object for macro_ops entry")
            op = item.get("op")
            if op == "define":
                fields(item, "op name value", "macro_ops")
                name = ident(item.get("name"))
                require("value" in item, f"E_RECIPE: macro_ops define {name} missing value")
                val = item["value"]
                require(type(val) in (int, str) and re.fullmatch(DEFINE_VALUE, str(val)),
                        f"E_RECIPE: invalid value for define {name}")
                ops.append({"op": "define", "name": name, "value": str(val)})
            elif op == "undefine":
                fields(item, "op name", "macro_ops")
                name = ident(item.get("name"))
                ops.append({"op": "undefine", "name": name})
            else:
                raise Problem(f"E_RECIPE: invalid macro_ops op {op!r} (expected 'define' or 'undefine')")
        return ops
    defs = group.get("defines", {})
    require(isinstance(defs, dict), "E_RECIPE: defines must be an object")
    for k, v in sorted(defs.items()):
        ident(k)
        require(type(v) in (int, str) and re.fullmatch(DEFINE_VALUE, str(v)),
                f"E_RECIPE: invalid value for define {k}")
        ops.append({"op": "define", "name": k, "value": str(v)})
    return ops


def parse_dl_symbols(node):
    out = []
    seen = set()
    for item in array(node, "dl_symbols"):
        require(isinstance(item, str) and re.fullmatch(IDENT, item),
                f"E_RECIPE: invalid dl_symbols identifier {item!r}")
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def parse_dl_plugins(node):
    raw = node.get("dl_plugins")
    if raw is None:
        return {}
    require(isinstance(raw, dict),
            "E_RECIPE: dl_plugins must be an object mapping plugin names to identifier lists")
    require(len(raw) <= 64, f"E_RECIPE: dl_plugins supports at most 64 plugins (got {len(raw)})")
    out = {}
    for pname in sorted(raw):
        require(
            isinstance(pname, str) and 1 <= len(pname) <= 255
            and all(0x20 <= ord(ch) < 0x7F for ch in pname),
            f"E_RECIPE: invalid dl_plugins name {pname!r}",
        )
        syms_raw = raw[pname]
        require(isinstance(syms_raw, list),
                f"E_RECIPE: dl_plugins[{pname!r}] must be a list of C identifier strings")
        syms = []
        seen = set()
        for item in syms_raw:
            require(isinstance(item, str) and re.fullmatch(IDENT, item),
                    f"E_RECIPE: invalid dl_plugins[{pname!r}] identifier {item!r}")
            if item not in seen:
                seen.add(item)
                syms.append(item)
        out[pname] = syms
    return out


def parse_generated(node):
    entries = []
    seen = set()
    for item in array(node, "generated"):
        fields(item, "path origin root kind sha256", "generated")
        path = relative(item.get("path"))
        require(path.startswith("src/__generated/") and len(path.split("/")) >= 3,
                f"E_RECIPE: generated path must lie strictly under src/__generated/: {path!r}")
        require(path not in seen, f"E_RECIPE: duplicate generated path {path!r}")
        seen.add(path)
        origin = item.get("origin")
        require(isinstance(origin, str) and bool(origin.strip()) and "\0" not in origin,
                "E_RECIPE: generated.origin must be a nonempty string")
        root = item.get("root")
        require(isinstance(root, str) and bool(root.strip()) and "\0" not in root,
                "E_RECIPE: generated.root must be a nonempty string")
        kind = item.get("kind")
        require(isinstance(kind, str) and kind in GENERATED_KINDS,
                f"E_RECIPE: invalid generated kind {kind!r}")
        digest = item.get("sha256")
        require(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest),
                f"E_RECIPE: invalid generated sha256 for {path!r}")
        entries.append({
            "path": path,
            "origin": origin,
            "root": root,
            "kind": kind,
            "sha256": digest,
        })
    return entries


def options(group):
    flags = array(group, "flags")
    for flag in flags:
        require(isinstance(flag, str) and flag in FLAGS, f"unsupported compiler flag {flag!r}")
    inc = ["-I" + relative(p) for p in array(group, "includes")]
    for entry in parse_include_paths(group):
        kind, path = entry["kind"], entry["path"]
        if kind == "i":
            inc.append("-I" + path)
        elif kind == "system":
            inc.extend(["-isystem", path])
        elif kind == "quote":
            inc.extend(["-iquote", path])
        elif kind == "idirafter":
            inc.extend(["-idirafter", path])
    forced = []
    for entry in parse_forced_includes(group):
        forced.extend(["-" + entry["kind"], entry["path"]])
    values = []
    for entry in parse_macro_ops(group):
        if entry["op"] == "define":
            values.append(f"-D{entry['name']}={entry['value']}")
        else:
            values.append(f"-U{entry['name']}")
    return flags + inc + forced + values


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
        require(isinstance(m, dict), f"E_RECIPE: expected object for {label}")
        raw_schema = m.get("schema", 1)
        require(type(raw_schema) is int and raw_schema in SUPPORTED_SCHEMAS,
                f"E_SCHEMA: {label}: unsupported recipe schema version {raw_schema!r} (supported: 1, 2)")
        self.schema = raw_schema
        allowed = RECIPE_V2_KEYS if self.schema == 2 else RECIPE_V1_KEYS
        fields(m, " ".join(sorted(allowed)), label)
        require(type(m.get("single_threaded_atomics", False)) is bool,
                "E_RECIPE: single_threaded_atomics must be boolean")
        require(type(m.get("compact_memory", False)) is bool,
                "E_RECIPE: compact_memory must be boolean")
        require(type(m.get("prune_unexported", False)) is bool,
                "E_RECIPE: prune_unexported must be boolean")
        require(type(m.get("step_budget", False)) is bool,
                "E_RECIPE: step_budget must be boolean")
        require(type(m.get("debug_safety", False)) is bool,
                "E_RECIPE: debug_safety must be boolean")
        require(type(m.get("alloc_canary", False)) is bool,
                "E_RECIPE: alloc_canary must be boolean")
        raw_quarantine = m.get("alloc_quarantine", 0)
        require(type(raw_quarantine) is int and 0 <= raw_quarantine <= 4096,
                "E_RECIPE: alloc_quarantine must be an integer in 0..=4096")
        raw_stack = m.get("stack_size", STACK_SIZE_DEFAULT)
        require(
            type(raw_stack) is int
            and STACK_SIZE_MIN <= raw_stack <= STACK_SIZE_MAX
            and raw_stack % STACK_SIZE_ALIGN == 0,
            "E_RECIPE: stack_size must be a 4096-aligned integer in 65536..=67108864",
        )
        raw_recovery = m.get("macro_recovery", "off")
        require(
            isinstance(raw_recovery, str) and raw_recovery in MACRO_RECOVERY_MODES,
            "E_RECIPE: macro_recovery must be 'off' or 'explicit'",
        )
        require(type(m.get("auto_layouts", False)) is bool,
                "E_RECIPE: auto_layouts must be boolean")
        self.single_threaded_atomics = m.get("single_threaded_atomics", False)
        self.compact_memory = m.get("compact_memory", False)
        self.prune_unexported = m.get("prune_unexported", False)
        self.step_budget = m.get("step_budget", False)
        self.debug_safety = m.get("debug_safety", False)
        self.alloc_canary = m.get("alloc_canary", False)
        self.alloc_quarantine = raw_quarantine
        self.stack_size = raw_stack
        self.macro_recovery = raw_recovery
        self.auto_layouts = m.get("auto_layouts", False)
        self.public_headers = [relative(p) for p in array(m, "public_headers")]
        self.generated = parse_generated(m)
        self.dl_symbols = parse_dl_symbols(m) if self.schema >= 2 else []
        self.dl_plugins = parse_dl_plugins(m) if self.schema >= 2 else {}
        self.include_paths = parse_include_paths(m)
        self.forced_includes = parse_forced_includes(m)
        self.macro_ops = parse_macro_ops(m)
        self.oracle = None
        if "oracle" in m:
            raw_oracle = m["oracle"]
            require(isinstance(raw_oracle, str), "E_RECIPE: oracle must be a relative .py path")
            rel_oracle = relative(raw_oracle)
            require(Path(rel_oracle).suffix == ".py", f"E_RECIPE: oracle must be a .py file: {rel_oracle}")
            oracle_path = checked_in(self.path, rel_oracle)
            require(oracle_path.is_file() and not oracle_path.is_symlink(),
                    f"E_RECIPE: missing oracle script {rel_oracle}")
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
        unit_keys = UNIT_V2_KEYS if self.schema == 2 else UNIT_V1_KEYS
        common_opts = options(m)
        for unit in array(m, "units", True):
            fields(unit, unit_keys, "unit")
            path = relative(unit.get("path"))
            name = ident(unit.get("name", Path(path).stem), IDENT)
            require(type(unit.get("isolate", False)) is bool, "E_RECIPE: isolate must be boolean")
            require(name.lower() not in names, f"E_RECIPE: duplicate unit {name}")
            names.add(name.lower())
            self.units.append(("unit_" + name, path, common_opts + options(unit),
                               unit.get("isolate", False)))
        for symbol in array(m, "exports", True):
            ident(symbol)
        self.runtime_plan = resolve_runtime_plan(array(m, "runtime", True))
        self.modules = list(self.runtime_plan["modules"])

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
        # Preserve original unmodified src/__generated/ files for both native
        # (translated=False) and translated (translated=True) staging (§6.3).
        gen_total = 0
        for gen in self.generated:
            gen_src = checked_in(self.path, gen["path"])
            require(gen_src.is_file() and not gen_src.is_symlink(),
                    f"E_GENERATED_FILE: missing generated file {gen['path']}")
            size = gen_src.stat().st_size
            gen_total += size
            require(size <= GENERATED_FILE_MAX_BYTES and gen_total <= GENERATED_TOTAL_MAX_BYTES,
                    f"E_GENERATED_FILE: generated file size budget exceeded at {gen['path']}")
            require(sha(gen_src) == gen["sha256"],
                    f"E_GENERATED_FILE: SHA-256 mismatch for {gen['path']}")
            rel_in_src = gen["path"][len("src/"):]
            out = checked_in(dest, rel_in_src)
            if out.exists():
                require(out.is_file() and sha(out) == gen["sha256"],
                        f"E_GENERATED_FILE: conflicting staged file at {rel_in_src}")
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(gen_src, out)
        if self.macro_recovery == "explicit":
            require(
                any(g["path"] == "src/__generated/macros.json" and g["kind"] == "macro_constants"
                    for g in self.generated),
                "E_GENERATED_FILE: macro_recovery 'explicit' requires src/__generated/macros.json in generated",
            )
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

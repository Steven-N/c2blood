"""Orchestrate the Blood translator, then check and install an independent package."""
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from time import perf_counter
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from common import BUILD, PACKAGES, ROOT, STATE, Problem, checked, checked_in, hashes, run, save_json, sha
from inputs import MODULES, NAME, Recipe, external_path, ident, obj, relative, require

VERSION = "0.1.0-rc.2"
BASE = ["-target", "wasm32-unknown-unknown", "-x", "c", "-std=gnu11",
        "-fsyntax-only", "-nostdinc", "-fno-builtin", "-fno-color-diagnostics",
        "-Werror=undefined-internal", "-Werror=unknown-attributes", "-Werror=unsequenced",
        "-Werror=date-time", "-Werror=implicit-function-declaration",
        "-Werror=incompatible-function-pointer-types", "-Werror=ignored-attributes",
        "-Dvisibility(x)=", "-U__SIZEOF_INT128__", "-isystem", "__c2include"]
NOTICE = "MIT.txt"
BSD_NOTICE = "BSD-3-Clause-UCB.txt"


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
    # Alternate destinations stay under an explicit, private export directory.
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


def external_dest(raw, *, allow_existing_package=True):
    """Validate an external destination outside c2blood's tracked source tree."""
    dest = external_path(raw)
    require(all(part.lower() != "generated" for part in Path(raw).parts),
            "unsafe path inside generated output")
    try:
        rel = dest.relative_to(ROOT)
    except ValueError:
        rel = None
    if rel is not None:
        # Allow disposable scratch under .local/exports or .local/tmp, never repo internals.
        allowed = len(rel.parts) >= 3 and rel.parts[0] == ".local" and rel.parts[1] in ("exports", "tmp")
        require(allowed, f"refusing to target c2blood repository path {dest}")
    for parent in dest.parents:
        if parent == ROOT or parent == STATE:
            break
        require(not (parent / "package.blood").exists(), f"output inside a package: {dest}")
    if dest.exists():
        require(dest.is_dir(), f"invalid output {dest}")
        reject_links(dest)
        if any(dest.iterdir()):
            require(allow_existing_package and checked_in(dest, "package.blood").is_file(),
                    f"refusing non-package destination {dest}")
    return dest


def init_project(name, *, recipe_dir=None, dest_dir=None):
    """Scaffold a working external recipe and handwritten Blood package wrapper."""
    pkg = ident(name, NAME)
    rdir = external_dest(recipe_dir or f"ports/{pkg}", allow_existing_package=False)
    ddir = external_dest(dest_dir or f"packages/{pkg}", allow_existing_package=False)
    require(rdir != ddir and rdir not in ddir.parents and ddir not in rdir.parents,
            "recipe and package destination must be disjoint directories")
    require(not (rdir.exists() and any(rdir.iterdir())), f"recipe directory already non-empty: {rdir}")
    require(not (ddir.exists() and any(ddir.iterdir())), f"package directory already non-empty: {ddir}")
    src = rdir / "src"
    src.mkdir(parents=True, exist_ok=True)
    ddir.mkdir(parents=True, exist_ok=True)
    (src / f"{pkg}.h").write_text(
        "#pragma once\n"
        "#include <stdint.h>\n\n"
        "typedef struct {\n"
        "    int32_t value;\n"
        "    uint32_t count;\n"
        f"}} {pkg}_pair;\n\n"
        f"int32_t {pkg}_sum(const {pkg}_pair *pair);\n"
    )
    (src / f"{pkg}.c").write_text(
        f'#include "{pkg}.h"\n\n'
        f"int32_t {pkg}_sum(const {pkg}_pair *pair) {{\n"
        "    return pair->value * (int32_t)pair->count;\n"
        "}\n"
    )
    save_json(rdir / "recipe.json", {
        "package": pkg,
        "namespace": pkg,
        "files": [f"{pkg}.h", f"{pkg}.c"],
        "layouts": [f"{pkg}.h"],
        "units": [{"path": f"{pkg}.c"}],
        "exports": [f"{pkg}_sum"],
        "runtime": ["core"],
    })
    (ddir / "package.blood").write_text(
        'Package {\n'
        f'    name: "{pkg}"\n'
        '    version: "0.1.0"\n'
        '    caps: []\n'
        '}\n'
    )
    (ddir / "api.blood").write_text(
        f"namespace {pkg}\n\n"
        "@derive(Copy, Eq, Show)\n"
        "pub enum Error { NoMemory, Runtime }\n\n"
        "pub fn multiply(value: i32, count: u32) -> i32 fails { Error } {\n"
        f"    provide {{ {pkg}.code.call.All }} {{\n"
        "        let vm = machine()\n"
        f"        let p = vm.malloc({pkg}.code.layout.size_{pkg}_pair)\n"
        "        if p == 0 { fail .NoMemory }\n"
        "        defer vm.free(p)\n"
        f"        vm.set_i32(p + {pkg}.code.layout.{pkg}_pair_value, value)\n"
        f"        vm.set_u32(p + {pkg}.code.layout.{pkg}_pair_count, count)\n"
        f"        let out = vm.{pkg}_sum(p)\n"
        "        if vm.fault { fail .Runtime }\n"
        "        out\n"
        "    }\n"
        "}\n\n"
        'test "calls translated C function using generated layout offsets" {\n'
        "    assert multiply(6, 7)? == 42\n"
        "}\n"
    )
    return dict(package=pkg, recipe=str(rdir), dest=str(ddir))


def verify_owner(dest, package=None):
    if not dest.exists():
        return
    ledger = checked_in(dest, "provenance.json")
    require(ledger.is_file(), f"refusing to replace unowned output {dest}")
    record = obj(ledger)
    require(isinstance(record, dict) and record.get("generator") == "c2blood", f"unknown generator for {dest}")
    require(package is None or record.get("package") == package,
            f"output belongs to a different package at {dest}")
    reject_links(dest)
    require(not any(p.is_dir() for p in dest.iterdir()),
            f"unrelated directory under {dest}. Move it outside generated/ first")
    contents = hashes(dest)
    del contents["provenance.json"]
    require(contents == record.get("generated"),
            f"modified or unrelated files under {dest}. Move them outside generated/ first")


def reject_links(root):
    for p in root.rglob("*"):
        require(not p.is_symlink() and (p.is_file() or p.is_dir()), f"unsafe package entry {p}")


def install(candidate, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Atomic rename/swap requires source and destination on the same filesystem.
    if os.stat(candidate).st_dev != os.stat(dest.parent).st_dev:
        with tempfile.TemporaryDirectory(prefix=".c2blood-stage-", dir=dest.parent) as stage:
            staged = Path(stage) / "candidate"
            shutil.copytree(candidate, staged)
            install(staged, dest)
            return
    if not dest.exists():
        os.rename(candidate, dest)
        return
    current = checked_in(dest, "generated")
    verify_owner(current)
    if not (dest / "package.blood").exists():
        require(not current.exists(), f"refusing incomplete package {dest}")
        os.rename(candidate / "package.blood", dest / "package.blood")
    if current.exists():
        rename_exchange(candidate / "generated", current)
    else:
        os.rename(candidate / "generated", current)


def specialize(text, namespace):
    # Runtime and translation units use reserved names. Do not edit comments,
    # quoted strings or similarly named methods when instantiating a package.
    def token(m):
        if m[0] == "rt":
            return namespace + ".mem"
        if m[0] == "c2gen":
            return namespace + ".code"
        return m[0]
    text = re.sub(r"(?m)^namespace rt$", f"namespace {namespace}.mem", text)
    return re.sub(r'//[^\n]*|"(?:[^"\\]|\\.)*"|(?<![\w.])(?:rt|c2gen)(?=\.)', token, text)


def embed(image, ns, constructors):
    """Emit sparse chunks, avoiding a byte array literal per padding byte."""
    lines = ["// Generated by c2blood. Includes relocated upstream static data.",
             f"namespace {ns}", "", f"priv fn machine() -> {ns}.mem.Cx {{",
             f"    let data = Vec.zeroed_u8({len(image)}u64)"]
    for i in range(0, len(image), 256):
        b = image[i:i+256].rstrip(b"\x00")
        if b:
            literal = "".join(f"\\x{v:02x}" for v in b)
            lines.append(f'    data.copy_from_slice({i}u64, b"{literal}", 0u64, {len(b)}u64)')
    if constructors:
        lines[3] = f"priv fn machine() -> {ns}.mem.Cx fails {{ {ns}.mem.Thrown }} {{"
        lines.extend([f"    let c = {ns}.mem.Cx.new_machine(data)",
                      f"    provide {{ {ns}.code.call.All }} {{ c.run_constructors()? }}", "    c"])
    else:
        lines.append(f"    {ns}.mem.Cx.new_machine(data)")
    return "\n".join(lines + ["}", ""])


def make_package(recipe, dest, package, *, external=False):
    """Copy wrapper sources only into a new candidate. Never replace wrappers."""
    src = dest if (external or dest.is_dir()) else output_for(recipe)
    package.mkdir()
    if src.exists():
        reject_links(src)
        for p in src.iterdir():
            if p.name == "generated":
                continue
            if p.is_dir():
                shutil.copytree(p, package / p.name)
            else:
                shutil.copyfile(p, package / p.name)
    meta = package / "package.blood"
    if not meta.exists():
        meta.write_text('Package {\n    name: "' + recipe.package +
                        '"\n    version: "0.1.0"\n    caps: []\n}\n')
    gen = package / "generated"
    gen.mkdir()
    return gen


def runtime(recipe, base):
    base.mkdir()
    for mod in recipe.modules:
        for stem in MODULES[mod]:
            src = ROOT / "runtime" / (stem + ".blood")
            shutil.copyfile(src, base / src.name)
    for extra in recipe.data.get("support", []):
        src = checked_in(recipe.path, extra)
        require(src.suffix == ".blood" and not (base / src.name).exists(),
                f"invalid support source {extra}")
        shutil.copyfile(src, base / src.name)
    if not (base / "host.blood").exists():
        shutil.copyfile(ROOT / "runtime/host.blood", base / "host.blood")
    return base


def ensure_input(src, file, flags):
    require(checked_in(src, file).is_file(), f"missing translation unit {file}")
    for f in flags:
        if f.startswith("-I"):
            require(checked_in(src, f[2:]).is_dir(), f"missing include directory {f[2:]}")


def emit(recipe, src, rt, linked, image, gen, constructors):
    for d, prefix in [(rt, "runtime"), (linked, "code")]:
        for f in sorted(d.glob("*.blood")):
            text = specialize(f.read_text(), recipe.namespace)
            (gen / f"{prefix}_{f.name}").write_text(text)
    (gen / "image.blood").write_text(embed(image, recipe.namespace, constructors))
    shutil.copyfile(ROOT / "notices" / NOTICE, gen / NOTICE)
    if {"sort", "scan"} & set(recipe.modules):
        shutil.copyfile(ROOT / "notices" / BSD_NOTICE, gen / BSD_NOTICE)
    for i, path in enumerate(recipe.data.get("notices", [])):
        shutil.copyfile(checked_in(src, path), gen / f"upstream-{i}-{Path(path).name}.txt")


class Builder:
    def __init__(self):
        self.bin = None
        self.phases = {}

    def compile(self):
        if self.bin:
            return
        start = perf_counter()
        self.blood = run(["blood", "--version"]).decode().strip()
        self.clang = run(["clang", "--version"]).decode().splitlines()[0]
        binary = BUILD / "translator"
        run(["blood", "build", "port.main", "--opt", "2", "-o", binary],
            cwd=ROOT / "compiler")
        self.bin = binary
        self.phases["compiler"] = perf_counter() - start

    def translate(self, recipe, *, out=None, dest=None, analyze=False, check_only=False):
        require(not (out is not None and dest is not None), "cannot combine --out and --dest")
        external = dest is not None or recipe.external
        if dest is not None:
            target = external_dest(dest)
        elif out is not None:
            target = output_for(recipe, out)
        elif recipe.external:
            if analyze:
                target = None
            else:
                raise Problem(f"external recipe {recipe.file} requires --dest PATH (or --out NAME)")
        else:
            target = output_for(recipe)
        if target is not None:
            require(not target.is_symlink(), f"unsafe output {target}")
            if target.exists():
                require(target.is_dir(), f"invalid output {target}")
                reject_links(target)
                verify_owner(target / "generated", recipe.package)
        recipe.verify()
        self.compile()
        with tempfile.TemporaryDirectory(prefix="translate-", dir=BUILD) as temp:
            work = Path(temp)
            return self._generate(recipe, target, work, analyze, check_only, external=external)

    def _generate(self, recipe, dest, work, analyze, check_only, *, external=False):
        start = perf_counter()
        src = recipe.stage(work / "src", translated=True)
        sources = hashes(src)
        rt = runtime(recipe, work / "runtime")
        env = {"C2BLOOD_RUNTIME": str(rt)}
        shutil.copytree(ROOT / "include", src / "__c2include")
        layouts = recipe.data.get("layouts", [])
        layout_unit = None
        if layouts:
            for hdr in layouts:
                require(checked_in(src, hdr).is_file(), f"missing layout header {hdr}")
            layout_unit = src / "__c2layout.c"
            layout_unit.write_text("".join(f'#include "{hdr}"\n' for hdr in layouts))
        # Redirect-only Clang VFS. Even macro-computed includes cannot fall
        # through to host headers or to another checkout.
        overlay = work / "headers.json"
        save_json(overlay, {"version": 0, "use-external-names": False,
                            "redirecting-with": "redirect-only",
                            "roots": [{"type": "file", "name": str(p),
                                       "external-contents": str(p)}
                                      for p in sorted(src.rglob("*")) if p.is_file()]})
        constructors = False
        objects = work / "obj"
        objects.mkdir()
        linked = work / "linked"
        names, exports, files = [], set(), []
        timings = {key: 0.0 for key in ("clang", "unit", "link", "emit", "check")}
        for _, path, flags, _ in recipe.units:
            ensure_input(src, path, flags)

        def lower(entry):
            name, path, flags, isolate = entry
            tree = objects / (name + ".json")
            started = perf_counter()
            with tree.open("wb") as stream:
                run(["clang", *BASE, *flags, "-ivfsoverlay", overlay, "-Xclang", "-ast-dump=json", path],
                    cwd=src, stdout=stream)
            parsed = perf_counter()
            run([self.bin, "unit", tree, name, path, objects / name] +
                (["alone"] if isolate else []), env=env, cwd=src)
            lowered = perf_counter()
            tree.unlink()
            return name, path, parsed - started, lowered - parsed

        # A worker owns all files named by its unit. Resolve results and diagnose
        # failures in manifest order, regardless of which process finishes first.
        started = perf_counter()
        pool = ThreadPoolExecutor(max_workers=min(4, len(recipe.units))) if len(recipe.units) > 1 else None
        try:
            if pool:
                by_size = sorted(recipe.units, key=lambda entry: (src / entry[1]).stat().st_size, reverse=True)
                jobs = {entry[0]: pool.submit(lower, entry) for entry in by_size}
                results = (jobs[entry[0]].result() for entry in recipe.units)
            else:
                results = map(lower, recipe.units)
            for name, path, parse_time, lower_time in results:
                names.append(name)
                files.append(path)
                timings["clang"] += parse_time
                timings["unit"] += lower_time
                for line in (objects / (name + ".link")).read_text().splitlines():
                    constructors |= line.startswith("start ")
                    if line.startswith(("fn ", "var ")):
                        exports.add(line.split()[1])
        finally:
            if pool:
                pool.shutdown(cancel_futures=True)
        timings["units_wall"] = perf_counter() - started
        units = objects / "units"
        units.write_text("".join(n + "\n" for n in names))
        stamp = perf_counter()
        try:
            run([self.bin, "link", objects, units, linked], cwd=src, env=env)
        except Problem as e:
            raise Problem(f"linking {', '.join(files)}: {e}") from e
        timings["link"] = perf_counter() - stamp
        if layout_unit is not None:
            from inputs import options
            tree = objects / "__c2layout.json"
            with tree.open("wb") as stream:
                run(["clang", *BASE, *options(recipe.data), "-ivfsoverlay", overlay,
                     "-Xclang", "-ast-dump=json", layout_unit.name], cwd=src, stdout=stream)
            run([self.bin, "layout", tree, linked / "layout.blood"], env=env, cwd=src)
            tree.unlink()
            layout_unit.unlink()
        absent = set(recipe.data["exports"]) - exports
        require(not absent, f"{files}: missing declared exports {sorted(absent)}")
        image = (objects / "linked/image.bin").read_bytes()
        summary = dict(package=recipe.package, source=recipe.source, units=files,
                       exports=recipe.data["exports"], definitions=len(exports),
                       static_bytes=len(image), image_sha256=hashlib.sha256(image).hexdigest())
        if analyze:
            return summary
        stamp = perf_counter()
        package = work / "package"
        gen = make_package(recipe, dest, package, external=external)
        emit(recipe, src, rt, linked, image, gen, constructors)
        record = dict(summary, generator="c2blood", version=VERSION, clang=self.clang,
                      blood=self.blood, manifest=sha(recipe.file), inputs=sources,
                      source_pin=recipe.lock, runtime=hashes(rt), flags=BASE,
                      compiler=fingerprint(hashes(ROOT / "compiler")),
                      headers=fingerprint(hashes(ROOT / "include")),
                      driver=fingerprint({p: sha(ROOT / "tools" / p) for p in
                                          ("common.py", "inputs.py", "build.py")}),
                      patches={p: sha(checked_in(recipe.path, p)) for p in recipe.data.get("patches", [])},
                      generated=hashes(gen))
        save_json(gen / "provenance.json", record)
        timings["emit"] = perf_counter() - stamp
        stamp = perf_counter()
        run(["blood", "--db", work / "check-db", "check", "--all-errors"], cwd=package)
        timings["check"] = perf_counter() - stamp
        if check_only:
            require(dest.is_dir() and (dest / "generated").is_dir() and
                    hashes(gen) == hashes(dest / "generated"),
                    f"{recipe.package}: generated files are out of date")
        else:
            install(package, dest)
        self.phases.update(timings, total=perf_counter()-start)
        summary["tree_sha256"] = fingerprint(hashes(dest / "generated"))
        return summary


@contextmanager
def exclusive():
    with checked(STATE, "build.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield

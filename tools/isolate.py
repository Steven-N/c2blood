"""Consumer-only workspace creation and pin trials."""
from pathlib import Path
import re
import shutil
import sys
import tempfile
from common import BUILD, PACKAGES, ROOT, Problem, checked, hashes, run
from inputs import Recipe, require
from build import Builder, output_for, fingerprint, reject_links


def consumer(example, packages):
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="offline workspace ") as path:
        workspace = Path(path)
        shutil.copyfile(ROOT / "catalog/workspace.blood", workspace / "workspace.blood")
        sample = checked(ROOT, "catalog/examples/" + example)
        reject_links(sample)
        shutil.copytree(sample, workspace / "examples" / example)
        for name, src in packages.items():
            reject_links(src)
            shutil.copytree(src, workspace / "packages" / name)
        inputs = hashes(workspace)
        for relative in inputs:
            require(Path(relative).suffix in {".blood", ".txt", ".json"},
                    f"undeclared consumer dependency {relative}")
            p = workspace / relative
            if p.suffix == ".blood":
                s = p.read_text()
                require(str(ROOT) not in s and "allow_ffi" not in s and "extern service" not in s,
                        f"unexpected host reference in {relative}")
        db = workspace.parent / (workspace.name + "-db")
        try:
            blood = ["blood", "--db", db]
            run([*blood, "check"], cwd=workspace)
            verdict = run([*blood, "test"], cwd=workspace,
                          env={"BLOOD_NO_VERDICT_CACHE": "1"}).decode().strip()
            binary = workspace / "app"
            run([*blood, "build", example + ".main", "--opt", "3", "-o", binary], cwd=workspace)
            libs = linked_libraries(binary)
            output = run([binary], cwd=BUILD).decode().strip()
            result = dict(output=output, libraries=libs, binary_bytes=binary.stat().st_size,
                          input_count=len(inputs), tests=verdict)
            if example == "job":
                # Attempt to supply Lua's callback table to cJSON on purpose.
                shutil.copy(ROOT / "tests/fixtures/wrong_layer.blood", workspace / "examples/job")
                try:
                    run([*blood, "check"], cwd=workspace)
                except Problem as error:
                    require("service_wiring" in str(error) and "cjson.mem.Calls" in str(error),
                            f"unexpected wrong-layer diagnostic: {error}")
                    result["wrong_layer_rejected"] = True
                else:
                    raise Problem("cross-package callback layer unexpectedly accepted")
            return result
        finally:
            if db.is_dir():
                shutil.rmtree(db)


def linked_libraries(binary):
    """Verify the consumer binary links only standard host runtime libraries."""
    if sys.platform == "darwin":
        libs = [s.strip().split(" (")[0] for s in run(["otool", "-L", binary]).decode().splitlines()[1:]]
        require(libs == ["/usr/lib/libSystem.B.dylib"], f"unexpected consumer linkage {libs}")
        return libs
    if sys.platform.startswith("linux"):
        libs = []
        allowed = re.compile(r"^(?:libc|libm|libpthread|libdl|librt|libgcc_s|ld-linux-[^/]+|linux-vdso)\.so(?:\.[0-9]+)*$")
        for line in run(["ldd", binary]).decode().splitlines():
            s = line.strip()
            if not s or "statically linked" in s:
                continue
            name = s.split()[0].rsplit("/", 1)[-1]
            require(allowed.match(name), f"unexpected consumer linkage {s}")
            libs.append(name)
        return libs
    raise Problem(f"linkage inspection unsupported on {sys.platform}")


def wrappers(pkg):
    return {k: v for k, v in hashes(pkg).items() if not k.startswith("generated/")}


def update(key, pin, full=False):
    from checks import check
    r = Recipe(key, pin)
    original = Recipe(key)
    require(r.source != original.source, "select a different source pin")
    current = output_for(r)
    before = hashes(current)
    trial_name = f"trial-{key}-{pin}-{fingerprint(wrappers(current))[:12]}"
    trial = output_for(r, trial_name)
    require(not trial.exists() or wrappers(current) == wrappers(trial),
            "previous trial wrappers differ from current package")
    generated = Builder().translate(r, out=trial_name)
    require(wrappers(current) == wrappers(trial), "trial changed wrappers")
    results = check(r, trial, full)
    if key == "lz4":
        results["example"] = consumer("blocks", {"lz4": trial})
    if key == "cjson":
        results["example"] = consumer("tree", {"cjson": trial})
    require(hashes(current) == before, "trial modified the installed package")
    return dict(previous=original.source, candidate=pin, wrappers_unchanged=True,
                patches=r.data.get("patches", []), generation=generated, tests=results)

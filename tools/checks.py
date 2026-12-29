"""Only reviewed, project-owned Python modules can implement a native comparison."""
import runpy
import tempfile
from pathlib import Path
from common import BUILD, PACKAGES, ROOT, checked, run
from inputs import require

# Single source for the checked catalog and the fresh-release rehearsal.
CATALOG = ("answer", "lz4", "qoi", "cjson", "lua", "atlas")


def check(recipe, package=None, full=False):
    package = package or PACKAGES / recipe.package
    run(["blood", "check"], cwd=package)
    tests = run(["blood", "test", "."], cwd=package, env={"BLOOD_NO_VERDICT_CACHE": "1"}).decode().strip()
    result = dict(package=recipe.package, blood_tests=tests)
    if recipe.external:
        return dict(result, oracle="not configured")
    script = checked(ROOT, "tools/check_" + recipe.package + ".py")
    if not script.exists():
        return dict(result, oracle="not configured")
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        src = recipe.stage(Path(tmp) / "reference", translated=False)
        suite = runpy.run_path(str(script)).get("suite")
        require(callable(suite), f"{script.name} must define suite(src, package, full)")
        fields = suite(src, package, full)
        require(isinstance(fields, dict) and fields and not result.keys() & fields.keys(),
                f"{script.name} must return a nonempty dict of test results")
        result.update(fields)
    return result

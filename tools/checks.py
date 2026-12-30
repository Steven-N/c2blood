"""Only reviewed, project-owned Python modules can implement a native comparison."""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile


def _preconfigure_state_from_argv(argv):
    for i, arg in enumerate(argv):
        if arg == "--state" and i + 1 < len(argv):
            os.environ["C2BLOOD_ORACLE_STATE"] = argv[i + 1]
            return
        if arg.startswith("--state="):
            os.environ["C2BLOOD_ORACLE_STATE"] = arg.split("=", 1)[1]
            return


if __name__ == "__main__":
    _preconfigure_state_from_argv(sys.argv[1:])

from common import BUILD, PACKAGES, ROOT, NativeReferenceFailure, Problem, checked, checked_in, run
from inputs import external_path, require

# Single source for the checked catalog and the fresh-release rehearsal.
CATALOG = ("answer", "lz4", "qoi", "cjson", "lua", "atlas", "sqlite")


def _resolve_oracle_script(recipe, oracle_script=None):
    if oracle_script is not None:
        script = external_path(str(oracle_script))
        require(script.suffix == ".py", f"oracle script must be a .py file: {script}")
        require(script.is_file() and not script.is_symlink(), f"missing oracle script {script}")
        return script
    if getattr(recipe, "oracle", None):
        script = checked_in(recipe.path, recipe.oracle)
        require(script.suffix == ".py", f"oracle script must be a .py file: {script}")
        require(script.is_file() and not script.is_symlink(), f"missing oracle script {script}")
        return script
    if recipe.external:
        return None
    script = checked(ROOT, "tools/check_" + recipe.package + ".py")
    if not script.is_file() or script.is_symlink():
        return None
    return script


def _run_oracle(recipe, script, package, full, *, build_dir=None):
    base_dir = Path(build_dir) if build_dir is not None else BUILD
    base_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base_dir) as tmp:
        src = recipe.stage(Path(tmp) / "reference", translated=False)
        prev_recipe_dir = os.environ.get("C2BLOOD_RECIPE_DIR")
        prev_recipe_file = os.environ.get("C2BLOOD_RECIPE_FILE")
        prev_pkg_name = os.environ.get("C2BLOOD_ORACLE_PACKAGE")
        os.environ["C2BLOOD_RECIPE_DIR"] = str(recipe.path)
        os.environ["C2BLOOD_RECIPE_FILE"] = str(recipe.file)
        os.environ["C2BLOOD_ORACLE_PACKAGE"] = str(recipe.package)
        try:
            suite = runpy.run_path(str(script)).get("suite")
            require(callable(suite), f"{script.name} must define suite(src, package, full)")
            fields = suite(src, Path(package), full)
        finally:
            for key, prev in (
                ("C2BLOOD_RECIPE_DIR", prev_recipe_dir),
                ("C2BLOOD_RECIPE_FILE", prev_recipe_file),
                ("C2BLOOD_ORACLE_PACKAGE", prev_pkg_name),
            ):
                if prev is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = prev
        require(isinstance(fields, dict) and fields,
                f"{script.name} must return a nonempty dict of test results")
        try:
            json.dumps(fields, sort_keys=True, allow_nan=False)
        except (TypeError, ValueError) as e:
            raise Problem(f"{script.name} returned non-JSON result: {e}") from e
        return fields


def check(recipe, package=None, full=False, *, oracle_script=None, state=None):
    package = Path(package) if package is not None else PACKAGES / recipe.package
    run(["blood", "check"], cwd=package)
    tests = run(["blood", "test", "."], cwd=package, env={"BLOOD_NO_VERDICT_CACHE": "1"}).decode().strip()
    result = dict(package=recipe.package, blood_tests=tests)
    script = _resolve_oracle_script(recipe, oracle_script=oracle_script)
    if script is None:
        status = "not configured (external recipe)" if recipe.external else "not configured"
        return dict(result, oracle=status)
    build_dir = checked_in(external_path(str(state)), "build") if state is not None else BUILD
    fields = _run_oracle(recipe, script, package, full, build_dir=build_dir)
    overlap = result.keys() & fields.keys()
    require(not overlap, f"{script.name} must not overwrite reserved keys {sorted(overlap)}")
    result.update(fields)
    return result


if __name__ == "__main__":
    import argparse
    from inputs import Recipe
    ap = argparse.ArgumentParser()
    ap.add_argument("--oracle", required=True)
    ap.add_argument("package_dir")
    ap.add_argument("--recipe")
    ap.add_argument("--oracle-script")
    ap.add_argument("--state")
    ap.add_argument("--source")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--ubsan", action="store_true")
    ns = ap.parse_args()
    if ns.ubsan:
        os.environ["C2BLOOD_UBSAN"] = "1"
    try:
        recipe = Recipe(ns.oracle, ns.source, manifest_path=ns.recipe)
        if ns.recipe is not None:
            require(recipe.package == ns.oracle,
                    f"recipe package {recipe.package!r} does not match --oracle {ns.oracle!r}")
        script = _resolve_oracle_script(recipe, oracle_script=ns.oracle_script)
        require(script is not None, f"missing oracle script for {recipe.package}")
        fields = _run_oracle(recipe, script, Path(ns.package_dir), ns.full)
        print(json.dumps(fields, sort_keys=True, allow_nan=False))
    except NativeReferenceFailure as err:
        print(f"c2blood oracle [native_reference_failure]: {err}", file=sys.stderr)
        sys.exit(1)
    except Problem as err:
        print(f"c2blood oracle: {err}", file=sys.stderr)
        sys.exit(1)

import tempfile
from pathlib import Path
from common import BUILD, PACKAGES, run
from check_cjson import check as trees
from check_lua import check as scripts
from check_frames import check as frames
from check_qoi import check as images
from check_lz4 import check as blocks


def check(recipe, package=None, full=False):
    package = package or PACKAGES / recipe.package
    run(["blood", "check"], cwd=package)
    tests = run(["blood", "test", "."], cwd=package, env={"BLOOD_NO_VERDICT_CACHE": "1"}).decode().strip()
    result = dict(package=recipe.package, blood_tests=tests)
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        src = recipe.stage(Path(tmp) / "reference", translated=False)
        if recipe.package == "lz4":
            result["blocks"] = blocks(src, 2400 if full else 128, package)
            result["frames"] = frames(src, 512 if full else 120, package)
        if recipe.package == "lua":
            result["scripts"] = scripts(src, 2560 if full else 96, package)
        if recipe.package == "cjson":
            result["trees"] = trees(src, 2500 if full else 80, package)
        if recipe.package == "qoi":
            result["images"] = images(src, 2200 if full else 64, package)
    return result

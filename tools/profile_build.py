"""Profile reproducible warm and one-unit-changed Lua regeneration, including Blood check."""
import json
import statistics
import shutil
import tempfile
from pathlib import Path
from time import perf_counter
from build import Builder, exclusive, fingerprint
from inputs import Recipe, require
from common import ROOT, STATE, checked, hashes, sha


def cost(builder, recipe, out):
    start = perf_counter()
    result = builder.translate(recipe, out=out)
    wall = perf_counter() - start
    phases = {k: round(v*1000, 3) for k, v in builder.phases.items() if k != "compiler"}
    phases["wall"] = round(wall*1000, 3)
    if "units_wall" not in phases:
        phases["units_wall"] = phases["clang"] + phases["unit"]
    return phases, result


def measure(trials):
    require(1 <= trials <= 20, "expected 1 to 20 trials")
    root = checked(STATE, "exports")
    root.mkdir(exist_ok=True)
    builder = Builder()
    builder.compile()
    with tempfile.TemporaryDirectory(dir=root, prefix="measure ") as folder:
        path = Path(folder)
        output = path.name + "/output"
        installed = path / "output/generated"
        shutil.copytree(ROOT / "recipes/lua", path / "lua")
        recipe = Recipe("lua", recipes=path)
        source = recipe.path / "src/embed.c"
        original = source.read_bytes()
        unit = installed / "code_unit_embed.blood"
        warm, proof = cost(builder, recipe, output)
        previous = sha(unit)
        samples = {"pristine": [], "single_unit": []}
        artifacts = {}
        for _ in range(trials):
            for name in samples:
                # Keep upstream pristine. Only the private copy of the adapter changes.
                variant = original
                if name == "single_unit":
                    variant += b"\nint regeneration_marker(void) { return 41; }\n"
                source.write_bytes(variant)
                row, result = cost(builder, recipe, output)
                samples[name].append(row)
                tree = hashes(installed)
                del tree["provenance.json"]
                signatures = dict(tree=fingerprint(tree), image=result["image_sha256"],
                                  unit=sha(unit), definitions=result["definitions"])
                require(signatures == artifacts.setdefault(name, signatures), "nondeterministic profile build")
                require((sha(unit) == previous) == (name == "pristine"), "unit edit not reflected in output")
                require(result["definitions"] == proof["definitions"] + (name == "single_unit"),
                        "definition count changed unexpectedly")
        medians = {name: {k: round(statistics.median(row[k] for row in data), 3) for k in data[0]}
                   for name, data in samples.items()}
        return dict(package="lua", input=recipe.source, units=len(proof["units"]), blood=builder.blood,
                    clang=builder.clang, trials=trials, compiler_build_ms=round(builder.phases["compiler"]*1000, 3),
                    warmup_ms=warm, samples_ms=samples, median_ms=medians, fingerprints=artifacts,
                    change="add one exported function to a temporary copy of embed.c",
                    timing="wall includes staging, linking, checking and publication. clang and unit sum child durations.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=5)
    with exclusive():
        print(json.dumps(measure(parser.parse_args().trials), indent=2, sort_keys=True))

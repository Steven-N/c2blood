"""Run the user-facing release workflows in an unrelated directory, offline."""
import json
import shlex
import shutil
import subprocess
import sys
from time import perf_counter

from build import fingerprint
from common import ENV, TOOLS, Problem, hashes, sha
from inputs import Source, pins, require
from checks import CATALOG as RECIPES


def exercise(root, manifest):
    other = root.parent / "unrelated working directory"
    other.mkdir()
    state = root / ".local"
    inputs = state / "inputs"
    require(" " in str(root) and not state.exists(), "expected pristine path with spaces")
    # No source or compiler checkout on a search path. Select the prerequisite
    # executables explicitly, just as someone without Blood on PATH would.
    child_env = dict(ENV, C2BLOOD_BLOOD=TOOLS["blood"], C2BLOOD_CLANG=TOOLS["clang"])
    steps = []

    def execute(*args, program="c2blood", failure=None, timeout=480):
        prefix = ("python3", "-B") if program.endswith(".py") else ()
        display = shlex.join((*prefix, "./" + program, *args))
        print("Checking", display, flush=True)
        start = perf_counter()
        cmd = [str(root / program), *args]
        if program.endswith(".py"):
            cmd = [sys.executable, "-B", *cmd]
        result = subprocess.run(cmd, cwd=other, env=child_env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        output = result.stdout.decode()
        errors = result.stderr.decode(errors="replace")
        if failure:
            require(result.returncode > 0 and failure in errors and "Traceback" not in errors,
                    f"{display} expected {failure!r}, got {result.returncode}: {errors[-1200:]}")
        elif result.returncode:
            raise Problem(f"release rehearsal {display} failed ({result.returncode})\n"
                          f"{output[-1000:]}\n{errors[-3000:]}")
        steps.append(dict(command=display, exit_code=result.returncode, expected_error=failure,
                          seconds=round(perf_counter()-start, 3)))
        return output

    def check_files():
        files = {}
        for child in root.iterdir():
            if child == state:
                continue
            require(not child.is_symlink(), "unexpected release link")
            if child.is_dir():
                files.update({child.name + "/" + k: v for k, v in hashes(child).items()})
            elif child.is_file():
                files[child.name] = sha(child)
        require(files == manifest, "offline workflows changed the release files")
        require(not any(other.iterdir()), "workflow wrote into the caller's working directory")

    require(not (root / ".git").exists(), "unexpected Git metadata")
    require("Pixels and metadata verified" in execute("job"), "job did not verify")
    require("65 -> 16 -> 65" in execute("demo"), "block demo did not verify")
    execute("--help")
    execute("--version")
    execute("consumer", "job", "cjson", "lua", "qoi", "lz4")
    execute("analyze", "answer")
    execute("build", "answer")
    execute("test", "answer")
    execute("verify", "answer")
    execute("build", "lz4", failure="input missing")
    check_files()

    sources = []
    for name in sorted(pins()):
        pin = Source(name)
        pin.verify()
        target = inputs / pin.archive.name
        require(not target.exists(), "unexpected input in clean project")
        shutil.copyfile(pin.archive, target)
        require(sha(target) == pin.lock["sha256"], f"failed to stage {name}")
        sources.append(name)
    # All pins are present. Fetch runs its verification branch only.
    execute("fetch", "--all")
    execute("analyze", "lz4", "qoi")
    execute("build", *RECIPES)
    execute("verify", *RECIPES)
    execute("test", "lz4", "qoi")
    rebuilt = {}
    for key in RECIPES:
        installed = root / "catalog/packages" / key
        expected = hashes(installed)
        for label in ("fresh A", "fresh B"):
            dest = f"{label}/{key}"
            metadata = json.loads(execute("build", key, "--out", dest))
            generated = state / "exports" / dest
            require(hashes(generated) == expected, f"fresh {key} package differs")
            require(metadata["tree_sha256"] == fingerprint(hashes(installed / "generated")),
                    f"fresh {key} generated hash differs")
            require(rebuilt.setdefault(key, metadata) == metadata, f"nondeterministic {key} build")
    check_files()

    # The error must originate in this copy's input verifier. Keep the pin bad
    # until after the independent consumer runs against the last good package.
    damaged = Source("lz4-1.10.0")
    local_archive = inputs / damaged.archive.name
    local_archive.write_bytes(b"intentional checksum failure in disposable rehearsal")
    execute("build", "lz4", failure="SHA-256 mismatch")
    execute("test", "lz4", failure="SHA-256 mismatch")
    proof = json.loads(execute("consumer", "blocks", "lz4"))
    require("65 -> 16 -> 65" in proof["output"], "broken release after bad input")
    check_files()
    shutil.copyfile(damaged.archive, local_archive)
    execute("verify", "lz4")
    execute("update", "lz4", "lz4-1.9.4", "--full")
    execute("update", "cjson", "cjson-1.7.18", "--full")
    execute("3", "17", "29", "33", "126", program="tools/conformance.py")
    execute("--self-test", program="tools/release.py")
    for task in ("blocks", "job", "build"):
        require(json.loads(execute("bench", task)), f"missing {task} benchmark")
    execute("smoke", program="ci")
    execute("full", program="ci", timeout=1200)
    result = json.loads((state / "full.json").read_text())
    expected = json.loads((root / "evidence/full.json").read_text())
    # Stress timing, RSS and linker padding can vary. Compare every verdict,
    # source/image digest and semantic result, including the two version trials.
    def semantic(item):
        if isinstance(item, dict):
            omit = {"binary_bytes"}
            if "long_cycles" in item:
                omit.update({"samples", "median_cold_rss", "median_short_rss",
                             "median_long_rss", "delta_bytes"})
            return {k: semantic(v) for k, v in item.items() if k not in omit}
        if isinstance(item, list):
            return [semantic(v) for v in item]
        return item
    require(semantic(expected) == semantic(result), "full results differ from archived evidence")
    check_files()
    return dict(steps=steps, staged=sources, catalog_unchanged=True, archive_files_unchanged=True,
                consumer_after_damage=proof, unrelated_working_directory=True, path_with_spaces=True,
                generated_twice={name: meta["tree_sha256"] for name, meta in rebuilt.items()},
                semantic_results_sha256=fingerprint(semantic(result)),
                full_results_match=True, stress=result["stress"])

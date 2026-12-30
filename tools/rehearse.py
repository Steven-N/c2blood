"""Run the deterministic offline release rehearsal gates in an unrelated directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from time import perf_counter

from build import VERSION, fingerprint
from common import BUILD, ENV, ROOT, TOOLS, Problem, hashes, sha
from inputs import Source, pins, require
from checks import CATALOG as RECIPES
import release as release_mod

STRIPPED_CHECKOUT_VARS = (
    "PYTHONPATH",
    "C2BLOOD_RECIPE_DIR",
    "C2BLOOD_HOME",
    "C2BLOOD_ROOT",
    "C2BLOOD_HARNESS_MAIN",
    "C2BLOOD_ORACLE_STATE",
    "C2BLOOD_BLOOD",
    "C2BLOOD_CLANG",
)

PROVENANCE_ORIGIN_KEYS = {
    "compiler",
    "driver",
    "origin",
    "mode",
    "checkout_root",
    "source_origin",
    "installed_origin",
    "build_origin",
    "workspace_mode",
}

ORACLE_ASSET_MAP = {
    "checks.py": "tools/checks.py",
    "common.py": "tools/common.py",
    "harness.py": "tools/harness.py",
    "harness_main.blood": "tests/harness/main.blood",
    "inputs.py": "tools/inputs.py",
}


def detect_install_target():
    """Match install.sh detect_target() for Tier-1 POSIX platforms."""
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Darwin":
        if machine in ("arm64", "aarch64"):
            return "macos-arm64"
        if machine == "x86_64":
            out = subprocess.run(
                ["sysctl", "-n", "sysctl.proc_translated"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            ).stdout.decode().strip()
            if out == "1":
                return "macos-arm64"
        raise Problem(f"unsupported macOS architecture for install.sh rehearsal: {machine}")
    if system == "Linux":
        if machine in ("x86_64", "amd64"):
            return "linux-x86_64"
        if machine in ("aarch64", "arm64"):
            return "linux-arm64"
        raise Problem(f"unsupported Linux architecture for install.sh rehearsal: {machine}")
    raise Problem(f"unsupported host OS for install.sh rehearsal: {system}")


def _installed_env(state_dir, home_dir):
    """Build an isolated environment stripping checkout vars while preserving toolchain PATH."""
    state_dir = Path(state_dir)
    home_dir = Path(home_dir)
    for sub in ("tmp", "cache", "config", "data"):
        (state_dir / sub).mkdir(parents=True, exist_ok=True)
    home_dir.mkdir(parents=True, exist_ok=True)

    path_parts = []
    for tool_key in ("blood", "clang"):
        tool_path = Path(TOOLS[tool_key])
        parent = str(tool_path.parent)
        if parent not in path_parts:
            path_parts.append(parent)
    for base in ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/opt/homebrew/bin", "/usr/local/bin"):
        if base not in path_parts:
            path_parts.append(base)

    env = {
        "HOME": str(home_dir),
        "TMPDIR": str(state_dir / "tmp") + "/",
        "TEMP": str(state_dir / "tmp"),
        "TMP": str(state_dir / "tmp"),
        "XDG_CACHE_HOME": str(state_dir / "cache"),
        "XDG_CONFIG_HOME": str(state_dir / "config"),
        "XDG_DATA_HOME": str(state_dir / "data"),
        "C2BLOOD_STATE": str(state_dir),
        "BLOOD_OFFLINE": "1",
        "BLOOD_TOOLCHAIN": "local",
        "CLANG_MODULE_CACHE_PATH": str(state_dir / "cache" / "clang"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "LC_ALL": "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
        "PATH": os.pathsep.join(path_parts),
    }
    for var in STRIPPED_CHECKOUT_VARS:
        env.pop(var, None)
    # Only fall back to explicit tool overrides if a custom test binary has a non-standard basename.
    if Path(TOOLS["blood"]).name != "blood":
        env["C2BLOOD_BLOOD"] = TOOLS["blood"]
    if Path(TOOLS["clang"]).name != "clang":
        env["C2BLOOD_CLANG"] = TOOLS["clang"]
    return env


def _run_step(cmd, *, cwd, env, steps, display=None, failure=None, timeout=480):
    shown = display or shlex.join(str(c) for c in cmd)
    print("Checking", shown, flush=True)
    start = perf_counter()
    result = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    output = result.stdout.decode(errors="replace")
    errors = result.stderr.decode(errors="replace")
    if failure:
        require(
            result.returncode > 0 and failure in errors and "Traceback" not in errors,
            f"{shown} expected {failure!r}, got {result.returncode}: {errors[-1200:]}",
        )
    elif result.returncode:
        raise Problem(
            f"release rehearsal {shown} failed ({result.returncode})\n"
            f"{output[-1000:]}\n{errors[-3000:]}"
        )
    steps.append(
        dict(
            command=shown,
            exit_code=result.returncode,
            expected_error=failure,
            seconds=round(perf_counter() - start, 3),
        )
    )
    return output


def _semantic_generated(gen_dir):
    """Hash every generated artifact except provenance.json and parse provenance separately."""
    all_files = hashes(gen_dir)
    require("provenance.json" in all_files, f"missing provenance.json in {gen_dir}")
    semantic_files = {k: v for k, v in all_files.items() if k != "provenance.json"}
    provenance = json.loads((gen_dir / "provenance.json").read_text(encoding="utf-8"))
    return semantic_files, fingerprint(semantic_files), fingerprint(all_files), provenance


def _provenance_semantic_view(prov):
    """Compare deterministic provenance fields independently from truthful origin fields."""
    return {k: v for k, v in prov.items() if k not in PROVENANCE_ORIGIN_KEYS}


def _collect_asset_files(root):
    src_dir = Path(root) / "compiler" / "src"
    out = {}
    for p in sorted(src_dir.glob("*.blood")):
        rel = f"compiler/src/{p.name}"
        if release_mod.is_embedded_asset_source(rel):
            out[rel] = sha(p)
    return out


def gate4_cleanliness(root, manifest, other):
    """Gate 4: Assert extracted archive and caller working directory remain unmodified."""
    state = root / ".local"
    files = {}
    for child in root.iterdir():
        if child == state:
            continue
        require(not child.is_symlink(), f"unexpected release link: {child}")
        if child.is_dir():
            files.update({child.name + "/" + k: v for k, v in hashes(child).items()})
        elif child.is_file():
            files[child.name] = sha(child)
    require(files == manifest, "offline workflows changed the release files")
    require(not any(other.iterdir()), "workflow wrote into the caller's working directory")


def gate1_assets_and_archive(root, manifest, work, other, child_env, steps):
    """Gate 1: Asset regeneration parity in temp workspace + release.py --self-test + archive audit."""
    require(not (root / ".git").exists(), "unexpected Git metadata in extracted archive")
    budget_report = release_mod.check_asset_budgets(root)

    # Copy asset inputs and compiler/src into a disposable workspace outside root & other.
    regen_ws = work / "gate1-asset-regen"
    regen_ws.mkdir(parents=True)
    for rel_dir in ("runtime", "include", "notices", "tools", "tests/harness", "compiler/src"):
        src = root / rel_dir
        if src.is_dir():
            shutil.copytree(src, regen_ws / rel_dir)

    _run_step(
        [root / "dev", "bundle-assets", regen_ws],
        cwd=other,
        env=child_env,
        steps=steps,
        display="./dev bundle-assets <temp-workspace>",
    )

    expected_assets = _collect_asset_files(root)
    regenerated_assets = _collect_asset_files(regen_ws)
    require(bool(expected_assets), "no embedded asset source files found in compiler/src")
    require(
        regenerated_assets == expected_assets,
        f"regenerated embedded assets differ from checkout: expected={expected_assets}, got={regenerated_assets}",
    )

    _run_step(
        [sys.executable, "-B", root / "tools" / "release.py", "--self-test"],
        cwd=other,
        env=child_env,
        steps=steps,
        display="python3 -B ./tools/release.py --self-test",
    )

    # Archive path/notice/budget audit over the extracted manifest
    require(release_mod.TOP <= set(manifest), "extracted archive missing required top-level files")
    require(any(p.startswith("notices/") for p in manifest), "extracted archive missing notices/")
    return {
        "asset_files": expected_assets,
        "asset_budgets": budget_report,
        "release_self_test": True,
        "archive_files_audited": len(manifest),
    }


def gate2_offline_install(root, work, other, child_env, steps):
    """Gate 2: Stage binary release tarball and install offline via install.sh --from-dir."""
    stage_bin = work / "gate2-stage-bin"
    release_dir = work / "gate2-release-dir"
    prefix_dir = work / "gate2-prefix"
    inst_state = work / "gate2-installed-state"
    inst_home = work / "gate2-installed-home"
    bundle_tmp = work / "gate2-tar-bundle"
    for d in (stage_bin, release_dir, prefix_dir, inst_state, inst_home, bundle_tmp):
        d.mkdir(parents=True)

    _run_step(
        [root / "dev", "install", "--dir", stage_bin],
        cwd=other,
        env=child_env,
        steps=steps,
        display="./dev install --dir <stage-bin>",
    )
    staged_bin = stage_bin / "c2blood"
    require(staged_bin.is_file() and not staged_bin.is_symlink(), "staged c2blood binary missing")

    target = detect_install_target()
    pkg_name = f"c2blood-{VERSION}-{target}"
    tar_name = f"{pkg_name}.tar.gz"
    pkg_root = bundle_tmp / pkg_name
    pkg_root.mkdir()
    shutil.copyfile(staged_bin, pkg_root / "c2blood")
    (pkg_root / "c2blood").chmod(0o755)
    for wrapper in ("c2blood-cc", "c2blood-ar"):
        wsrc = stage_bin / wrapper
        require(wsrc.is_file() and not wsrc.is_symlink(), f"staged {wrapper} wrapper missing")
        shutil.copyfile(wsrc, pkg_root / wrapper)
        (pkg_root / wrapper).chmod(0o755)
    for doc_name in ("README.md", "LICENSE"):
        shutil.copyfile(root / doc_name, pkg_root / doc_name)

    tar_path = release_dir / tar_name
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(pkg_root, arcname=pkg_name)
    tar_sha = sha(tar_path)
    (release_dir / "SHA256SUMS").write_text(f"{tar_sha}  {tar_name}\n", encoding="utf-8")

    inst_env = _installed_env(inst_state, inst_home)
    for forbidden_var in ("PYTHONPATH", "C2BLOOD_RECIPE_DIR", "C2BLOOD_HOME"):
        require(forbidden_var not in inst_env, f"checkout var {forbidden_var} leaked into installed env")

    install_bin_dir = prefix_dir / "bin"
    _run_step(
        ["sh", root / "install.sh", "--from-dir", release_dir, "--dir", install_bin_dir],
        cwd=other,
        env=inst_env,
        steps=steps,
        display="sh ./install.sh --from-dir <release-dir> --dir <prefix>/bin",
    )

    installed_bin = install_bin_dir / "c2blood"
    require(installed_bin.is_file() and not installed_bin.is_symlink(), "installed c2blood binary missing")
    for wrapper in ("c2blood-cc", "c2blood-ar"):
        wdest = install_bin_dir / wrapper
        require(wdest.is_file() and not wdest.is_symlink() and os.access(wdest, os.X_OK),
                f"installed {wrapper} wrapper missing or not executable")
    got_ver = _run_step(
        [installed_bin, "--version"],
        cwd=other,
        env=inst_env,
        steps=steps,
        display="<installed>/c2blood --version",
    ).strip()
    require(got_ver == VERSION, f"installed binary version {got_ver!r} != expected {VERSION!r}")

    doctor_out = _run_step(
        [installed_bin, "doctor", "--json"],
        cwd=other,
        env=inst_env,
        steps=steps,
        display="<installed>/c2blood doctor --json",
    )
    doctor = json.loads(doctor_out)
    require(doctor.get("ok") is True, f"installed doctor not ok: {doctor}")
    require(doctor.get("mode") == "standalone", f"installed binary did not run in standalone mode: {doctor}")
    require(
        doctor.get("assets", {}).get("status") == "embedded",
        f"installed binary did not report embedded assets: {doctor}",
    )

    return installed_bin, inst_env, inst_state, {
        "target": target,
        "archive": tar_name,
        "archive_sha256": tar_sha,
        "version": got_ver,
        "mode": doctor.get("mode"),
        "assets_status": doctor.get("assets", {}).get("status"),
    }


def gate3_semantic_parity(root, installed_bin, inst_env, inst_state, work, other, child_env, steps):
    """Gate 3: Zero-cap + OS recipe parity, embedded asset/oracle extraction, and repro self-test."""
    parity_dir = work / "gate3-parity"
    parity_dir.mkdir(parents=True)

    def compare_recipe(name, expect_caps_substrings):
        recipe_copy = parity_dir / "recipes" / name
        shutil.copytree(root / "recipes" / name, recipe_copy)
        checkout_dest = parity_dir / "checkout" / name
        installed_dest = parity_dir / "installed" / name

        checkout_meta = json.loads(
            _run_step(
                [root / "c2blood", "build", recipe_copy, "--dest", checkout_dest, "--json"],
                cwd=other,
                env=child_env,
                steps=steps,
                display=f"./c2blood build <{name}> --dest <checkout/{name}> --json",
            )
        )
        installed_meta = json.loads(
            _run_step(
                [installed_bin, "build", recipe_copy, "--dest", installed_dest, "--json"],
                cwd=other,
                env=inst_env,
                steps=steps,
                display=f"<installed>/c2blood build <{name}> --dest <installed/{name}> --json",
            )
        )

        co_sem, co_sem_tree, co_full_tree, co_prov = _semantic_generated(checkout_dest / "generated")
        in_sem, in_sem_tree, in_full_tree, in_prov = _semantic_generated(installed_dest / "generated")
        require(co_sem == in_sem, f"checkout vs installed semantic generated files differ for {name}")
        require(co_sem_tree == in_sem_tree, f"checkout vs installed semantic tree_sha256 differ for {name}")
        require(
            checkout_meta.get("tree_sha256") in (co_sem_tree, co_full_tree),
            f"checkout tree_sha256 disagrees with generated hashes for {name}",
        )
        require(
            installed_meta.get("tree_sha256") in (in_sem_tree, in_full_tree),
            f"installed tree_sha256 disagrees with generated hashes for {name}",
        )
        require(
            _provenance_semantic_view(co_prov) == _provenance_semantic_view(in_prov),
            f"semantic provenance fields differ between checkout and installed for {name}",
        )
        installed_bin_sha = sha(installed_bin)
        require(
            in_prov.get("compiler") == installed_bin_sha and in_prov.get("driver") == installed_bin_sha,
            f"installed provenance did not truthfully record installed binary origin for {name}",
        )
        require(
            co_prov.get("compiler") != installed_bin_sha,
            f"checkout provenance unexpectedly matched installed binary hash for {name}",
        )

        pkg_blood = (installed_dest / "package.blood").read_text(encoding="utf-8")
        for sub in expect_caps_substrings:
            require(sub in pkg_blood, f"{name}/package.blood missing expected capability marker {sub!r}")

        _run_step(
            [installed_bin, "verify", recipe_copy, "--dest", installed_dest],
            cwd=other,
            env=inst_env,
            steps=steps,
            display=f"<installed>/c2blood verify <{name}> --dest <installed/{name}>",
        )
        return {
            "semantic_tree_sha256": in_sem_tree,
            "tree_sha256": installed_meta.get("tree_sha256"),
            "semantic_files": len(in_sem),
            "checkout_origin": co_prov.get("origin", co_prov.get("mode", "checkout")),
            "installed_origin": in_prov.get("origin", in_prov.get("mode", "installed")),
        }

    # 3a. Zero-cap recipe (answer: runtime=["core"], caps: [])
    zero_cap = compare_recipe("answer", ["caps: []"])
    # 3b. OS recipe (netprobe: runtime=["core", "text", "os_fs", "os_net"], caps: [.Fs, .Net])
    os_recipe = compare_recipe("netprobe", [".Fs", ".Net"])

    # 3c. Verify embedded oracle extraction in standalone installed mode matches checkout byte-for-byte
    oracle_recipe = parity_dir / "recipes" / "oracle_probe"
    (oracle_recipe / "src").mkdir(parents=True)
    (oracle_recipe / "src" / "probe.c").write_text("int probe_val(void) { return 7; }\n", encoding="utf-8")
    (oracle_recipe / "check_probe.py").write_text(
        "def suite(src, package, full):\n"
        "    return {'oracle_extracted': True, 'checked_files': sorted(p.name for p in src.iterdir())}\n",
        encoding="utf-8",
    )
    (oracle_recipe / "recipe.json").write_text(
        json.dumps(
            {
                "package": "oracle_probe",
                "namespace": "oracle_probe",
                "files": ["probe.c"],
                "units": [{"path": "probe.c"}],
                "exports": ["probe_val"],
                "runtime": ["core"],
                "oracle": "check_probe.py",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    oracle_dest = parity_dir / "installed" / "oracle_probe"
    _run_step(
        [installed_bin, "build", oracle_recipe, "--dest", oracle_dest],
        cwd=other,
        env=inst_env,
        steps=steps,
        display="<installed>/c2blood build <oracle_probe> --dest <installed/oracle_probe>",
    )
    (oracle_dest / "probe_test.blood").write_text(
        'namespace oracle_probe\n'
        'test "probe_val returns 7" {\n'
        '    provide { oracle_probe.code.call.All } {\n'
        '        let vm = machine()\n'
        '        assert vm.probe_val() == 7i32\n'
        '        assert !vm.fault\n'
        '    }\n'
        '}\n',
        encoding="utf-8",
    )
    test_out = _run_step(
        [installed_bin, "test", oracle_recipe, "--dest", oracle_dest, "--json"],
        cwd=other,
        env=inst_env,
        steps=steps,
        display="<installed>/c2blood test <oracle_probe> --dest <installed/oracle_probe> --json",
    )
    test_json = json.loads(test_out)
    require(test_json.get("oracle_extracted") is True, f"oracle probe test failed: {test_json}")

    extracted_dir = inst_state / "oracle"
    require(extracted_dir.is_dir(), f"standalone oracle directory was not extracted: {extracted_dir}")
    extracted_hashes = hashes(extracted_dir)
    expected_oracle = {name: sha(root / rel) for name, rel in ORACLE_ASSET_MAP.items()}
    require(
        extracted_hashes == expected_oracle,
        f"extracted standalone oracle files differ from checkout: got={sorted(extracted_hashes)}, want={sorted(expected_oracle)}",
    )

    # 3d. Failure-bundle reproducer, oracle_gen, and corpus ledger self-tests
    repro_out = _run_step(
        [sys.executable, "-B", root / "tools" / "repro.py", "--self-test"],
        cwd=other,
        env=child_env,
        steps=steps,
        display="python3 -B ./tools/repro.py --self-test",
    )
    require("PASS" in repro_out, f"repro.py --self-test did not report PASS: {repro_out}")

    oracle_gen_out = _run_step(
        [sys.executable, "-B", root / "tools" / "oracle_gen.py", "--self-test"],
        cwd=other,
        env=child_env,
        steps=steps,
        display="python3 -B ./tools/oracle_gen.py --self-test",
    )
    require("PASS" in oracle_gen_out, f"oracle_gen.py --self-test did not report PASS: {oracle_gen_out}")

    _run_step(
        [sys.executable, "-B", root / "tools" / "conformance.py", "--check-ledger"],
        cwd=other,
        env=child_env,
        steps=steps,
        display="python3 -B ./tools/conformance.py --check-ledger",
    )

    return {
        "zero_cap_recipe": zero_cap,
        "os_recipe": os_recipe,
        "oracle_extraction_sha256": fingerprint(extracted_hashes),
        "oracle_extracted_files": sorted(extracted_hashes),
        "repro_self_test": True,
        "oracle_gen_self_test": True,
        "corpus_ledger_checked": True,
    }


def exercise(root, manifest, *, include_catalog=True):
    other = root.parent / "unrelated working directory"
    other.mkdir()
    work = root.parent / "rehearsal gates work"
    work.mkdir()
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
        cmd = [str(root / program), *args]
        if program.endswith(".py"):
            cmd = [sys.executable, "-B", *cmd]
        return _run_step(cmd, cwd=other, env=child_env, steps=steps, display=display,
                         failure=failure, timeout=timeout)

    def check_files():
        gate4_cleanliness(root, manifest, other)

    # ---- Blocking §5.4 Release Rehearsal Gates 1..4 ----
    gate1 = gate1_assets_and_archive(root, manifest, work, other, child_env, steps)
    check_files()
    installed_bin, inst_env, inst_state, gate2 = gate2_offline_install(root, work, other, child_env, steps)
    gate3 = gate3_semantic_parity(root, installed_bin, inst_env, inst_state, work, other, child_env, steps)
    check_files()

    if not include_catalog:
        return dict(
            steps=steps,
            gate1=gate1,
            gate2=gate2,
            gate3=gate3,
            gate4_clean=True,
            archive_files_unchanged=True,
            unrelated_working_directory=True,
            path_with_spaces=True,
        )

    # ---- Extended Offline Catalog, Pin, Damage & Full CI Workflows ----
    require("Pixels and metadata verified" in execute("job", program="dev"), "job did not verify")
    require("65 -> 16 -> 65" in execute("demo", program="dev"), "block demo did not verify")
    execute("--help")
    execute("--version")
    execute("--help", program="dev")
    execute("consumer", "job", "cjson", "lua", "qoi", "lz4", program="dev")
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
            metadata = json.loads(execute("build", key, "--out", dest, "--json"))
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
    proof = json.loads(execute("consumer", "blocks", "lz4", program="dev"))
    require("65 -> 16 -> 65" in proof["output"], "broken release after bad input")
    check_files()
    shutil.copyfile(damaged.archive, local_archive)
    execute("verify", "lz4")
    execute("update", "lz4", "lz4-1.9.4", "--full", program="dev")
    execute("update", "cjson", "cjson-1.7.18", "--full", program="dev")
    execute("3", "17", "29", "33", "126", program="tools/conformance.py")
    for task in ("blocks", "job", "build"):
        require(json.loads(execute("bench", task, program="dev")), f"missing {task} benchmark")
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
    return dict(
        steps=steps,
        gate1=gate1,
        gate2=gate2,
        gate3=gate3,
        gate4_clean=True,
        staged=sources,
        catalog_unchanged=True,
        archive_files_unchanged=True,
        consumer_after_damage=proof,
        unrelated_working_directory=True,
        path_with_spaces=True,
        generated_twice={name: meta["tree_sha256"] for name, meta in rebuilt.items()},
        semantic_results_sha256=fingerprint(semantic(result)),
        full_results_match=True,
        stress=result["stress"],
    )


def _stage_working_copy_for_gates(dest):
    """Copy clean working-tree release files into dest (excluding .git/.local/dist)."""
    skip_top = {".git", ".local", "dist", "__pycache__"}
    dest.mkdir(parents=True)
    for child in sorted(ROOT.iterdir()):
        if child.name in skip_top:
            continue
        if child.is_symlink():
            continue
        target = dest / child.name
        if child.is_dir():
            shutil.copytree(
                child,
                target,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "*.dSYM"),
            )
        elif child.is_file():
            shutil.copy2(child, target)
    return hashes(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--gates-only",
        action="store_true",
        help="Run the four §5.4 release rehearsal gates in an isolated temp workspace",
    )
    args = parser.parse_args()
    if not args.gates_only:
        parser.error("run via `tools/release.py --rehearse` or pass `--gates-only`")
    try:
        with tempfile.TemporaryDirectory(prefix="rehearse gates ", dir=BUILD) as tmp:
            root = Path(tmp) / f"c2blood {VERSION}"
            manifest = _stage_working_copy_for_gates(root)
            report = exercise(root, manifest, include_catalog=False)
            print(json.dumps(report, indent=2, sort_keys=True))
    except (Problem, OSError, ValueError, subprocess.TimeoutExpired) as err:
        sys.exit(f"rehearse: {err}")

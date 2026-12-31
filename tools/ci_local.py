"""Run individual CI and release jobs standalone on the local machine (including Linux/Clang-latest via Docker)."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.request

from common import INPUTS, ROOT, TOOLS, Problem

BLOOD_VERSION = "0.0.28"
LINUX_BLOOD = {
    "x86_64": (
        f"blood-{BLOOD_VERSION}-linux-x86_64.tar.gz",
        "6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b",
    ),
    "arm64": (
        f"blood-{BLOOD_VERSION}-linux-arm64.tar.gz",
        "657610f36a2c0b04148a651f2f1308f58ef304e11f2991a4b7e0ad2207db1bce",
    ),
}


def step(cmd, *, cwd=ROOT, env=None):
    merged = os.environ.copy()
    merged.setdefault("C2BLOOD_BLOOD", TOOLS["blood"])
    merged.setdefault("C2BLOOD_CLANG", TOOLS["clang"])
    if env:
        merged.update(env)
    shown = " ".join(str(c) for c in cmd)
    print(f"==> {shown}", flush=True)
    res = subprocess.run([str(c) for c in cmd], cwd=str(cwd), env=merged)
    if res.returncode != 0:
        raise Problem(f"command exited {res.returncode}: {shown}")


def run_verify(suite):
    """Mirror .github/workflows/ci.yml `verify` job locally."""
    step(["./c2blood", "doctor"])
    step(["./c2blood", "doctor", "--json"])
    step(["./dev", "job"])
    step(["./dev", "demo"])
    step(["./dev", "consumer", "job", "cjson", "lua", "qoi", "lz4"])
    step(["./dev", "consumer", "sql", "sqlite"])

    with tempfile.TemporaryDirectory(prefix="c2blood-local-ci-") as tmp:
        tmp_path = Path(tmp)
        inst_dir = tmp_path / "installed-bin"
        ext_dir = tmp_path / "external workspace"
        state_dir = tmp_path / "standalone-state"
        inst_dir.mkdir()
        ext_dir.mkdir()
        step(["./dev", "install", "--dir", inst_dir])
        cli = inst_dir / "c2blood"
        ext_env = {"C2BLOOD_STATE": str(state_dir)}
        doc_out = subprocess.check_output(
            [str(cli), "doctor", "--json"],
            cwd=str(ext_dir),
            env={**os.environ, "C2BLOOD_BLOOD": TOOLS["blood"], "C2BLOOD_CLANG": TOOLS["clang"], **ext_env},
        )
        doc = json.loads(doc_out)
        if not (doc.get("ok") is True and doc.get("mode") == "standalone" and doc["assets"]["status"] == "embedded"):
            raise Problem(f"unexpected standalone doctor report: {doc}")
        step([cli, "init", "greet"], cwd=ext_dir, env=ext_env)
        step([cli, "analyze", "./ports/greet"], cwd=ext_dir, env=ext_env)
        step([cli, "build", "./ports/greet", "--dest", "./packages/greet"], cwd=ext_dir, env=ext_env)
        step([cli, "verify", "./ports/greet", "--dest", "./packages/greet"], cwd=ext_dir, env=ext_env)
        step([cli, "test", "./ports/greet", "--dest", "./packages/greet"], cwd=ext_dir, env=ext_env)

    step(["./c2blood", "fetch", "--all"])
    step(["./c2blood", "build", "answer", "lz4", "qoi", "cjson", "lua", "atlas", "sqlite"])
    step(["./c2blood", "verify", "answer", "lz4", "qoi", "cjson", "lua", "atlas", "sqlite"])
    step([sys.executable, "-B", "tools/release.py", "--self-test"])
    step([sys.executable, "-B", "tools/audit_genericity.py"])
    if suite == "full":
        step(["./ci", "full"])
    else:
        step(["./ci", "smoke"])
        step(["./ci", "negative"])


def run_sanitizers():
    """Mirror .github/workflows/ci.yml `slt-and-sanitizers` job locally."""
    step(["./c2blood", "fetch", "--all"])
    step(["./ci", "sanitized"])
    step(["./ci", "slt"])
    step(["./ci", "sqlite-upgrade"])


def run_release():
    """Mirror .github/workflows/release.yml verification gates locally."""
    step([sys.executable, "-B", "tools/rehearse.py", "--gates-only"])


def ensure_linux_blood(arch):
    asset, expected_sha = LINUX_BLOOD[arch]
    INPUTS.mkdir(parents=True, exist_ok=True)
    dest = INPUTS / asset
    if not dest.is_file():
        url = f"https://github.com/anomalyco/blood/releases/download/v{BLOOD_VERSION}/{asset}"
        print(f"==> Downloading {url}", flush=True)
        tmp = dest.with_suffix(".tmp")
        urllib.request.urlretrieve(url, tmp)
        tmp.replace(dest)
    got_sha = hashlib.sha256(dest.read_bytes()).hexdigest()
    if got_sha != expected_sha:
        dest.unlink(missing_ok=True)
        raise Problem(f"SHA-256 mismatch for {asset}: expected {expected_sha}, got {got_sha}")
    return dest


def run_linux(suite, arch, job="verify"):
    """Run the Linux CI job(s) inside local Docker (ubuntu:24.04) with zero GitHub Actions usage."""
    if not shutil.which("docker"):
        raise Problem("docker is required for `linux` mode")
    if arch == "auto":
        mach = platform.machine().lower()
        arch = "arm64" if mach in ("arm64", "aarch64") else "x86_64"
    blood_tar = ensure_linux_blood(arch)
    docker_platform = "linux/arm64" if arch == "arm64" else "linux/amd64"
    verify_cmds = ""
    if job in ("verify", "all"):
        suite_cmds = "./ci full" if suite == "full" else "./ci smoke\n./ci negative"
        verify_cmds = f"""
./c2blood doctor
./c2blood doctor --json
./dev job
./dev demo
./dev consumer job cjson lua qoi lz4
./dev consumer sql sqlite
inst_dir="/tmp/installed-bin"
ext_dir="/tmp/external workspace"
state_dir="/tmp/standalone-state"
mkdir -p "$inst_dir" "$ext_dir"
./dev install --dir "$inst_dir"
cli="$inst_dir/c2blood"
(
  cd "$ext_dir"
  export C2BLOOD_STATE="$state_dir"
  "$cli" doctor --json | python3 -B -c 'import json,sys; d=json.load(sys.stdin); assert d["ok"] and d["mode"]=="standalone" and d["assets"]["status"]=="embedded", d'
  "$cli" init greet
  "$cli" analyze ./ports/greet
  "$cli" build ./ports/greet --dest ./packages/greet
  "$cli" verify ./ports/greet --dest ./packages/greet
  "$cli" test ./ports/greet --dest ./packages/greet
)
./c2blood build answer lz4 qoi cjson lua atlas sqlite
./c2blood verify answer lz4 qoi cjson lua atlas sqlite
python3 -B tools/release.py --self-test
python3 -B tools/audit_genericity.py
{suite_cmds}
"""
    san_cmds = ""
    if job in ("sanitizers", "all"):
        san_cmds = """
./ci sanitized
./ci slt
./ci sqlite-upgrade
"""
    script = f"""
set -euo pipefail
apt-get update -qq
apt-get install -y -qq clang make binutils python3 time ca-certificates curl >/dev/null
mkdir -p /tmp/blood /tmp/repo
tar -xzf /repo/.local/inputs/{blood_tar.name} -C /tmp/blood
blood_bin="$(find /tmp/blood -maxdepth 2 -name blood -type f | head -n 1)"
test -x "$blood_bin"
export PATH="$(dirname "$blood_bin"):$PATH"
export C2BLOOD_BLOOD="$blood_bin"
export C2BLOOD_CLANG="$(command -v clang)"
"$blood_bin" --version
clang --version
python3 --version
tar -C /repo --exclude=./.local --exclude=./.git -cf - . | tar -C /tmp/repo -xf -
mkdir -p /tmp/repo/.local/inputs
cp -a /repo/.local/inputs/. /tmp/repo/.local/inputs/
cd /tmp/repo
{verify_cmds}
{san_cmds}
"""
    step([
        "docker", "run", "--rm",
        "--platform", docker_platform,
        "-e", "DEBIAN_FRONTEND=noninteractive",
        "-v", f"{ROOT}:/repo:ro",
        "ubuntu:24.04",
        "bash", "-lc", script,
    ])


def run_clang_latest():
    """Dump ASTs with Clang 23 (Alpine Docker) and translate through local c2blood unit compiler."""
    if not shutil.which("docker"):
        raise Problem("docker is required for `clang-latest` mode")
    step(["./c2blood", "fetch", "lz4", "cjson", "sqlite"])
    step(["./c2blood", "doctor"])
    c2bin = ROOT / ".local/bin/c2blood"
    if not c2bin.is_file():
        step(["./c2blood", "build", "answer"])

    with tempfile.TemporaryDirectory(prefix="c2blood-clang-latest-") as tmp:
        tmp_path = Path(tmp)
        src_dir = tmp_path / "src"
        ast_dir = tmp_path / "asts"
        out_dir = tmp_path / "out"
        src_dir.mkdir()
        ast_dir.mkdir()
        out_dir.mkdir()
        dump_script = """
set -euo pipefail
apk add --no-cache clang >/dev/null 2>&1
clang --version
tar -xzf /repo/.local/inputs/lz4-1.10.0.tar.gz -C /src
tar -xzf /repo/.local/inputs/cjson-1.7.19.tar.gz -C /src
tar -xzf /repo/.local/inputs/sqlite-3.55.0.tar.gz -C /src
base="-target wasm32-unknown-unknown -Xclang -mlong-double-64 -x c -std=gnu11 -nostdinc -fno-builtin -isystem /repo/include -fsyntax-only -Xclang -ast-dump=json"
(cd /src/lz4-1.10.0 && clang $base -I lib lib/lz4hc.c > /asts/lz4hc.json)
(cd /src/cJSON-1.7.19 && clang $base -I . cJSON.c > /asts/cjson.json)
(cd /src/sqlite-autoconf-3550000 && clang $base -DSQLITE_OS_OTHER=1 -DSQLITE_THREADSAFE=0 -DSQLITE_OMIT_LOAD_EXTENSION=1 -DSQLITE_OMIT_WAL=1 -DSQLITE_TEMP_STORE=3 -DSQLITE_DISABLE_LFS=1 -DSQLITE_DEFAULT_MEMSTATUS=0 -DSQLITE_DQS=0 -DHAVE_STDINT_H=1 -DHAVE_INTTYPES_H=1 -DSQLITE_ENABLE_FTS5=1 -DSQLITE_ENABLE_RTREE=1 -DSQLITE_ENABLE_MATH_FUNCTIONS=1 sqlite3.c > /asts/sqlite3.json)
"""
        step([
            "docker", "run", "--rm",
            "-v", f"{ROOT}:/repo:ro",
            "-v", f"{src_dir}:/src",
            "-v", f"{ast_dir}:/asts",
            "alpine:3.25.1",
            "sh", "-c", dump_script,
        ])
        rt_dir = ROOT / "runtime"
        for stem, subdir, src_name, extra_flags in (
            ("lz4hc", "lz4-1.10.0", "lib/lz4hc.c", []),
            ("cjson", "cJSON-1.7.19", "cJSON.c", []),
            ("sqlite3", "sqlite-autoconf-3550000", "sqlite3.c", ["--single-threaded-atomics"]),
        ):
            step(
                [c2bin, "unit", ast_dir / f"{stem}.json", f"unit_{stem}", src_name, out_dir / f"unit_{stem}", *extra_flags],
                cwd=src_dir / subdir,
                env={"C2BLOOD_RUNTIME": str(rt_dir)},
            )
    print("PASS clang-latest (lz4hc, cjson, sqlite3 translated with 0 errors)", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Run individual CI/release jobs standalone locally.")
    sub = parser.add_subparsers(dest="job", required=True)

    p_ver = sub.add_parser("verify", help="Run the CI verify job locally")
    p_ver.add_argument("--suite", choices=("smoke", "full"), default="smoke")

    sub.add_parser("sanitizers", help="Run the CI slt-and-sanitizers job locally")
    sub.add_parser("release", help="Run the 4-gate offline release rehearsal locally")

    p_lin = sub.add_parser("linux", help="Run the Linux CI job(s) inside local Docker")
    p_lin.add_argument("--suite", choices=("smoke", "full"), default="smoke")
    p_lin.add_argument("--arch", choices=("auto", "arm64", "x86_64"), default="auto")
    p_lin.add_argument("--job", dest="linux_job", choices=("verify", "sanitizers", "all"), default="verify")

    sub.add_parser("clang-latest", help="Test Clang 23 AST translation on lz4hc, cJSON, and SQLite via Docker")

    args = parser.parse_args()
    if args.job == "verify":
        run_verify(args.suite)
    elif args.job == "sanitizers":
        run_sanitizers()
    elif args.job == "release":
        run_release()
    elif args.job == "linux":
        run_linux(args.suite, args.arch, args.linux_job)
    elif args.job == "clang-latest":
        run_clang_latest()


if __name__ == "__main__":
    try:
        main()
    except Problem as err:
        print(f"ci_local: {err}", file=sys.stderr)
        sys.exit(1)

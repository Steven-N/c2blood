"""Measure identical buffers in separate native and Blood executables on macOS and Linux."""
import json
import random
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from common import BUILD, ENV, PACKAGES, ROOT, TOOLS, Problem, hashes, run
from inputs import Recipe, require

MIB = 1 << 20
BENCH = ROOT / "tests" / "bench"


def measure(args, cwd, data=b""):
    args = [str(a) for a in args]
    args[0] = TOOLS.get(args[0], args[0])
    start = time.perf_counter()
    if sys.platform == "darwin":
        cmd = ["/usr/bin/time", "-l", *args]
    elif sys.platform.startswith("linux"):
        cmd = ["/usr/bin/time", "-v", *args]
    else:
        raise Problem(f"RSS measurement unsupported on {sys.platform}")
    result = subprocess.run(cmd, cwd=cwd, input=data, env=ENV,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240)
    wall = time.perf_counter() - start
    notes = result.stderr.decode(errors="replace")
    if result.returncode:
        raise Problem(f"timing {args[0]}: exit {result.returncode}\n{notes[:2500]}\n{result.stdout[:500]}")
    if sys.platform == "darwin":
        rss = re.search(r"(\d+)\s+maximum resident set size", notes)
        peak = int(rss[1]) if rss else None
    else:
        rss = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", notes)
        peak = int(rss[1]) * 1024 if rss else None
    return result.stdout, {"seconds": round(wall, 5), "peak_rss_bytes": peak}


def structured():
    rng = random.Random(234)
    data = bytearray()
    for i in range(2000):
        data.extend((json.dumps({"row": i, "city": rng.choice(["toronto", "paris", "montreal"]),
                                 "id": rng.randbytes(5).hex(), "status": rng.randrange(10)}) + "\n").encode())
    return data[:65536]


def benchmark(pkg=None, loops=256):
    pkg = pkg or PACKAGES / "lz4"
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="timing ") as tmp:
        parent = Path(tmp)
        work = parent / "bench"
        app = work / "probe"
        app.mkdir(parents=True)
        (work / "workspace.blood").write_text('Workspace { members: ["probe", "lz4"] }\n')
        (app / "package.blood").write_text('Package { name: "probe", entry: "probe.main", caps: [.Stdio], '
                                          'deps: [Dep { name: "lz4", caps: [] }] }\n')
        shutil.copyfile(BENCH / "main.blood", app / "main.blood")
        shutil.copytree(pkg, work / "lz4")
        shutil.copyfile(BENCH / "block.blood", work / "lz4" / "measure.blood")
        src = Recipe("lz4").stage(parent / "pristine", translated=False) / "lib"
        out = dict(loops=loops, trials=7, warmups=2, setup="first machine and buffers per process",
                   blood=run(["blood", "--version"]).decode().strip(), native_opt="-O3",
                   clang=run(["clang", "--version"]).decode().splitlines()[0], blood_opt="--opt 3",
                   package_bytes=sum(p.stat().st_size for p in pkg.rglob("*") if p.is_file()))
        commands = {"native": ["clang", "-O3", "-I", src, BENCH / "block.c", src / "lz4.c"],
                    "translated": ["blood", "--db", parent / "db", "build", "probe.main", "--opt", "3"]}
        for key, args in commands.items():
            binary = parent / key
            _, cost = measure([*args, "-o", binary], work)
            cost["binary_bytes"] = binary.stat().st_size
            out[key] = {"build": cost}
            for label, data in [
                    ("pattern64k", b"blood/in-memory/"*4096),
                    ("records64k", structured()),
                    ("random64k", random.Random(1723152).randbytes(65536)),
                    ("mixed256k", random.Random(42).randbytes(32768)*8)]:
                payload = struct.pack("<II", len(data), loops) + data
                raw, stats = measure([binary], parent, payload)
                rows = [[int(v) for v in row.split()] for row in raw.splitlines()]
                require(len(rows) == 7 and all(len(row) == (4 if key == "native" else 6) for row in rows),
                        "unexpected benchmark output")
                stats.update(input_bytes=len(data), setup_ns=rows[0][0], compressed_bytes=rows[0][3])
                for j, metric in [(1, "encode"), (2, "decode"), (4, "api_encode"), (5, "api_decode")]:
                    if j < len(rows[0]):
                        times = [v[j] for v in rows]
                        stats[metric + "_ns"] = times
                        stats[metric + "_mib_s"] = round(loops*len(data)*1e9 / (statistics.median(times)*MIB), 2)
                out[key][label] = stats
        return out


if __name__ == "__main__":
    import sys as _sys
    if "--job" in _sys.argv[1:]:
        print(json.dumps(benchmark_job(), indent=2))
    else:
        print(json.dumps(benchmark(), indent=2))


PHASES = ["setup", "parse_and_eval", "paint", "qoi_encode", "frame_encode",
          "frame_decode", "compare_and_qoi_decode", "total"]


def build_job(parent, catalog, qoi=None):
    work = parent / "workspace"
    app = work / "examples/job"
    shutil.copytree(catalog / "examples/job", app)
    shutil.copyfile(catalog / "workspace.blood", work / "workspace.blood")
    for name in ("qoi", "lz4", "lua", "cjson"):
        folder = work / "packages" / name
        shutil.copytree(catalog / "packages" / name, folder)
        if qoi and name == "qoi":
            # Compare a different generated tree with identical wrappers and dependencies.
            shutil.rmtree(folder / "generated")
            shutil.copytree(qoi, folder / "generated")
    main = app / "main.blood"
    pipeline, sep, _ = main.read_text().partition("pub fn main()")
    require(sep, "missing job entry")
    main.write_text(pipeline + (BENCH / "job.blood").read_text().split("namespace job", 1)[1])
    binary = parent / "profile"
    _, build = measure(["blood", "--db", parent / "db", "build", "job.main", "--opt", "3",
                        "-o", binary], work)
    build["binary_bytes"] = binary.stat().st_size
    return binary, build


def run_job(binary):
    raw, stats = measure([binary], binary.parent)
    rows = [[int(v) for v in row.split()] for row in raw.splitlines()]
    require(len(rows) == 9 and all(len(row) == len(PHASES) for row in rows),
            "unexpected job benchmark output")
    stats.update(first_ns=dict(zip(PHASES, rows[0])),
                 median_ns={k: statistics.median(row[i] for row in rows[2:])
                            for i, k in enumerate(PHASES)},
                 samples_ns=rows[2:])
    return stats


def benchmark_job(catalog=None):
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="job timing ") as tmp:
        binary, build = build_job(Path(tmp), catalog or ROOT / "catalog")
        return dict(build=build, run=run_job(binary), blood=run(["blood", "--version"]).decode().strip(),
                    opt=3, trials=7, warmups=2, columns=PHASES,
                    setup="construct cJSON, Lua, QOI and both frame streams each iteration",
                    total="includes pixel and metadata comparison plus Lua callback and close",
                    guest_reservations_bytes=5 * 0x100000010, input_pixels=320*192)

"""Measure host RSS with bounded workloads in a separate consumer process."""
from pathlib import Path
import json
import shutil
import statistics
import struct
import tempfile
from benchmark import measure
from common import BUILD, ROOT, PACKAGES, run
from inputs import require

PACKS = ("atlas", "cjson", "lua", "qoi", "lz4", "sqlite")
COLD = 128
SHORT = 4096
LONG = 16384
# Allow for host loader and allocator noise. This is a regression check, not a leak proof.
MAX_DELTA = 2 * 1024 * 1024


def check():
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="stress ") as tmp:
        parent = Path(tmp)
        work = parent / "workspace"
        app = work / "stress"
        app.mkdir(parents=True)
        deps = []
        for p in PACKS:
            shutil.copytree(PACKAGES / p, work / p)
            deps.append('Dep { name: "' + p + '", caps: [] }')
        (work / "workspace.blood").write_text('Workspace { members: ' + json.dumps(["stress", *PACKS]) + ' }\n')
        (app / "package.blood").write_text('Package { name: "stress", entry: "stress.main", '
                                          'caps: [.Stdio], deps: [' + ", ".join(deps) + '] }\n')
        shutil.copyfile(ROOT / "tests/bench/stress.blood", app / "main.blood")
        binary = parent / "run"
        run(["blood", "--db", parent / "db", "build", "stress.main", "--opt", "3", "-o", binary],
            cwd=work, timeout=360)
        result = {n: [] for n in (COLD, SHORT, LONG)}
        for n in (COLD, SHORT, LONG, LONG, SHORT, COLD, COLD, SHORT, LONG):
            out, stats = measure([binary], parent, struct.pack("<I", n))
            require(out == f"{n}\n".encode() and stats["peak_rss_bytes"], f"bad stress result for {n}")
            result[n].append(stats)
        def rss(n):
            return statistics.median(s["peak_rss_bytes"] for s in result[n])
        delta = rss(LONG) - rss(SHORT)
        require(delta <= MAX_DELTA, f"excessive RSS growth ({delta} bytes): {result}")
        return dict(packages=PACKS, cold_cycles=COLD, short_cycles=SHORT, long_cycles=LONG, trials=3, samples=result,
                    median_cold_rss=rss(COLD), median_short_rss=rss(SHORT), median_long_rss=rss(LONG), delta_bytes=delta,
                    max_delta_bytes=MAX_DELTA, mismatches=0)

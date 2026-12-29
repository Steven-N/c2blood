"""Paired measurement of two generated QOI implementations in one fixed application."""
from pathlib import Path
import json
import statistics
import tempfile
from benchmark import PHASES, build_job, run_job
from build import exclusive, fingerprint, reject_links
from common import BUILD, PACKAGES, ROOT, checked, hashes, run
from inputs import require


def compare_jobs(original, candidate, rounds=20):
    """Alternate two optimized binaries to reduce ordering and thermal effects."""
    require(2 <= rounds <= 100 and rounds % 2 == 0, "use an even number of rounds from 2 to 100")
    sides = ("before", "after")
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="pairs ") as tmp:
        binaries = {}
        results = {}
        for side, tree in zip(sides, (original, candidate)):
            reject_links(tree)
            parent = Path(tmp) / side
            binary, cost = build_job(parent, ROOT / "catalog", tree)
            binaries[side] = binary
            results[side] = dict(build=cost, generated=fingerprint(hashes(tree)),
                                 peak_rss=[], process_medians_ns=[])
            run_job(binary)
        for trial in range(rounds):
            for side in (sides if trial % 2 == 0 else reversed(sides)):
                run_stats = run_job(binaries[side])
                results[side]["process_medians_ns"].append([run_stats["median_ns"][k] for k in PHASES])
                results[side]["peak_rss"].append(run_stats["peak_rss_bytes"])
        faster = {}
        for side, data in results.items():
            data["median_ns"] = {key: statistics.median(row[i] for row in data["process_medians_ns"])
                                 for i, key in enumerate(PHASES)}
            data["median_peak_rss"] = statistics.median(data.pop("peak_rss"))
        for i, key in enumerate(PHASES):
            pairs = zip(results["before"]["process_medians_ns"], results["after"]["process_medians_ns"])
            faster[key] = sum(y[i] < x[i] for x, y in pairs)
        return dict(rounds=rounds, warmups_per_process=2, measured_per_process=7, opt=3,
                    compared="only generated QOI differs. Alternate AB then BA. Exclude one cold process each.",
                    blood=run(["blood", "--version"]).decode().strip(), columns=PHASES, **results,
                    pairs_faster=faster, reduction_percent={
                        k: round(100*(1-results["after"]["median_ns"][k]/results["before"]["median_ns"][k]), 2)
                        for k in PHASES})


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", help="generated QOI directory relative to .local/build")
    parser.add_argument("after", nargs="?", help="second directory, defaults to the installed package")
    with exclusive():
        args = parser.parse_args()
        result = compare_jobs(checked(BUILD, args.before),
                              checked(BUILD, args.after) if args.after else PACKAGES / "qoi/generated")
        print(json.dumps(result, indent=2))

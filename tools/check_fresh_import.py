#!/usr/bin/env python3
"""Repeatable Wave 4 fresh-import regression suite against pinned real upstream sources.

Extracts unmodified upstream archives from `.local/inputs/` into clean temporary
directories (no prewritten recipes, no catalog flags, no adapters, no wrappers)
and verifies both what imports/builds automatically and what fails closed with
structured, actionable diagnostics.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from common import ROOT  # noqa: E402


def _blood_bin() -> str:
    return os.environ.get("C2BLOOD_BLOOD") or shutil.which("blood") or "blood"


def _extract_flat(archive: Path, patterns: list[str], dst: Path) -> int:
    dst.mkdir(parents=True, exist_ok=True)
    count = 0
    with tarfile.open(archive) as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            rel = m.name.split("/", 1)[1] if "/" in m.name else m.name
            if any(fnmatch.fnmatch(rel, p) for p in patterns):
                bn = os.path.basename(rel)
                src = tf.extractfile(m)
                assert src is not None
                with src, open(dst / bn, "wb") as out:
                    shutil.copyfileobj(src, out)
                count += 1
    return count


def _run_c2blood(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT / "c2blood"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )


def _import_json(src_dir: Path, name: str, rec_dir: Path, pkg_dir: Path, extra: list[str] | None = None) -> dict:
    cmd = ["import", str(src_dir), "--name", name, "--recipe", str(rec_dir), "--dest", str(pkg_dir), "--json"]
    if extra:
        cmd.extend(extra)
    proc = _run_c2blood(cmd)
    if proc.returncode != 0:
        raise AssertionError(f"c2blood {' '.join(cmd)} failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
    env = json.loads(proc.stdout)
    assert env.get("ok") is True, f"import envelope not ok: {env}"
    return env["data"] if "data" in env else env


def _build_and_check(rec_dir: Path, pkg_dir: Path) -> tuple[int, int, str]:
    bld = _run_c2blood(["build", "--no-cache", str(rec_dir), "--dest", str(pkg_dir)])
    if bld.returncode != 0:
        return bld.returncode, -1, (bld.stderr or bld.stdout)
    chk = subprocess.run(
        [_blood_bin(), "check", "--all-errors"],
        cwd=str(pkg_dir),
        capture_output=True,
        text=True,
    )
    return 0, chk.returncode, (chk.stdout + chk.stderr).strip()


def _recipe_files(name: str) -> list[str]:
    return json.loads((ROOT / "recipes" / name / "recipe.json").read_text())["files"]


def _print_case(entry: dict, json_mode: bool) -> None:
    if json_mode:
        return
    name = entry["case"]
    elapsed = entry["seconds"]
    status = entry["status"]
    if status == "AUTO_PASS":
        rt = ", ".join(entry["runtime"])
        print(
            f"[PASS] {name:<44} {elapsed:4.1f}s  "
            f"auto-built ({entry['units']} C files, {entry['exports']} exports, runtime: [{rt}], blood check ok)",
            flush=True,
        )
    elif status == "DIAGNOSED_FAIL_CLOSED":
        blockers = ", ".join(entry["blockers"])
        print(
            f"[PASS] {name:<44} {elapsed:4.1f}s  "
            f"fail-closed ({entry['units']} C files, {entry['exports']} exports, blocker: {blockers})",
            flush=True,
        )
        if entry.get("guard"):
            print(f"       guard: {entry['guard']}", flush=True)
    else:
        detected = ", ".join(entry.get("detected", []))
        print(
            f"[PASS] {name:<44} {elapsed:4.1f}s  "
            f"detected {entry['hints']} build-config hint(s) ({detected})",
            flush=True,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Wave 4 fresh-import behavior on pinned upstream C libraries.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output only.")
    args = parser.parse_args(argv)

    inputs = ROOT / ".local" / "inputs"
    required_archives = {
        "lz4": inputs / "lz4-1.10.0.tar.gz",
        "cjson": inputs / "cjson-1.7.19.tar.gz",
        "lua": inputs / "lua-5.5.1.tar.gz",
        "sqlite": inputs / "sqlite-3.55.0.tar.gz",
    }
    missing = [str(p) for p in required_archives.values() if not p.is_file()]
    if missing:
        print(f"FAIL: missing pinned upstream archive(s): {', '.join(missing)}", file=sys.stderr)
        return 1

    t_all = time.monotonic()
    results: list[dict] = []

    if not args.json:
        print("Running fresh-import checks on unmodified upstream archives (no prewritten recipes):", flush=True)

    with tempfile.TemporaryDirectory(prefix="c2blood_fresh_import_") as td:
        tmp = Path(td)

        # 1. LZ4 1.10.0 (unmodified, zero flags) -> automatic end-to-end build + blood check
        t0 = time.monotonic()
        src, rec, pkg = tmp / "lz4_src", tmp / "lz4_rec", tmp / "lz4_pkg"
        _extract_flat(required_archives["lz4"], _recipe_files("lz4"), src)
        res = _import_json(src, "lz4_fresh", rec, pkg)
        assert res["exports_placeholder"] is False, f"lz4 left TODO_SET_EXPORTS: {res}"
        assert len(res["exports"]) >= 100, f"lz4 too few exports: {len(res['exports'])}"
        assert "control" in res["runtime_modules"], f"lz4 missing auto control runtime: {res['runtime_modules']}"
        assert res["blockers"] == [], f"lz4 unexpected blockers: {res['blockers']}"
        brc, crc, detail = _build_and_check(rec, pkg)
        assert brc == 0 and crc == 0, f"lz4 build/check failed: brc={brc} crc={crc} {detail}"
        entry = {
            "case": "lz4-1.10.0 (zero flags)",
            "status": "AUTO_PASS",
            "units": len(res["units"]),
            "exports": len(res["exports"]),
            "runtime": res["runtime_modules"],
            "seconds": round(time.monotonic() - t0, 2),
        }
        results.append(entry)
        _print_case(entry, args.json)

        # 2. cJSON 1.7.19 (unmodified, zero flags) -> automatic end-to-end build + blood check
        t0 = time.monotonic()
        src, rec, pkg = tmp / "cjson_src", tmp / "cjson_rec", tmp / "cjson_pkg"
        _extract_flat(required_archives["cjson"], _recipe_files("cjson"), src)
        res = _import_json(src, "cjson_fresh", rec, pkg)
        assert res["exports_placeholder"] is False, f"cjson left TODO_SET_EXPORTS: {res}"
        assert len(res["exports"]) >= 60, f"cjson too few exports: {len(res['exports'])}"
        assert res["blockers"] == [], f"cjson unexpected blockers: {res['blockers']}"
        brc, crc, detail = _build_and_check(rec, pkg)
        assert brc == 0 and crc == 0, f"cjson build/check failed: brc={brc} crc={crc} {detail}"
        entry = {
            "case": "cjson-1.7.19 (zero flags)",
            "status": "AUTO_PASS",
            "units": len(res["units"]),
            "exports": len(res["exports"]),
            "runtime": res["runtime_modules"],
            "seconds": round(time.monotonic() - t0, 2),
        }
        results.append(entry)
        _print_case(entry, args.json)

        # 3. Lua 5.5.1 core (unmodified, zero flags) -> real exports + actionable computed-goto blocker + fail-closed build
        t0 = time.monotonic()
        src, rec, pkg = tmp / "lua_src", tmp / "lua_rec", tmp / "lua_pkg"
        _extract_flat(required_archives["lua"], _recipe_files("lua"), src)
        res = _import_json(src, "lua_fresh", rec, pkg)
        assert res["exports_placeholder"] is False, f"lua left TODO_SET_EXPORTS: {res}"
        assert "lua_newstate" in res["exports"] and "lua_pcallk" in res["exports"], f"lua missing core exports: {res['exports'][:10]}"
        kinds = [b["kind"] for b in res["blockers"]]
        guards = " ".join(b.get("preprocessor_guard", "") for b in res["blockers"])
        assert "computed_goto_extension" in kinds, f"lua expected computed_goto_extension blocker, got: {res['blockers']}"
        assert "LUA_USE_JUMPTABLE" in guards, f"lua expected LUA_USE_JUMPTABLE guard, got: {res['blockers']}"
        brc, _, _ = _build_and_check(rec, pkg)
        assert brc != 0, "lua without LUA_USE_JUMPTABLE=0 must fail closed on computed goto"
        entry = {
            "case": "lua-5.5.1 core (zero flags)",
            "status": "DIAGNOSED_FAIL_CLOSED",
            "units": len(res["units"]),
            "exports": len(res["exports"]),
            "blockers": kinds,
            "guard": guards,
            "seconds": round(time.monotonic() - t0, 2),
        }
        results.append(entry)
        _print_case(entry, args.json)

        # 4. Lua 5.5.1 core + explicit --define LUA_USE_JUMPTABLE=0 (from diagnostic) -> automatic build + blood check!
        t0 = time.monotonic()
        rec2, pkg2 = tmp / "lua_nojt_rec", tmp / "lua_nojt_pkg"
        res2 = _import_json(src, "lua_nojt", rec2, pkg2, ["--define", "LUA_USE_JUMPTABLE=0"])
        assert res2["exports_placeholder"] is False
        assert res2["blockers"] == [], f"lua_nojt unexpected blockers: {res2['blockers']}"
        for mod in ("control", "math", "text"):
            assert mod in res2["runtime_modules"], f"lua_nojt missing auto runtime {mod}: {res2['runtime_modules']}"
        brc2, crc2, detail2 = _build_and_check(rec2, pkg2)
        assert brc2 == 0 and crc2 == 0, f"lua_nojt build/check failed: brc={brc2} crc={crc2} {detail2}"
        entry = {
            "case": "lua-5.5.1 core (--define LUA_USE_JUMPTABLE=0)",
            "status": "AUTO_PASS",
            "units": len(res2["units"]),
            "exports": len(res2["exports"]),
            "runtime": res2["runtime_modules"],
            "seconds": round(time.monotonic() - t0, 2),
        }
        results.append(entry)
        _print_case(entry, args.json)

        # 5. SQLite 3.55.0 amalgamation (unmodified, zero flags) -> clean public sqlite3_* exports + sys/mman.h guard + fail-closed build
        t0 = time.monotonic()
        src, rec, pkg = tmp / "sqlite_src", tmp / "sqlite_rec", tmp / "sqlite_pkg"
        _extract_flat(required_archives["sqlite"], _recipe_files("sqlite"), src)
        res = _import_json(src, "sqlite_fresh", rec, pkg)
        assert res["exports_placeholder"] is False, f"sqlite left TODO_SET_EXPORTS: {res}"
        assert "sqlite3_open" in res["exports"] and "sqlite3_exec" in res["exports"] and "sqlite3_step" in res["exports"], f"sqlite missing public exports: {res['exports'][:10]}"
        assert "multiThreadedCheckMutex" not in res["exports"], "sqlite fallback exports leaked internal SQLITE_PRIVATE helper"
        kinds = [b["kind"] for b in res["blockers"]]
        guards = " ".join(b.get("preprocessor_guard", "") for b in res["blockers"])
        details = " ".join(b.get("detail", "") for b in res["blockers"])
        assert "unsupported_platform_header" in kinds, f"sqlite expected unsupported_platform_header, got: {res['blockers']}"
        assert "sys/mman.h" in details, f"sqlite expected sys/mman.h detail, got: {res['blockers']}"
        assert "SQLITE_OMIT_WAL" in guards, f"sqlite expected SQLITE_OMIT_WAL guard, got: {res['blockers']}"
        brc, _, _ = _build_and_check(rec, pkg)
        assert brc != 0, "sqlite unmodified must fail closed on missing sys/mman.h"
        entry = {
            "case": "sqlite-3.55.0 amalgamation (zero flags)",
            "status": "DIAGNOSED_FAIL_CLOSED",
            "units": len(res["units"]),
            "exports": len(res["exports"]),
            "blockers": kinds,
            "guard": guards,
            "seconds": round(time.monotonic() - t0, 2),
        }
        results.append(entry)
        _print_case(entry, args.json)

        # 6. Build-configuration file discovery (Makefile + CMakeLists.txt)
        t0 = time.monotonic()
        cfg_src = tmp / "cfg_src"
        cfg_src.mkdir()
        (cfg_src / "lib.h").write_text("int add_one(int x);\n")
        (cfg_src / "lib.c").write_text('#include "lib.h"\nint add_one(int x) { return x + 1; }\n')
        (cfg_src / "Makefile").write_text("all:\n\tcc -c lib.c\n")
        (cfg_src / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.16)\n")
        res_cfg = _import_json(cfg_src, "cfg_probe", tmp / "cfg_rec", tmp / "cfg_pkg")
        hints_joined = " ".join(res_cfg.get("build_config_hints", []))
        assert "Makefile" in hints_joined and "CMakeLists.txt" in hints_joined, f"missing build config hints: {res_cfg.get('build_config_hints')}"
        entry = {
            "case": "build-config hint discovery",
            "status": "PASS",
            "hints": len(res_cfg["build_config_hints"]),
            "detected": ["Makefile", "CMakeLists.txt"],
            "seconds": round(time.monotonic() - t0, 2),
        }
        results.append(entry)
        _print_case(entry, args.json)

    total_s = round(time.monotonic() - t_all, 2)
    if args.json:
        print(json.dumps({"ok": True, "seconds": total_s, "cases": results}, indent=2))
    else:
        auto_n = sum(1 for r in results if r["status"] == "AUTO_PASS")
        diag_n = sum(1 for r in results if r["status"] == "DIAGNOSED_FAIL_CLOSED")
        print(
            f"PASS fresh-import ({len(results)}/{len(results)} verified: "
            f"{auto_n} auto-built, {diag_n} diagnosed fail-closed, {len(results) - auto_n - diag_n} config check) in {total_s:.1f}s"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

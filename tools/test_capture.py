#!/usr/bin/env python3
"""Self-test suite for c2blood-cc, c2blood-ar, install.sh wrappers, and inputs.py schema: 2."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))

from common import Problem, sha
from inputs import Recipe

WRAPPER_CC = ROOT / "tools" / "wrappers" / "c2blood-cc"
WRAPPER_AR = ROOT / "tools" / "wrappers" / "c2blood-ar"
INSTALL_SH = ROOT / "install.sh"


def _clean_env(extra=None):
    env = dict(os.environ)
    for key in (
        "C2BLOOD_CAPTURE_DIR",
        "C2BLOOD_CAPTURE_ROOT",
        "C2BLOOD_REAL_CC",
        "C2BLOOD_REAL_AR",
    ):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _load_actions(cap_dir):
    actions_dir = cap_dir / "actions"
    files = sorted(actions_dir.glob("*.json"))
    return [json.loads(f.read_text(encoding="utf-8")) for f in files]


def _sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def test_passthrough():
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        (work / "hello.c").write_text("int add_one(int x) { return x + 1; }\n", encoding="utf-8")
        (work / "main.c").write_text(
            "int add_one(int);\nint main(void) { return add_one(41) == 42 ? 0 : 1; }\n",
            encoding="utf-8",
        )

        # Unset C2BLOOD_CAPTURE_DIR
        r1 = subprocess.run(
            [str(WRAPPER_CC), "-c", "hello.c", "-o", "hello.o"],
            cwd=work, env=_clean_env(), capture_output=True, text=True,
        )
        assert r1.returncode == 0, r1.stderr

        # Empty C2BLOOD_CAPTURE_DIR="" must also pass through silently
        r2 = subprocess.run(
            [str(WRAPPER_AR), "rcs", "libhello.a", "hello.o"],
            cwd=work, env=_clean_env({"C2BLOOD_CAPTURE_DIR": ""}), capture_output=True, text=True,
        )
        assert r2.returncode == 0, r2.stderr

        r3 = subprocess.run(
            [str(WRAPPER_CC), "main.c", "libhello.a", "-o", "app"],
            cwd=work, env=_clean_env(), capture_output=True, text=True,
        )
        assert r3.returncode == 0, r3.stderr
        assert subprocess.run([str(work / "app")], cwd=work).returncode == 0

        # Ensure zero capture artifacts were created anywhere in work
        names = {p.name for p in work.iterdir()}
        assert names == {"hello.c", "main.c", "hello.o", "libhello.a", "app"}, names

        # Verify symlink invocation on PATH skips self and finds real tool
        shim_dir = work / "shims"
        shim_dir.mkdir()
        (shim_dir / "cc").symlink_to(WRAPPER_CC)
        (shim_dir / "ar").symlink_to(WRAPPER_AR)
        path_env = _clean_env({"PATH": f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}"})
        r4 = subprocess.run(
            [str(shim_dir / "cc"), "-c", "hello.c", "-o", "hello2.o"],
            cwd=work, env=path_env, capture_output=True, text=True,
        )
        assert r4.returncode == 0, r4.stderr
        r5 = subprocess.run(
            [str(shim_dir / "ar"), "rcs", "libhello2.a", "hello2.o"],
            cwd=work, env=path_env, capture_output=True, text=True,
        )
        assert r5.returncode == 0, r5.stderr


def test_parallel_build_capture():
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        src = work / "src"
        bld = work / "build"
        cap = work / "capture"
        src.mkdir()
        bld.mkdir()

        (src / "shared.h").write_text("#define BASE_VAL 10\n", encoding="utf-8")
        for idx in range(6):
            (src / f"u{idx}.c").write_text(
                f'#include "shared.h"\nint fn_{idx}(void) {{ return BASE_VAL + {idx}; }}\n',
                encoding="utf-8",
            )
        decls = "\n".join(f"int fn_{idx}(void);" for idx in range(6))
        calls = " + ".join(f"fn_{idx}()" for idx in range(6))
        (src / "main.c").write_text(
            f"{decls}\nint main(void) {{ return ({calls}) == 75 ? 0 : 1; }}\n",
            encoding="utf-8",
        )

        env = _clean_env({"C2BLOOD_CAPTURE_DIR": str(cap)})

        def compile_unit(idx):
            res = subprocess.run(
                [str(WRAPPER_CC), "-I", "src", "-c", f"src/u{idx}.c", "-o", f"build/u{idx}.o"],
                cwd=work, env=env, capture_output=True, text=True,
            )
            assert res.returncode == 0, res.stderr

        # Parallel compiles
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(compile_unit, range(6)))

        # Compile main.c
        assert subprocess.run(
            [str(WRAPPER_CC), "-c", "src/main.c", "-o", "build/main.o"],
            cwd=work, env=env, capture_output=True, text=True,
        ).returncode == 0

        # Archive with standard POSIX/GNU option forms
        ar_forms = [
            (["rcs"], "build/libpart1.a", ["build/u0.o", "build/u1.o"]),
            (["-rcs"], "build/libpart2.a", ["build/u2.o", "build/u3.o"]),
            (["cr"], "build/libpart3.a", ["build/u4.o"]),
            (["q"], "build/libpart4.a", ["build/u5.o"]),
            (["r"], "build/libpart4.a", ["build/u5.o"]),
            (["-r", "-c", "-s"], "build/libpart5.a", ["build/u4.o", "build/u5.o"]),
        ]
        for flags, out_a, members in ar_forms:
            res = subprocess.run(
                [str(WRAPPER_AR), *flags, out_a, *members],
                cwd=work, env=env, capture_output=True, text=True,
            )
            assert res.returncode == 0, f"ar {flags} failed: {res.stderr}"

        # Link objects + archives
        res_link = subprocess.run(
            [
                str(WRAPPER_CC), "build/main.o", "build/libpart1.a",
                "build/libpart2.a", "build/libpart5.a", "-o", "build/app",
            ],
            cwd=work, env=env, capture_output=True, text=True,
        )
        assert res_link.returncode == 0, res_link.stderr
        assert subprocess.run([str(bld / "app")], cwd=work).returncode == 0

        # Also check preprocess (-E), assemble (-S), compile_and_link
        assert subprocess.run(
            [str(WRAPPER_CC), "-E", "-I", "src", "src/u0.c", "-o", "build/u0.i"],
            cwd=work, env=env, capture_output=True, text=True,
        ).returncode == 0
        assert subprocess.run(
            [str(WRAPPER_CC), "-S", "-I", "src", "src/u0.c", "-o", "build/u0.s"],
            cwd=work, env=env, capture_output=True, text=True,
        ).returncode == 0
        assert subprocess.run(
            [str(WRAPPER_CC), "-I", "src", "src/u0.c", "build/u1.o", "-c"],
            cwd=work, env=env, capture_output=True, text=True,
        ).returncode == 0
        (src / "solo.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
        assert subprocess.run(
            [str(WRAPPER_CC), "src/solo.c", "-o", "build/solo"],
            cwd=work, env=env, capture_output=True, text=True,
        ).returncode == 0

        # Verify session.json
        session = json.loads((cap / "session.json").read_text(encoding="utf-8"))
        assert session["schema"] == 1
        assert len(session["session_id"]) == 32
        int(session["session_id"], 16)
        assert session["status"] == "open"
        assert session["cwd"] == os.path.realpath(work)

        actions = _load_actions(cap)
        expected_total = 6 + 1 + len(ar_forms) + 1 + 4
        assert len(actions) == expected_total, (len(actions), expected_total)
        seqs = [a["seq"] for a in actions]
        assert seqs == list(range(1, expected_total + 1)), seqs

        for act in actions:
            assert act["schema"] == 1
            assert act["session_id"] == session["session_id"]
            assert act["exit"] == {"code": 0, "signal": None}
            assert "error" not in act

        # Verify compile actions and probed depfiles
        compiles = [a for a in actions if a["tool"] == "cc" and a["kind"] == "compile" and len(a["sources"]) == 1]
        assert len(compiles) == 8
        u_compiles = [a for a in compiles if os.path.basename(a["sources"][0]).startswith("u")]
        assert len(u_compiles) == 7
        for act in u_compiles:
            dep = act["depfile"]
            assert dep is not None and dep["origin"] == "probe", act
            dep_path = cap / dep["path"]
            assert dep_path.is_file()
            assert sha(dep_path) == dep["sha256"]
            assert "shared.h" in dep_path.read_text(encoding="utf-8")

        # Verify archive actions
        archives = [a for a in actions if a["tool"] == "ar"]
        assert len(archives) == len(ar_forms)
        for act, (_, out_a, members) in zip(archives, ar_forms):
            assert act["kind"] == "archive"
            assert act["outputs"] == [os.path.normpath(os.path.join(os.path.realpath(work), out_a))]
            expected_members = [os.path.normpath(os.path.join(os.path.realpath(work), m)) for m in members]
            assert act["archive_members"] == expected_members
            assert act["depfile"] is None

        # Verify link, preprocess, assemble, compile_and_link kinds
        kinds = {a["kind"] for a in actions}
        assert {"compile", "archive", "link", "preprocess", "assemble", "compile_and_link"} <= kinds
        link_act = next(a for a in actions if a["kind"] == "link")
        assert link_act["sources"] == []
        assert len(link_act["link_inputs"]) == 4
        assert link_act["outputs"] == [os.path.join(os.path.realpath(work), "build", "app")]

        # Pre-existing session.json must be preserved untouched
        prev_sid = session["session_id"]
        assert subprocess.run(
            [str(WRAPPER_CC), "-c", "src/u0.c", "-I", "src", "-o", "build/u0_again.o"],
            cwd=work, env=env, capture_output=True, text=True,
        ).returncode == 0
        session_after = json.loads((cap / "session.json").read_text(encoding="utf-8"))
        assert session_after["session_id"] == prev_sid


def test_depfile_build_vs_probe():
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        cap = work / "cap"
        (work / "inc.h").write_text("#define K 3\n", encoding="utf-8")
        (work / "extra.h").write_text("#define EXTRA_K 9\n", encoding="utf-8")
        (work / "a.c").write_text('#include "inc.h"\nint f(void){return K;}\n', encoding="utf-8")
        (work / "cond.c").write_text(
            '#ifdef NEED_EXTRA\n#include "extra.h"\n#else\n#define EXTRA_K 0\n#endif\n'
            "int g(void){return EXTRA_K;}\n",
            encoding="utf-8",
        )
        env = _clean_env({"C2BLOOD_CAPTURE_DIR": str(cap)})

        # 1. Explicit -MMD -MF custom.d -> origin: "build"
        r1 = subprocess.run(
            [str(WRAPPER_CC), "-MMD", "-MF", "custom.d", "-c", "a.c", "-o", "a1.o"],
            cwd=work, env=env, capture_output=True, text=True,
        )
        assert r1.returncode == 0, r1.stderr
        assert (work / "custom.d").is_file()

        # 2. Default -MMD (without -MF) -> a2.d -> origin: "build"
        r2 = subprocess.run(
            [str(WRAPPER_CC), "-MMD", "-c", "a.c", "-o", "a2.o"],
            cwd=work, env=env, capture_output=True, text=True,
        )
        assert r2.returncode == 0, r2.stderr
        assert (work / "a2.d").is_file()

        # 3. No -M* flags -> non-mutating, no a3.d written in work, origin: "probe"
        r3 = subprocess.run(
            [str(WRAPPER_CC), "-O2", "-g", "-Wall", "-c", "a.c", "-o", "a3.o"],
            cwd=work, env=env, capture_output=True, text=True,
        )
        assert r3.returncode == 0, r3.stderr
        assert not (work / "a3.d").exists()

        # 4. -Wp,-DNEED_EXTRA=1 preserved in -MM probe while -Wall stripped
        r4 = subprocess.run(
            [str(WRAPPER_CC), "-Wall", "-Wp,-DNEED_EXTRA=1", "-c", "cond.c", "-o", "cond.o"],
            cwd=work, env=env, capture_output=True, text=True,
        )
        assert r4.returncode == 0, r4.stderr

        a1, a2, a3, a4 = _load_actions(cap)
        assert a1["depfile"]["origin"] == "build"
        assert (cap / a1["depfile"]["path"]).read_bytes() == (work / "custom.d").read_bytes()
        assert a1["depfile"]["sha256"] == sha(work / "custom.d")

        assert a2["depfile"]["origin"] == "build"
        assert (cap / a2["depfile"]["path"]).read_bytes() == (work / "a2.d").read_bytes()

        assert a3["depfile"]["origin"] == "probe"
        assert "inc.h" in (cap / a3["depfile"]["path"]).read_text(encoding="utf-8")
        assert a3["depfile"]["sha256"] == sha(cap / a3["depfile"]["path"])

        assert a4["depfile"]["origin"] == "probe"
        assert "extra.h" in (cap / a4["depfile"]["path"]).read_text(encoding="utf-8")


def test_response_files_positive_and_negative():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        proj = base / "proj"
        outside = base / "outside"
        cap = base / "cap"
        proj.mkdir()
        outside.mkdir()
        (proj / "inc dir").mkdir()
        (proj / "inc dir" / "cfg.h").write_text("#define CFG_OK 1\n", encoding="utf-8")
        (proj / "rsp.c").write_text(
            '#include <string.h>\n'
            '#include "cfg.h"\n'
            'int main(void) {\n'
            '  const char *s1 = STR1;\n'
            '  const char *s2 = STR2;\n'
            '  const char *s3 = STR3;\n'
            '  if (CFG_OK != 1) return 1;\n'
            '  if (strcmp(s1, "hello world") != 0) return 2;\n'
            '  if (strcmp(s2, "dollar $HOME *") != 0) return 3;\n'
            '  if (strcmp(s3, "a b") != 0) return 4;\n'
            '  return 0;\n'
            '}\n',
            encoding="utf-8",
        )
        # Nested response files exercising single quotes, escaped double quotes,
        # escaped unquoted space, tabs/CRLF, and no shell/glob expansion.
        inner_bytes = (
            '-I"inc dir"\t-DSTR1="\\"hello world\\""\r\n'
            "-DSTR2='\"dollar $HOME *\"' "
            '-DSTR3=\\"a\\ b\\"\n'
        ).encode("utf-8")
        outer_bytes = b"@inner.rsp\n-c\nrsp.c\n-o\nrsp.o\n"
        (proj / "inner.rsp").write_bytes(inner_bytes)
        (proj / "outer.rsp").write_bytes(outer_bytes)

        env = _clean_env({
            "C2BLOOD_CAPTURE_DIR": str(cap),
            "C2BLOOD_CAPTURE_ROOT": str(proj),
        })
        r = subprocess.run(
            [str(WRAPPER_CC), "@outer.rsp"],
            cwd=proj, env=env, capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr

        # Link & execute compiled object to prove flags worked end-to-end
        r_link = subprocess.run(
            [str(WRAPPER_CC), "rsp.o", "-o", "rsp_app"],
            cwd=proj, env=env, capture_output=True, text=True,
        )
        assert r_link.returncode == 0, r_link.stderr
        assert subprocess.run([str(proj / "rsp_app")], cwd=proj).returncode == 0

        # Test @objs.rsp with c2blood-ar (use a portable mock ar since BSD ar
        # on macOS does not support @file while GNU/LLVM ar does).
        mock_ar = base / "mock_ar.sh"
        mock_ar.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        mock_ar.chmod(0o755)
        objs_rsp_bytes = b"rsp.o\n"
        (proj / "objs.rsp").write_bytes(objs_rsp_bytes)
        ar_rsp_env = _clean_env({
            "C2BLOOD_CAPTURE_DIR": str(cap),
            "C2BLOOD_CAPTURE_ROOT": str(proj),
            "C2BLOOD_REAL_AR": str(mock_ar),
        })
        r_ar = subprocess.run(
            [str(WRAPPER_AR), "rcs", "librsp.a", "@objs.rsp"],
            cwd=proj, env=ar_rsp_env, capture_output=True, text=True,
        )
        assert r_ar.returncode == 0, r_ar.stderr

        acts = _load_actions(cap)
        compile_act = acts[0]
        assert "error" not in compile_act
        assert compile_act["kind"] == "compile"
        assert compile_act["sources"] == [os.path.join(os.path.realpath(proj), "rsp.c")]
        assert compile_act["outputs"] == [os.path.join(os.path.realpath(proj), "rsp.o")]
        snaps = compile_act["response_snapshots"]
        assert len(snaps) == 2
        assert snaps[0]["token"] == "@outer.rsp"
        assert snaps[0]["sha256"] == _sha_bytes(outer_bytes)
        assert snaps[1]["token"] == "@inner.rsp"
        assert snaps[1]["sha256"] == _sha_bytes(inner_bytes)
        assert (cap / "response" / snaps[0]["sha256"]).read_bytes() == outer_bytes
        assert (cap / "response" / snaps[1]["sha256"]).read_bytes() == inner_bytes
        assert compile_act["depfile"]["origin"] == "probe"
        assert "cfg.h" in (cap / compile_act["depfile"]["path"]).read_text(encoding="utf-8")

        ar_act = acts[2]
        assert ar_act["tool"] == "ar" and ar_act["kind"] == "archive"
        assert ar_act["archive_members"] == [os.path.join(os.path.realpath(proj), "rsp.o")]
        assert len(ar_act["response_snapshots"]) == 1
        assert ar_act["response_snapshots"][0]["sha256"] == _sha_bytes(objs_rsp_bytes)

        # Negative response-file cases -> every single one must record error: "E_RESPONSE_FILE"
        (outside / "secret.rsp").write_text("-DFOO=1\n", encoding="utf-8")
        (proj / "sym_escape.rsp").symlink_to(outside / "secret.rsp")
        (proj / "sym_dir").symlink_to(outside)
        (proj / "oversize.rsp").write_bytes(b" " * (1024 * 1024 + 16))
        for k in range(5):
            (proj / f"chunk{k}.rsp").write_bytes(b" " * (900 * 1024))
        (proj / "total_big.rsp").write_text(
            " ".join(f"@chunk{k}.rsp" for k in range(5)) + "\n", encoding="utf-8"
        )
        (proj / "cyc_a.rsp").write_text("@cyc_b.rsp\n", encoding="utf-8")
        (proj / "cyc_b.rsp").write_text("@cyc_a.rsp\n", encoding="utf-8")
        for depth in range(9):
            nxt = f"@deep_{depth + 1}.rsp\n" if depth < 8 else "-DOK=1\n"
            (proj / f"deep_{depth}.rsp").write_text(nxt, encoding="utf-8")
        (proj / "many_toks.rsp").write_text(" ".join(["-DOK=1"] * 4097) + "\n", encoding="utf-8")
        (proj / "nul.rsp").write_bytes(b"-DOK=1\0\n")
        (proj / "bad_sq.rsp").write_text("-DFOO='unterminated\n", encoding="utf-8")
        (proj / "bad_dq.rsp").write_text('-DFOO="unterminated\n', encoding="utf-8")

        bad_cases = [
            ("escape_dotdot", "@../outside/secret.rsp"),
            ("symlink_file", "@sym_escape.rsp"),
            ("symlink_dir", "@sym_dir/secret.rsp"),
            ("oversize_file", "@oversize.rsp"),
            ("oversize_total", "@total_big.rsp"),
            ("cyclic", "@cyc_a.rsp"),
            ("too_deep", "@deep_0.rsp"),
            ("too_many_tokens", "@many_toks.rsp"),
            ("nul_byte", "@nul.rsp"),
            ("bad_single_quote", "@bad_sq.rsp"),
            ("bad_double_quote", "@bad_dq.rsp"),
        ]
        # Use a harmless mock real tool so clang itself doesn't spin on cyclic/huge rsp files
        mock_cc = base / "mock_cc.sh"
        mock_cc.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        mock_cc.chmod(0o755)
        bad_env = _clean_env({
            "C2BLOOD_CAPTURE_DIR": str(cap),
            "C2BLOOD_CAPTURE_ROOT": str(proj),
            "C2BLOOD_REAL_CC": str(mock_cc),
        })
        for label, rsp_arg in bad_cases:
            before = len(_load_actions(cap))
            subprocess.run(
                [str(WRAPPER_CC), rsp_arg, "-c", "rsp.c", "-o", "rsp.o"],
                cwd=proj, env=bad_env, capture_output=True, text=True,
            )
            after_acts = _load_actions(cap)
            assert len(after_acts) == before + 1, label
            last = after_acts[-1]
            assert last.get("error") == "E_RESPONSE_FILE", f"{label}: expected E_RESPONSE_FILE, got {last}"
            assert last["depfile"] is None, f"{label}: probe should not run after rsp error"


def test_exit_codes_and_signals():
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        cap = work / "cap"
        (work / "broken.c").write_text("int broken(void) { return ???; }\n", encoding="utf-8")
        env = _clean_env({"C2BLOOD_CAPTURE_DIR": str(cap)})

        direct = subprocess.run(
            ["clang", "-c", "broken.c", "-o", "broken.o"],
            cwd=work, env=_clean_env(), capture_output=True, text=True,
        )
        wrapped = subprocess.run(
            [str(WRAPPER_CC), "-c", "broken.c", "-o", "broken.o"],
            cwd=work, env=env, capture_output=True, text=True,
        )
        assert direct.returncode != 0
        assert wrapped.returncode == direct.returncode
        assert "error:" in wrapped.stderr

        # Signal termination fidelity
        sig_tool = work / "die_term.sh"
        sig_tool.write_text("#!/bin/sh\nkill -TERM $$\n", encoding="utf-8")
        sig_tool.chmod(0o755)
        sig_env = _clean_env({
            "C2BLOOD_CAPTURE_DIR": str(cap),
            "C2BLOOD_REAL_CC": str(sig_tool),
        })
        res_sig = subprocess.run(
            [str(WRAPPER_CC), "-c", "broken.c"],
            cwd=work, env=sig_env, capture_output=True, text=True,
        )
        assert res_sig.returncode in (-signal.SIGTERM, 128 + signal.SIGTERM), res_sig.returncode

        acts = _load_actions(cap)
        assert len(acts) == 2
        assert acts[0]["exit"] == {"code": direct.returncode, "signal": None}
        assert acts[0]["depfile"] is None
        assert acts[1]["exit"] == {"code": None, "signal": int(signal.SIGTERM)}


def _write_recipe(root, data):
    (root / "recipe.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return root / "recipe.json"


def _expect_problem(fn, substr, label):
    try:
        fn()
    except Problem as err:
        assert substr in str(err), f"{label}: expected {substr!r} in {str(err)!r}"
    else:
        raise AssertionError(f"{label}: expected Problem({substr!r})")


def test_inputs_schema2_and_native_staging():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "demo"
        src = root / "src"
        gen_dir = src / "__generated"
        gen_dir.mkdir(parents=True)

        (src / "a.c").write_text('#include "__generated/cfg.h"\nint answer(void){return GEN_VAL;}\n', encoding="utf-8")
        (src / "extra_only.h").write_text("#define EXTRA_OVERLAY 1\n", encoding="utf-8")
        (src / "pub.h").write_text("int answer(void);\n", encoding="utf-8")
        (src / "f1.h").write_text("#define F1 1\n", encoding="utf-8")
        (src / "f2.h").write_text("#define F2 2\n", encoding="utf-8")

        gen_hdr = gen_dir / "cfg.h"
        gen_hdr.write_text("#define GEN_VAL 42\n", encoding="utf-8")
        gen_src = gen_dir / "helper.c"
        gen_src.write_text("int gen_helper(void){return 7;}\n", encoding="utf-8")
        gen_macros = gen_dir / "macros.json"
        gen_macros.write_text(json.dumps({"schema": 1, "macros": []}) + "\n", encoding="utf-8")

        patch_file = root / "patch.json"
        patch_file.write_text(json.dumps([{
            "file": "__generated/cfg.h",
            "before": "#define GEN_VAL 42",
            "after": "#define GEN_VAL 99",
            "reason": "translated-only override test",
        }]) + "\n", encoding="utf-8")

        base_v2 = {
            "schema": 2,
            "package": "demo",
            "files": ["a.c", "pub.h"],
            "units": [{
                "name": "a",
                "path": "a.c",
                "include_paths": [{"path": "u_inc", "kind": "idirafter"}],
                "forced_includes": [
                    {"path": "f1.h", "kind": "include"},
                    {"path": "f2.h", "kind": "imacros"},
                    {"path": "f1.h", "kind": "include"},
                ],
                "macro_ops": [
                    {"op": "define", "name": "UNIT_M", "value": "5"},
                    {"op": "undefine", "name": "TOP_M"},
                ],
            }],
            "includes": ["legacy_inc"],
            "include_paths": [
                {"path": "p_i", "kind": "i"},
                {"path": "p_sys", "kind": "system"},
                {"path": "p_q", "kind": "quote"},
                {"path": "p_after", "kind": "idirafter"},
            ],
            "forced_includes": [
                {"path": "f1.h", "kind": "include"},
                {"path": "f1.h", "kind": "include"},
            ],
            "macro_ops": [
                {"op": "define", "name": "TOP_M", "value": 1},
                {"op": "undefine", "name": "OLD_M"},
            ],
            "public_headers": ["pub.h"],
            "generated": [
                {
                    "path": "src/__generated/cfg.h",
                    "origin": "build/cfg.h",
                    "root": "build",
                    "kind": "header",
                    "sha256": sha(gen_hdr),
                },
                {
                    "path": "src/__generated/helper.c",
                    "origin": "build/helper.c",
                    "root": "build",
                    "kind": "source",
                    "sha256": sha(gen_src),
                },
                {
                    "path": "src/__generated/macros.json",
                    "origin": "recover",
                    "root": "src/__generated",
                    "kind": "macro_constants",
                    "sha256": sha(gen_macros),
                },
            ],
            "macro_recovery": "explicit",
            "auto_layouts": True,
            "stack_size": 131072,
            "extra": ["extra_only.h"],
            "patches": ["patch.json"],
            "exports": ["answer"],
            "runtime": ["core"],
        }

        manifest = _write_recipe(root, base_v2)
        rec = Recipe("demo", path=manifest)
        assert rec.schema == 2
        assert rec.stack_size == 131072
        assert rec.macro_recovery == "explicit"
        assert rec.auto_layouts is True
        assert rec.public_headers == ["pub.h"]
        assert len(rec.generated) == 3

        # Wave 3A: schema: 2 dl_symbols / dl_plugins + dl / os_process RuntimeRegistry & popen_stub rules
        dl_v2 = json.loads(json.dumps(base_v2))
        dl_v2["runtime"] = ["core", "dl", "os_process"]
        dl_v2["dl_symbols"] = ["answer", "answer"]
        dl_v2["dl_plugins"] = {"math_plugin": ["answer"]}
        dl_rec = Recipe("demo", path=_write_recipe(root, dl_v2))
        assert dl_rec.dl_symbols == ["answer"]
        assert dl_rec.dl_plugins == {"math_plugin": ["answer"]}
        assert dl_rec.runtime_plan["caps"] == [".Process"]
        assert "popen_stub.blood" in dl_rec.runtime_plan["stubs"]
        assert not dl_rec.runtime_plan["downgrade_calls"]
        assert "popen_stub.blood" not in rec.runtime_plan["stubs"]

        # Verify unit options preserve exact order and repeated forced_includes without dedup
        unit_name, unit_path, unit_opts, _ = rec.units[0]
        assert unit_name == "unit_a" and unit_path == "a.c"
        assert unit_opts == [
            "-Ilegacy_inc",
            "-Ip_i", "-isystem", "p_sys", "-iquote", "p_q", "-idirafter", "p_after",
            "-include", "f1.h", "-include", "f1.h",
            "-DTOP_M=1", "-UOLD_M",
            "-idirafter", "u_inc",
            "-include", "f1.h", "-imacros", "f2.h", "-include", "f1.h",
            "-DUNIT_M=5", "-UTOP_M",
        ], unit_opts

        # Native staging (translated=False) preserves unmodified src/__generated/ while
        # skipping extra overlays and patches!
        native_dest = Path(td) / "stage_native"
        rec.stage(native_dest, translated=False)
        assert (native_dest / "__generated" / "cfg.h").read_text(encoding="utf-8") == "#define GEN_VAL 42\n"
        assert (native_dest / "__generated" / "helper.c").is_file()
        assert not (native_dest / "extra_only.h").exists()

        # Translated staging (translated=True) applies extra and patches
        trans_dest = Path(td) / "stage_trans"
        rec.stage(trans_dest, translated=True)
        assert (trans_dest / "__generated" / "cfg.h").read_text(encoding="utf-8") == "#define GEN_VAL 99\n"
        assert (trans_dest / "extra_only.h").is_file()

        # Tampered generated file must fail with E_GENERATED_FILE
        gen_hdr.write_text("#define GEN_VAL 0\n", encoding="utf-8")
        _expect_problem(
            lambda: rec.stage(Path(td) / "stage_bad", translated=False),
            "E_GENERATED_FILE",
            "tampered generated file",
        )
        gen_hdr.write_text("#define GEN_VAL 42\n", encoding="utf-8")

        # Negative schema: 2 validation matrix
        def check_bad(mutator, code, label):
            cand = json.loads(json.dumps(base_v2))
            mutator(cand)
            bad_path = _write_recipe(root, cand)
            _expect_problem(lambda: Recipe("demo", path=bad_path), code, label)

        check_bad(lambda d: d.__setitem__("defines", {"X": "1"}), "E_RECIPE", "top-level defines+macro_ops")
        check_bad(lambda d: d["units"][0].__setitem__("defines", {"X": "1"}), "E_RECIPE", "unit defines+macro_ops")
        check_bad(lambda d: d.__setitem__("stack_size", 32768), "E_RECIPE", "stack_size too small")
        check_bad(lambda d: d.__setitem__("stack_size", 67108864 + 4096), "E_RECIPE", "stack_size too large")
        check_bad(lambda d: d.__setitem__("stack_size", 65537), "E_RECIPE", "stack_size unaligned")
        check_bad(lambda d: d.__setitem__("stack_size", True), "E_RECIPE", "stack_size bool")
        check_bad(lambda d: d.__setitem__("stack_size", "65536"), "E_RECIPE", "stack_size str")
        check_bad(lambda d: d["generated"][0].__setitem__("path", "src/cfg.h"), "E_RECIPE", "generated outside dir")
        check_bad(lambda d: d["generated"][0].__setitem__("path", "__generated/cfg.h"), "E_RECIPE", "generated missing src/")
        check_bad(lambda d: d["generated"][0].__setitem__("path", "src/__generated_x/cfg.h"), "E_RECIPE", "generated prefix spoof")
        check_bad(lambda d: d["generated"][0].__setitem__("path", "src/__generated/../cfg.h"), "unsafe path", "generated traversal")
        check_bad(lambda d: d["generated"][0].__setitem__("kind", "object"), "E_RECIPE", "bad generated kind")
        check_bad(lambda d: d["generated"][0].__setitem__("sha256", "not-hex"), "E_RECIPE", "bad generated sha256")
        check_bad(lambda d: d["include_paths"][0].__setitem__("kind", "bogus"), "E_RECIPE", "bad include_paths kind")
        check_bad(lambda d: d["forced_includes"][0].__setitem__("kind", "pre"), "E_RECIPE", "bad forced_includes kind")
        check_bad(lambda d: d["macro_ops"][0].__setitem__("op", "set"), "E_RECIPE", "bad macro_ops op")
        check_bad(lambda d: d["macro_ops"][1].__setitem__("value", "1"), "E_RECIPE", "undefine with value")
        check_bad(lambda d: d.__setitem__("macro_recovery", "auto"), "E_RECIPE", "bad macro_recovery")
        check_bad(lambda d: d.__setitem__("auto_layouts", 1), "E_RECIPE", "bad auto_layouts")
        check_bad(lambda d: d.__setitem__("dl_symbols", ["1bad"]), "E_RECIPE", "bad dl_symbols ident")
        check_bad(lambda d: d.__setitem__("dl_plugins", {"": ["answer"]}), "E_RECIPE", "empty dl_plugins key")
        check_bad(lambda d: d.__setitem__("dl_plugins", {"p": ["1bad"]}), "E_RECIPE", "bad dl_plugins ident")
        check_bad(lambda d: d.__setitem__("schema", 3), "E_SCHEMA", "unsupported schema 3")
        check_bad(
            lambda d: d.update({"schema": 1, "macro_ops": []}),
            "E_RECIPE",
            "schema 1 rejects schema 2 top-level key",
        )
        # Schema 1 rejects schema 2 unit-level key
        v1_bad_unit = {
            "schema": 1,
            "package": "demo",
            "files": ["a.c"],
            "units": [{"name": "a", "path": "a.c", "forced_includes": [{"path": "f1.h", "kind": "include"}]}],
            "exports": ["answer"],
            "runtime": ["core"],
        }
        bad_u = _write_recipe(root, v1_bad_unit)
        _expect_problem(lambda: Recipe("demo", path=bad_u), "E_RECIPE", "schema 1 rejects unit forced_includes")


def _host_target():
    sys_name = platform.system()
    mach = platform.machine()
    if sys_name == "Darwin":
        return "macos-arm64"
    if sys_name == "Linux":
        return "linux-arm64" if mach in ("aarch64", "arm64") else "linux-x86_64"
    return None


def test_install_sh_wrappers():
    target = _host_target()
    if target is None:
        return
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        mock_bin = work / "c2blood_mock"
        mock_bin.write_text(
            '#!/bin/sh\nif [ "$1" = "--version" ]; then echo "0.3.0-test"; exit 0; fi\nexit 0\n',
            encoding="utf-8",
        )
        mock_bin.chmod(0o755)

        for with_wrappers in (True, False):
            tag = "with_wrappers" if with_wrappers else "legacy_only"
            rel_dir = work / f"rel_{tag}"
            pkg_root = work / f"pkg_{tag}" / f"c2blood-0.3.0-{target}"
            inst_dir = work / f"inst_{tag}"
            rel_dir.mkdir()
            pkg_root.mkdir(parents=True)

            shutil.copyfile(mock_bin, pkg_root / "c2blood")
            (pkg_root / "c2blood").chmod(0o755)
            if with_wrappers:
                shutil.copyfile(WRAPPER_CC, pkg_root / "c2blood-cc")
                shutil.copyfile(WRAPPER_AR, pkg_root / "c2blood-ar")
                (pkg_root / "c2blood-cc").chmod(0o755)
                (pkg_root / "c2blood-ar").chmod(0o755)

            tar_name = f"c2blood-0.3.0-{target}.tar.gz"
            tar_path = rel_dir / tar_name
            with tarfile.open(tar_path, "w:gz") as tf:
                tf.add(pkg_root, arcname=pkg_root.name)
            (rel_dir / "SHA256SUMS").write_text(f"{sha(tar_path)}  {tar_name}\n", encoding="utf-8")

            res = subprocess.run(
                ["sh", str(INSTALL_SH), "--from-dir", str(rel_dir), "--dir", str(inst_dir)],
                cwd=work, env=_clean_env(), capture_output=True, text=True,
            )
            assert res.returncode == 0, f"{tag}: {res.stderr}\n{res.stdout}"
            assert (inst_dir / "c2blood").is_file()
            assert stat.S_IMODE((inst_dir / "c2blood").stat().st_mode) == 0o755
            if with_wrappers:
                for w in ("c2blood-cc", "c2blood-ar"):
                    wp = inst_dir / w
                    assert wp.is_file() and not wp.is_symlink(), f"missing {w}"
                    assert stat.S_IMODE(wp.stat().st_mode) == 0o755
            else:
                assert not (inst_dir / "c2blood-cc").exists()
                assert not (inst_dir / "c2blood-ar").exists()


def main():
    tests = [
        test_passthrough,
        test_parallel_build_capture,
        test_depfile_build_vs_probe,
        test_response_files_positive_and_negative,
        test_exit_codes_and_signals,
        test_inputs_schema2_and_native_staging,
        test_install_sh_wrappers,
    ]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"ALL {len(tests)} CAPTURE & SCHEMA-2 TESTS PASSED")


if __name__ == "__main__":
    main()

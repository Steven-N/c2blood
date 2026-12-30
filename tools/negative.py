"""Public-interface failure and publication tests in a throwaway project."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from common import BUILD, ENV, ROOT, TOOLS, Problem, hashes, run, save_json
from inputs import require

CASES = [
    ("syntax", "int answer( {", "error:"),
    ("assembly", 'int answer(int i){ __asm__(""); return i; }', "inline assembly"),
    ("function", "extern int absent(int); int answer(int i){return absent(i);}", "unresolved function absent"),
    ("global", "extern int missing; int answer(int i){return missing+i;}", "unresolved global missing"),
    ("address", "extern int cb(void); int (*fn)(void)=cb; int answer(int i){return fn()+i;}", "unresolved callback cb"),
    ("computed-goto", "int answer(int i){void *a=&&end;goto *a; end:return i;}", "address of a label"),
    ("tls", "_Thread_local int x; int answer(int i){return x+i;}", "thread-local"),
    ("pragma", "#pragma pack(2)\nstruct X{char a; int b;}; int answer(int x){return sizeof(struct X);}", "pragma pack"),
    ("aligned", "int x __attribute__((aligned(64))); int answer(int i){return i;}", "alignment"),
    ("complex-ldouble", "int answer(int i){_Complex long double x=i;return (int)__real__ x;}", "unsupported type"),
    ("atomic-ldouble-off", "int answer(int i){_Atomic(long double) x=i;return (int)x;}", "unsupported type"),
    ("jump-status", "#include <setjmp.h>\nint answer(int i){jmp_buf b;if(setjmp(b)!=2)return 2;return i;}", "not alone in an if"),
    ("vector", "typedef int v4 __attribute__((vector_size(16))); int answer(int i){return sizeof(v4);}", "unsupported type"),
    ("vla-effect", "int answer(int n){int a[n++];a[0]=1;return a[0]+n;}", "variable array bound"),
    ("vla-shadow", "int answer(int n){{int n=2; int a[n];a[0]=1;return a[0];}}", "ambiguous variable array bound"),
    ("vla-pointer", "int answer(int n, int (*a)[n]){return a[1][0];}", "nested variable array"),
    ("zero-layout", "int a[0]; int answer(int i){return sizeof(a);}", "invalid or oversized"),
    ("jump-expression", "#include <setjmp.h>\nint answer(int i){jmp_buf b;return setjmp(b)+i;}", "not alone in an if"),
    ("old-call", "int f(); int answer(int i){return f(i);} int f(int i,int j){return i+j;}", "fixed parameters"),
    ("private-machine", "extern unsigned long long mem_len(void);int answer(int i){return (int)mem_len()+i;}", "unresolved function mem_len"),
    ("atomic", "int answer(int i){return __atomic_load_n(&i,__ATOMIC_RELAXED);}", "atomic operations"),
    ("unsequenced", "int answer(int i){return i++ + i++;}", "unsequenced"),
    ("sync", "int answer(int i){__sync_synchronize();return i;}", "unsupported builtin"),
    ("dynamic-object-size", "int answer(int i){char buf[16];return __builtin_dynamic_object_size(buf,0)+i;}", "unsupported builtin"),
    ("object-size", "int answer(int i){char buf[16];return __builtin_object_size(buf,0)+i;}", "unsupported builtin"),
    ("checked-copy", "int answer(int i){char b[4];__builtin___memcpy_chk(b,&i,4,3);return b[0];}", "unsupported builtin"),
    ("weakref", 'static int helper(void) __attribute__((weakref("target"))); int answer(int i){return helper ? helper() : i;}', "E_UNSUPPORTED"),
    ("huge-frame", "int answer(int i){int b[5000000];b[0]=3;return i+b[0];}", "static frame exceeds"),
    ("unknown-init", "int answer(int i){int x=__builtin_bit_cast(int,1.0f);return x+i;}", "expression of kind other"),
    ("mode", "typedef int tiny __attribute__((mode(QI)));int answer(int i){return (tiny)i;}", "unsupported declaration"),
    ("undefined-static", "static int f(int);int answer(int i){return f(i);}", "undefined-internal"),
    ("vla-sizeof", "int answer(int n){int a[n];return (int)sizeof(a);}", "sizeof on a variable-length array"),
    ("vla-param", "int answer(int n, int a[n]){return a[0];}", "erased VLA parameter"),
    ("asm-r2", 'int answer(int x){asm volatile("" : "+r"(x) :: "memory"); return x;}', "inline assembly"),
    ("missing-export", "int other(int i){return i;}", "missing declared exports"),
    ("bad-wrapper", "int answer(int x, int y){return x+y;}", "api.blood"),
]

# Malformed `pub const var_*` runtime address literals that strict `link` parsing
# (§3.1 `parse_var_address`) must reject fail-closed with `E_LINK_SYNTAX`, never `0u32`.
INVALID_VAR_ADDR_CASES = [
    ("var-addr-symbolic", "namespace rt\npub const var_bad: u32 = rt.RT_ERRNO_LO\n"),
    ("var-addr-empty-hex", "namespace rt\npub const var_bad: u32 = 0x\n"),
    ("var-addr-decimal", "namespace rt\npub const var_bad: u32 = 12\n"),
    ("var-addr-above-range", "namespace rt\npub const var_bad: u32 = 0x10000u32\n"),
    ("var-addr-below-range", "namespace rt\npub const var_bad: u32 = 0x0fffu32\n"),
    ("var-addr-missing-suffix", "namespace rt\npub const var_bad: u32 = 0x1000\n"),
]


def check_invalid_var_addresses(cli, work_dir, env, passes):
    """Verify `c2blood link` rejects malformed `pub const var_*` addresses with E_LINK_SYNTAX."""
    link_dir = work_dir / "link-var-check"
    link_dir.mkdir(parents=True, exist_ok=True)
    units_file = link_dir / "units.txt"
    units_file.write_text("")
    rt_dir = link_dir / "rt"
    rt_dir.mkdir(exist_ok=True)
    bad_rt = rt_dir / "bad_var.blood"
    for name, content in INVALID_VAR_ADDR_CASES:
        bad_rt.write_text(content)
        child = subprocess.run(
            [cli, "link", str(link_dir), str(units_file)],
            cwd=BUILD,
            env={**env, "C2BLOOD_RUNTIME": str(rt_dir)},
            capture_output=True,
            text=True,
            timeout=60,
        )
        require(
            child.returncode > 0 and "E_LINK_SYNTAX" in child.stderr and "Traceback" not in child.stderr,
            f"{name} expected link failure containing 'E_LINK_SYNTAX': {child.returncode} {child.stderr[:700]}",
        )
        passes.append(name)


def check():
    with tempfile.TemporaryDirectory(prefix="strict with spaces ", dir=BUILD) as temp:
        p = Path(temp)
        for name in ("compiler", "runtime", "include", "tools", "notices", "tests/harness",
                     "recipes/answer", "recipes/lz4", "catalog/packages/answer"):
            shutil.copytree(ROOT / name, p / name)
        for f in ["c2blood", "dev", "sources.lock.json"]:
            shutil.copy2(ROOT / f, p)
        pkg = p / "catalog/packages/answer"
        (pkg / "handwritten.txt").write_text("preserve this")
        env = dict(ENV, C2BLOOD_BLOOD=TOOLS["blood"], C2BLOOD_CLANG=TOOLS["clang"])
        cli = str(p / "c2blood")
        dev_cli = str(p / "dev")
        run([cli, "build", "answer"], cwd=BUILD, env=env)
        good = hashes(pkg)
        passes = []
        source = p / "recipes/answer/src/answer.c"
        text = source.read_text()
        manifest = p / "recipes/answer/recipe.json"
        original_manifest = manifest.read_bytes()
        m = json.loads(original_manifest)

        def bad(name, message, args=("build", "answer"), override=None, prog=None):
            child = subprocess.run([prog or cli, *args], cwd=BUILD, env={**env, **(override or {})},
                                   capture_output=True, text=True, timeout=60)
            require(child.returncode > 0 and message in child.stderr and "Traceback" not in child.stderr,
                    f"{name} expected failure containing {message!r}: {child.returncode} {child.stderr[:700]}")
            require(hashes(pkg) == good, f"{name}: damaged previous package")
            passes.append(name)

        unrelated = pkg / "generated/unrelated"
        unrelated.mkdir()
        bad("empty-unowned-directory", "unrelated directory")
        require(unrelated.is_dir(), "lost empty directory")
        unrelated.rmdir()
        for name, invalid, diagnostic in CASES:
            source.write_text(invalid)
            bad(name, diagnostic)
        source.write_text(text)
        for name, c, reason in [
                ("duplicate", "int answer(int i){return i;}", "duplicate definition"),
                ("conflicting", "extern double answer(double); double bar(void){return answer(1.2);}", "incompatible signatures")]:
            (source.parent / "two.c").write_text(c)
            save_json(manifest, dict(m, files=["answer.c", "two.c"],
                                     units=m["units"] + [{"path": "two.c"}]))
            bad(name, reason)
        for name, first, second in [
                ("var-mismatch", "extern double x; int answer(int i){return x+i;}", "int x=43;"),
                ("array-mismatch", "extern int x[2]; int answer(int i){return x[1]+i;}", "int x[1]={43};"),
                ("record-mismatch", "struct Pt{int x,y;};extern struct Pt p;int answer(int i){return p.y+i;}",
                 "struct Pt{char tag;double y;};struct Pt p={0,1.5};"),
                ("pointed-record-mismatch", "struct P{int x;};extern int f(struct P *);int answer(int i){struct P p={i};return f(&p);}",
                 "struct P{int x,y;}; int f(struct P *p){return p->y;}"),
                ("nested-record-mismatch", "struct N{int x;};struct P{struct N *n;};extern int f(struct P*);int answer(int i){return f(0);}",
                 "struct N{double x;};struct P{struct N *n;};int f(struct P *p){return p!=0;}"),
                ("arg-mismatch", "extern int f(unsigned); int answer(int i){return f(i);}", "int f(void *p){return p!=0;}"),
                ("pointer-mismatch", "extern int *ptr; int answer(int i){return ptr[i];}", "unsigned ptr=4;")]:
            source.write_text(first)
            (source.parent / "two.c").write_text(second)
            bad(name, "incompatible signatures")
        source.write_text(text)
        for field, value, reason in [
                ("source", False, "invalid identifier"),
                ("unknown", True, "unknown keys"),
                ("units", [{"path":"answer.c"}, {"path":"answer.c"}], "duplicate unit"),
                ("files", ["../answer.c"], "unsafe path"),
                ("includes", ["/outside"], "unsafe path"),
                ("flags", ["-include"], "unsupported compiler flag"),
                ("defines", {"X": "$(false)"}, "invalid value"),
                ("runtime", ["core", "network"], "unknown runtime"),
                ("patches", ["absent.json"], "absent.json"),
                ("layouts", ["../escape.h"], "unsafe path"),
                ("single_threaded_atomics", "yes", "must be boolean"),
                ("package", "../../x", "invalid identifier")]:
            save_json(manifest, dict(m, **{field: value}))
            bad("unsafe-" + field, reason)
        save_json(manifest, dict(m, layouts=["absent.h"]))
        bad("missing-layout", "missing layout header")
        manifest.write_text('{"package":"answer","package":"twice"}')
        bad("duplicate-key", "duplicate key")
        manifest.write_text('{"package":}')
        bad("invalid-json", "invalid JSON")
        manifest.write_bytes(original_manifest)
        source.write_text(text.replace("{4, 7}", "{5, 7}"))
        bad("stale-test", "out of date", ("test", "answer"))
        source.write_text(text)
        for f in ["../escape", "/forbidden", "foo/generated/bad", ""]:
            bad("output-" + f, "unsafe path", ("build", "answer", "--out", f))
        outside = p / "must not be included.h"
        outside.write_text("#define SECRET 88")
        source.write_text(f'#define HEADER "{outside}"\n#include HEADER\nint answer(int i){{return SECRET;}}')
        bad("include-escape", "file not found")
        source.write_text(text)
        bad("missing-clang", "missing tool", override={"C2BLOOD_CLANG": str(p / "no-tool")})
        bad("missing-blood", "missing tool", override={"C2BLOOD_BLOOD": str(p / "no-tool")})
        bad("failed-clang", "exited 1", override={"C2BLOOD_CLANG": shutil.which("false") or "/usr/bin/false"})
        (p / ".local/inputs/lz4-1.10.0.tar.gz").write_bytes(b"damaged")
        bad("bad-pin", "SHA-256 mismatch", ("build", "lz4"))
        lock = p / "sources.lock.json"
        original_lock = lock.read_bytes()
        for name, data, msg in [
                ("invalid-lock", ["not a lock"], "nonempty object"),
                ("invalid-hash", {"lz4-1.10.0": dict(json.loads(original_lock)["lz4-1.10.0"], sha256=42)},
                 "invalid SHA-256")]:
            save_json(lock, data)
            bad(name, msg, ("build", "lz4"))
        lock.write_bytes(original_lock)
        exports = p / ".local/exports"
        exports.mkdir()
        # The translated copy sees only an exact, documented substitution.
        # Verify both a successful change to the image and rejected edits.
        save_json(manifest, dict(m, patches=["values.json"]))
        patch = manifest.parent / "values.json"
        note = dict(file="answer.c", before="{4, 7}", after="{5, 7}", reason="exercise patch staging")
        for name, edit, diagnostic in [
                ("bad-patch", dict(note, after=9), "must be strings"),
                ("unmatched-patch", dict(note, before="oops"), "one exact match"),
                ("missing-reason", dict(note, reason="   "), "expected a reason")]:
            save_json(patch, [edit])
            bad(name, diagnostic)
        source.write_text(text + "\n/* aaa */\n")
        save_json(patch, [dict(note, before="aa")])
        bad("overlapping-patch", "one exact match")
        source.write_text(text)
        save_json(patch, [note])
        run([cli, "build", "answer", "--out", "patched copy"], cwd=BUILD, env=env)
        copy = exports / "patched copy"
        before_image = json.loads((pkg / "generated/provenance.json").read_text())["image_sha256"]
        after = json.loads((copy / "generated/provenance.json").read_text())
        require(before_image != after["image_sha256"] and "values.json" in after["patches"]
                and hashes(pkg) == good and source.read_text() == text, "patch leaked or was ignored")
        api = copy / "api.blood"
        api.write_text(api.read_text().replace("== 42", "== 49"))
        run(["blood", "--db", p / ".local/patch-db", "test", "."], cwd=copy,
            env={"BLOOD_NO_VERDICT_CACHE": "1"})
        # Explicit opt-in single_threaded_atomics lowers 1/2/4/8-byte scalar C11/_Atomic/RMW/CAS
        # (including binary64 `_Atomic(long double)`) while still rejecting non-scalar and _Complex _Atomic.
        save_json(manifest, dict(m, single_threaded_atomics=True))
        for name, invalid, diagnostic in [
                ("sta-atomic-struct", "struct P { int a, b; }; int answer(int i){ _Atomic(struct P) x; (void)x; return i; }", "unsupported type"),
                ("sta-atomic-complex-ldouble", "int answer(int i){ _Atomic(_Complex long double) x = i; (void)x; return i; }", "unsupported type")]:
            source.write_text(invalid)
            bad(name, diagnostic)
        source.write_text(
            "#include <stdatomic.h>\n"
            "static atomic_int st_cell = ATOMIC_VAR_INIT(0);\n"
            "static int st_exp = 0;\n"
            "static _Atomic(long double) st_ld = ATOMIC_VAR_INIT(0.0L);\n"
            "static long double st_ld_exp = 0.0L;\n"
            "int answer(int i){\n"
            "  atomic_store(&st_cell, i);\n"
            "  int prev = atomic_fetch_add(&st_cell, 5);\n"
            "  st_exp = i + 5;\n"
            "  int ok = atomic_compare_exchange_strong(&st_cell, &st_exp, i + 10);\n"
            "  atomic_store(&st_ld, (long double)i + 0.5L);\n"
            "  long double ld_prev = atomic_exchange(&st_ld, (long double)i + 3.5L);\n"
            "  st_ld_exp = (long double)i + 1.0L;\n"
            "  int ld_fail = atomic_compare_exchange_strong(&st_ld, &st_ld_exp, (long double)i + 99.5L);\n"
            "  int ld_ok = atomic_compare_exchange_strong(&st_ld, &st_ld_exp, (long double)i + 10.5L);\n"
            "  long double ld_now = atomic_load(&st_ld);\n"
            "  if (ld_fail || !ld_ok || ld_prev != (long double)i + 0.5L || ld_now != (long double)i + 10.5L) return -200;\n"
            "  return prev + (ok ? atomic_load(&st_cell) : -100);\n"
            "}\n"
        )
        run([cli, "build", "answer", "--out", "sta copy"], cwd=BUILD, env=env)
        sta_copy = exports / "sta copy"
        sta_prov = json.loads((sta_copy / "generated/provenance.json").read_text())
        require(sta_prov.get("single_threaded_atomics") is True, "missing single_threaded_atomics provenance")
        sta_api = sta_copy / "api.blood"
        sta_api.write_text(sta_api.read_text().replace("== 42", "== 14"))
        run(["blood", "--db", p / ".local/sta-db", "test", "."], cwd=sta_copy,
            env={"BLOOD_NO_VERDICT_CACHE": "1"})
        passes.append("single-threaded-atomics")
        passes.append("sta-atomic-ldouble")
        source.write_text(text)
        manifest.write_bytes(original_manifest)
        # Strict `link` parser rejects malformed `pub const var_*` literal addresses fail-closed (§3.1).
        check_invalid_var_addresses(cli, p / ".local/tmp", env, passes)
        require(hashes(pkg) == good, "link var_* address checks modified package")
        bad("nested-output", "inside a package", ("build", "answer", "--out", "patched copy/nested"))
        bad("wrong-output-owner", "different package", ("build", "lz4", "--out", "patched copy"))
        (exports / "stray").mkdir()
        (exports / "stray" / "notes").write_text("keep")
        bad("non-package-export", "non-package", ("build", "answer", "--out", "stray"))
        nested = source.parent / "include" / "nested.h"
        nested.parent.mkdir()
        nested.write_text("#define C2BLOOD_NESTED 1")
        save_json(manifest, dict(m, files=["*"]))
        run([cli, "build", "answer", "--out", "local wildcard"], cwd=BUILD, env=env)
        provenance = json.loads((exports / "local wildcard/generated/provenance.json").read_text())
        require("include/nested.h" in provenance["inputs"], "local wildcard missed a nested input")
        (source.parent / "linked.c").symlink_to(source)
        save_json(manifest, dict(m, files=["answer.c", "linked.c"]))
        bad("source-symlink", "unsafe symlink")
        manifest.write_bytes(original_manifest)
        (source.parent / "linked.c").unlink()
        other = p / "private recipes"
        (p / "recipes").rename(other)
        (p / "recipes").symlink_to(other, target_is_directory=True)
        bad("recipes-base-symlink", "unsafe symlink")
        (p / "recipes").unlink()
        other.rename(p / "recipes")
        (exports / "escape").symlink_to(pkg, target_is_directory=True)
        bad("symlink", "unsafe symlink", ("build", "answer", "--out", "escape"))
        # Exercise the standalone replay entry, before it stages any inputs.
        parked = p / ".local/previous-exports"
        exports.rename(parked)
        off_limits = p / "forbidden output"
        off_limits.mkdir()
        exports.symlink_to(off_limits, target_is_directory=True)
        bad("export-root-symlink", "unsafe symlink", ("build", "answer", "--out", "here"))
        attempt = subprocess.run([sys.executable, "-B", p / "tools/conformance.py", "3"],
                                 cwd=BUILD, env=env, capture_output=True, text=True, timeout=30)
        require(attempt.returncode > 0 and "unsafe symlink" in attempt.stderr and
                "Traceback" not in attempt.stderr and not any(off_limits.iterdir()),
                f"replay wrote outside its root or failed unclearly: {attempt.stderr[:400]}")
        passes.append("replay-export-symlink")
        exports.unlink()
        parked.rename(exports)
        # Exercise external workspace scaffolding (init), --dest builds, and external safety checks.
        ext = p / ".local/tmp/ext workspace"
        ext.mkdir(parents=True)
        run([cli, "init", "greet"], cwd=ext, env=env)
        run([cli, "analyze", "./ports/greet"], cwd=ext, env=env)
        ext_b1 = json.loads(run([cli, "build", "./ports/greet", "--dest", "./packages/greet", "--json"], cwd=ext, env=env).decode())
        run([cli, "verify", "./ports/greet", "--dest", "./packages/greet"], cwd=ext, env=env)
        ext_t = json.loads(run([cli, "test", "./ports/greet", "--dest", "./packages/greet", "--json"], cwd=ext, env=env).decode())
        require("passed=1 failed=0" in ext_t["blood_tests"], f"external init test failed: {ext_t}")
        ext_b2 = json.loads(run([cli, "build", "./ports/greet", "--dest", "./packages/greet", "--json"], cwd=ext, env=env).decode())
        require(ext_b1["tree_sha256"] == ext_b2["tree_sha256"], "external rebuild was nondeterministic")
        (ext / "stray").mkdir()
        (ext / "stray/note.txt").write_text("keep")
        (ext / "linkdest").symlink_to(ext / "packages/greet", target_is_directory=True)
        for name, cmd, needle in [
                ("external-no-dest", ("build", "./ports/greet"), "requires --dest"),
                ("dest-and-out", ("build", "./ports/greet", "--dest", "./packages/greet", "--out", "x"), "cannot combine"),
                ("dest-repo-internal", ("build", "./ports/greet", "--dest", str(p / "compiler/bad")), "c2blood repository"),
                ("dest-generated", ("build", "./ports/greet", "--dest", "./packages/greet/generated/bad"), "inside generated"),
                ("dest-nested-pkg", ("build", "./ports/greet", "--dest", "./packages/greet/sub"), "inside a package"),
                ("dest-non-package", ("build", "./ports/greet", "--dest", "./stray"), "non-package destination"),
                ("dest-symlink", ("build", "./ports/greet", "--dest", "./linkdest"), "unsafe symlink"),
                ("init-existing", ("init", "greet"), "non-package destination")]:
            attempt = subprocess.run([cli, *cmd], cwd=ext, env=env, capture_output=True, text=True, timeout=60)
            require(attempt.returncode > 0 and needle in attempt.stderr and "Traceback" not in attempt.stderr,
                    f"{name}: expected {needle!r}, got {attempt.returncode}: {attempt.stderr[:500]}")
            passes.append(name)
        # A fake Clang announces actual translation and then blocks on its input.
        # Kill only the child process group we just created.
        sleep_bin = shutil.which("sleep") or "/bin/sleep"
        stop = p / "pause"
        stop.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo test; exit; fi\n'
                        f'echo ready > "$HOME/marker"\nexec {sleep_bin} 45\n')
        stop.chmod(0o700)
        child = subprocess.Popen([cli, "build", "answer"], cwd=BUILD, start_new_session=True,
                                 env=dict(env, C2BLOOD_CLANG=str(stop)), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
        try:
            until = time.monotonic() + 20
            while not (p / ".local/home/marker").exists():
                require(child.poll() is None and time.monotonic() < until, "interruption marker missing")
                time.sleep(0.025)
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGTERM)
            child.communicate(timeout=5)
        require(child.returncode and hashes(pkg) == good, "interruption damaged previous package")
        passes.append("interrupted")
        run(["blood", "--db", p / ".local/verify-db", "test", "."], cwd=pkg, env={"BLOOD_NO_VERDICT_CACHE": "1"})
        run([cli, "build", "answer"], cwd=BUILD, env=env)
        require(hashes(pkg) == good, "regeneration changed a wrapper or an unrelated file")
        # Exercise standalone installation (`./dev install`) and isolated binary execution
        # with no c2blood checkout, no C2BLOOD_HOME, and an unrelated working directory.
        solo_bin_dir = p / ".local/tmp/standalone bin"
        mit_notice = p / "notices/MIT.txt"
        mit_orig = mit_notice.read_bytes()
        mit_notice.write_bytes(mit_orig + b"\n")
        bad("stale-assets-install", "embedded asset content mismatch",
            ("install", "--dir", str(solo_bin_dir)), prog=dev_cli)
        mit_notice.write_bytes(mit_orig)
        inst = json.loads(run([dev_cli, "install", "--dir", str(solo_bin_dir)], cwd=BUILD, env=env).decode())
        solo_bin = Path(inst["binary"])
        require(solo_bin.is_file() and not solo_bin.is_symlink() and os.access(solo_bin, os.X_OK),
                f"installed binary invalid: {inst}")
        solo_state = p / ".local/tmp/standalone state"
        solo_work = p / ".local/tmp/standalone work"
        solo_home = p / ".local/tmp/standalone home"
        solo_work.mkdir(parents=True)
        solo_home.mkdir(parents=True)
        solo_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(solo_home),
            "C2BLOOD_BLOOD": TOOLS["blood"],
            "C2BLOOD_CLANG": TOOLS["clang"],
            "C2BLOOD_STATE": str(solo_state),
            "LC_ALL": env["LC_ALL"],
        }
        require(inst["version"] in run([str(solo_bin), "--version"], cwd=solo_work, env=solo_env).decode(),
                "standalone --version mismatch")
        require("c2blood" in run([str(solo_bin), "--help"], cwd=solo_work, env=solo_env).decode(),
                "standalone --help mismatch")
        run([str(solo_bin), "init", "solo"], cwd=solo_work, env=solo_env)
        run([str(solo_bin), "analyze", "./ports/solo"], cwd=solo_work, env=solo_env)
        solo_b = json.loads(run([str(solo_bin), "build", "./ports/solo", "--dest", "./packages/solo", "--json"],
                                cwd=solo_work, env=solo_env).decode())
        run([str(solo_bin), "verify", "./ports/solo", "--dest", "./packages/solo"], cwd=solo_work, env=solo_env)
        solo_t = json.loads(run([str(solo_bin), "test", "./ports/solo", "--dest", "./packages/solo", "--json"],
                                cwd=solo_work, env=solo_env).decode())
        require("passed=1 failed=0" in solo_t["blood_tests"], f"standalone test failed: {solo_t}")
        # Confirm standalone binary output matches checkout build byte-for-byte on generated files.
        checkout_dest = solo_work / "packages/solo_checkout"
        run([cli, "build", str(solo_work / "ports/solo"), "--dest", str(checkout_dest)], cwd=solo_work, env=env)
        solo_gen = {k: v for k, v in hashes(solo_work / "packages/solo/generated").items() if k != "provenance.json"}
        chk_gen = {k: v for k, v in hashes(checkout_dest / "generated").items() if k != "provenance.json"}
        require(solo_gen == chk_gen, "standalone generated files differed from checkout build")
        solo_prov = json.loads((solo_work / "packages/solo/generated/provenance.json").read_text())
        chk_prov = json.loads((checkout_dest / "generated/provenance.json").read_text())
        require(solo_prov["headers"] == chk_prov["headers"] and solo_prov["image_sha256"] == chk_prov["image_sha256"]
                and solo_prov["compiler"] == inst["sha256"] and solo_b["image_sha256"] == chk_prov["image_sha256"],
                "standalone provenance metadata mismatch")
        # Exercise a pinned .tar.gz archive + sibling sources.lock.json in standalone mode (offline).
        import hashlib, io, tarfile
        mini_recipe = solo_work / "mini_recipe"
        mini_recipe.mkdir()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            c_bytes = b"int mini_add(int a, int b) { return a + b; }\n"
            info = tarfile.TarInfo("mini-1.0/mini.c")
            info.size = len(c_bytes)
            tf.addfile(info, io.BytesIO(c_bytes))
        archive_bytes = buf.getvalue()
        (solo_state / "inputs").mkdir(parents=True, exist_ok=True)
        (solo_state / "inputs/mini-1.0.tar.gz").write_bytes(archive_bytes)
        save_json(mini_recipe / "sources.lock.json", {
            "mini-1.0": {
                "url": "https://example.invalid/mini-1.0.tar.gz",
                "root": "mini-1.0",
                "sha256": hashlib.sha256(archive_bytes).hexdigest(),
                "verification": "synthetic offline standalone test archive",
            }
        })
        save_json(mini_recipe / "recipe.json", {
            "package": "mini",
            "namespace": "mini",
            "source": "mini-1.0",
            "files": ["mini.c"],
            "units": [{"path": "mini.c"}],
            "exports": ["mini_add"],
            "runtime": ["core"],
        })
        run([str(solo_bin), "fetch", str(mini_recipe)], cwd=solo_work, env=solo_env)
        run([str(solo_bin), "build", str(mini_recipe), "--dest", str(solo_work / "packages/mini")],
            cwd=solo_work, env=solo_env)
        run([str(solo_bin), "verify", str(mini_recipe), "--dest", str(solo_work / "packages/mini")],
            cwd=solo_work, env=solo_env)
        # Exercise per-unit incremental cache: hit/miss, single-unit edit, #if macro-only header
        # invalidation, flag invalidation, shadowing header invalidation, and corruption recovery.
        cache_recipe = solo_work / "cache_recipe"
        (cache_recipe / "src/inc1").mkdir(parents=True)
        (cache_recipe / "src/inc2").mkdir(parents=True)
        (cache_recipe / "src/inc2/cfg.h").write_text("#define MODE 0\n")
        (cache_recipe / "src/u1.c").write_text('#include "cfg.h"\n#if MODE\nint u1(void) { return 10; }\n#else\nint u1(void) { return 1; }\n#endif\n')
        (cache_recipe / "src/u2.c").write_text('#include "cfg.h"\nint u2(void) { return 2; }\n')
        cache_manifest = {
            "package": "cached",
            "namespace": "cached",
            "files": ["u1.c", "u2.c", "inc1/*", "inc2/*"],
            "includes": ["inc1", "inc2"],
            "units": [{"path": "u1.c"}, {"path": "u2.c"}],
            "exports": ["u1", "u2"],
            "runtime": ["core"],
        }
        (cache_recipe / "src/inc1/keep.h").write_text("/* placeholder */\n")
        save_json(cache_recipe / "recipe.json", cache_manifest)
        cache_dest = solo_work / "packages/cached"
        c_cold = json.loads(run([str(solo_bin), "build", str(cache_recipe), "--dest", str(cache_dest), "--phases"],
                                cwd=solo_work, env=solo_env).decode())
        require(c_cold["cache"] == {"hits": 0, "misses": 2}, f"expected cold cache 0/2: {c_cold['cache']}")
        cold_tree = c_cold["result"]["tree_sha256"]
        c_warm = json.loads(run([str(solo_bin), "build", str(cache_recipe), "--dest", str(cache_dest), "--phases"],
                                cwd=solo_work, env=solo_env).decode())
        require(c_warm["cache"] == {"hits": 2, "misses": 0} and c_warm["result"]["tree_sha256"] == cold_tree,
                f"warm cache mismatch: {c_warm}")
        # Edit only u2.c -> 1 hit (u1.c), 1 miss (u2.c).
        (cache_recipe / "src/u2.c").write_text('#include "cfg.h"\nint u2(void) { return 22; }\n')
        c_one = json.loads(run([str(solo_bin), "build", str(cache_recipe), "--dest", str(cache_dest), "--phases"],
                               cwd=solo_work, env=solo_env).decode())
        require(c_one["cache"] == {"hits": 1, "misses": 1} and c_one["result"]["tree_sha256"] != cold_tree,
                f"single-unit edit cache mismatch: {c_one}")
        # Edit #if macro-only header cfg.h -> 0 hits, 2 misses.
        (cache_recipe / "src/inc2/cfg.h").write_text("#define MODE 1\n")
        c_hdr = json.loads(run([str(solo_bin), "build", str(cache_recipe), "--dest", str(cache_dest), "--phases"],
                               cwd=solo_work, env=solo_env).decode())
        require(c_hdr["cache"] == {"hits": 0, "misses": 2} and "10" in (cache_dest / "generated/code_unit_u1.blood").read_text(),
                f"macro-only header invalidation failed: {c_hdr}")
        # Add shadowing header in earlier -I dir inc1/ -> 0 hits, 2 misses.
        (cache_recipe / "src/inc1/cfg.h").write_text("#define MODE 0\n")
        c_shd = json.loads(run([str(solo_bin), "build", str(cache_recipe), "--dest", str(cache_dest), "--phases"],
                               cwd=solo_work, env=solo_env).decode())
        require(c_shd["cache"] == {"hits": 0, "misses": 2}, f"shadowing header invalidation failed: {c_shd}")
        # Corrupt every cached unit.blood -> automatic recovery, matches --no-cache build.
        for f in (solo_state / "cache/units").rglob("unit.blood"):
            f.write_text("CORRUPTED CACHE ENTRY")
        c_rec = json.loads(run([str(solo_bin), "build", str(cache_recipe), "--dest", str(cache_dest), "--phases"],
                               cwd=solo_work, env=solo_env).decode())
        c_nc = json.loads(run([str(solo_bin), "build", str(cache_recipe), "--dest", str(cache_dest), "--no-cache", "--phases"],
                              cwd=solo_work, env=solo_env).decode())
        require(c_rec["cache"] == {"hits": 0, "misses": 2} and c_nc["cache"] == {"hits": 0, "misses": 2}
                and c_rec["result"]["tree_sha256"] == c_nc["result"]["tree_sha256"],
                f"corrupted cache recovery failed: {c_rec} vs {c_nc}")
        # Repo-only dev commands are not exposed on standalone installed c2blood,
        # and internal `_dev` dispatch refuses cleanly outside a checkout.
        job_fail = subprocess.run([str(solo_bin), "job"], cwd=solo_work, env=solo_env,
                                  capture_output=True, text=True, timeout=30)
        require(job_fail.returncode == 2 and "unrecognized subcommand" in job_fail.stderr
                and "Traceback" not in job_fail.stderr,
                f"standalone job did not fail as unknown command: {job_fail.returncode} {job_fail.stderr[:400]}")
        passes.append("standalone-unknown-job")
        cons_fail = subprocess.run([str(solo_bin), "consumer", "sql", "sqlite"], cwd=solo_work, env=solo_env,
                                   capture_output=True, text=True, timeout=30)
        require(cons_fail.returncode == 2 and "unrecognized subcommand" in cons_fail.stderr
                and "Traceback" not in cons_fail.stderr,
                f"standalone consumer did not fail as unknown command: {cons_fail.returncode} {cons_fail.stderr[:400]}")
        passes.append("standalone-unknown-consumer")
        dev_fail = subprocess.run([str(solo_bin), "_dev", "job"], cwd=solo_work, env=solo_env,
                                  capture_output=True, text=True, timeout=30)
        require(dev_fail.returncode > 0 and "requires a c2blood repository checkout" in dev_fail.stderr
                and "Traceback" not in dev_fail.stderr,
                f"standalone _dev job did not refuse cleanly: {dev_fail.returncode} {dev_fail.stderr[:400]}")
        passes.append("standalone-checkout-only")
        return {"passed": len(passes), "cases": passes, "failed": 0, "post_failure_test": "passed",
                "isolated_patch_test": "passed", "nested_wildcard_test": "passed",
                "external_init_test": "passed", "standalone_binary_test": "passed",
                "unit_cache_test": "passed", "link_var_addr_test": "passed"}


if __name__ == "__main__":
    print(json.dumps(check()))

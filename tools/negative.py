"""Public-interface failure and publication tests in a throwaway project."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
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
    ("extended", "int answer(int i){long double x=i;return x;}", "unsupported type"),
    ("extended-read", "union U{long double x;}; int answer(union U *p){return p->x;}", "unsupported type"),
    ("jump-status", "#include <setjmp.h>\nint answer(int i){jmp_buf b;if(setjmp(b)!=2)return 2;return i;}", "not alone in an if"),
    ("vector", "typedef int v4 __attribute__((vector_size(16))); int answer(int i){return sizeof(v4);}", "unsupported type"),
    ("vla-effect", "int answer(int n){int a[n++];a[0]=1;return a[0]+n;}", "variable array bound"),
    ("vla-shadow", "int answer(int n){{int n=2; int a[n];a[0]=1;return a[0];}}", "ambiguous variable array bound"),
    ("vla-pointer", "int answer(int n, int (*a)[n]){return a[1][0];}", "nested variable array"),
    ("zero-layout", "int a[0]; int answer(int i){return sizeof(a);}", "invalid or oversized"),
    ("jump-expression", "#include <setjmp.h>\nint answer(int i){jmp_buf b;return setjmp(b)+i;}", "not alone in an if"),
    ("missing-export", "int other(int i){return i;}", "missing declared exports"),
    ("bad-wrapper", "int answer(int x, int y){return x+y;}", "api.blood"),
]


def check():
    with tempfile.TemporaryDirectory(prefix="strict with spaces ", dir=BUILD) as temp:
        p = Path(temp)
        for name in ("compiler", "runtime", "include", "tools", "notices", "recipes/answer",
                     "recipes/lz4", "catalog/packages/answer"):
            shutil.copytree(ROOT / name, p / name)
        for f in ["c2blood", "sources.lock.json"]:
            shutil.copy2(ROOT / f, p)
        pkg = p / "catalog/packages/answer"
        (pkg / "handwritten.txt").write_text("preserve this")
        env = dict(ENV, C2BLOOD_BLOOD=TOOLS["blood"], C2BLOOD_CLANG=TOOLS["clang"])
        cli = str(p / "c2blood")
        run([cli, "build", "answer"], cwd=BUILD, env=env)
        good = hashes(pkg)
        passes = []
        source = p / "recipes/answer/src/answer.c"
        text = source.read_text()
        manifest = p / "recipes/answer/recipe.json"
        original_manifest = manifest.read_bytes()
        m = json.loads(original_manifest)

        def bad(name, message, args=("build", "answer"), override=None):
            child = subprocess.run([cli, *args], cwd=BUILD, env={**env, **(override or {})},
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
        for field, value, reason in [
                ("files", ["../answer.c"], "unsafe path"),
                ("includes", ["/outside"], "unsafe path"),
                ("flags", ["-include"], "unsupported compiler flag"),
                ("defines", {"X": "$(false)"}, "invalid value"),
                ("runtime", ["core", "network"], "unknown runtime"),
                ("patches", ["absent.json"], "absent.json"),
                ("package", "../../x", "invalid identifier")]:
            save_json(manifest, dict(m, **{field: value}))
            bad("unsafe-" + field, reason)
        manifest.write_bytes(original_manifest)
        for f in ["../escape", "/forbidden"]:
            bad("output-" + f, "unsafe path", ("build", "answer", "--out", f))
        outside = p / "must not be included.h"
        outside.write_text("#define SECRET 88")
        source.write_text(f'#define HEADER "{outside}"\n#include HEADER\nint answer(int i){{return SECRET;}}')
        bad("include-escape", "file not found")
        source.write_text(text)
        bad("missing-clang", "missing tool", override={"C2BLOOD_CLANG": str(p / "no-tool")})
        bad("missing-blood", "missing tool", override={"C2BLOOD_BLOOD": str(p / "no-tool")})
        bad("failed-clang", "exited 1", override={"C2BLOOD_CLANG": "/usr/bin/false"})
        (p / ".local/inputs/lz4-1.10.0.tar.gz").write_bytes(b"damaged")
        bad("bad-pin", "SHA-256 mismatch", ("build", "lz4"))
        exports = p / ".local/exports"
        exports.mkdir()
        (exports / "escape").symlink_to(pkg, target_is_directory=True)
        bad("symlink", "unsafe symlink", ("build", "answer", "--out", "escape"))
        # A fake Clang announces actual translation and then blocks on its input.
        # Kill only the child process group we just created.
        stop = p / "pause"
        stop.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo test; exit; fi\n'
                        'echo ready > "$HOME/marker"\nexec /bin/sleep 45\n')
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
        return {"passed": len(passes), "cases": passes, "failed": 0, "post_failure_test": "passed"}


if __name__ == "__main__":
    print(json.dumps(check()))

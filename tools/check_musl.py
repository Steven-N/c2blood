#!/usr/bin/env python3
"""Independent differential oracles for qualified vendored musl 1.2.6 modules.

Stage 1: fnmatch (`runtime/musl/1.2.6/src/regex/fnmatch.c`)
  Compares host-native clang (ASan + UBSan) compilation of the exact vendored
  `fnmatch.c` against `c2blood`-translated packages across `--opt 0`, `--opt 3`,
  `debug_safety: true`, and `alloc_canary: true`.

Stage 2: getopt / getopt_long (`runtime/musl/1.2.6/src/misc/getopt{,_long}.c`)
  Compares host-native clang (ASan + UBSan) compilation of the exact vendored
  `getopt.c` and `getopt_long.c` against `c2blood`-translated multi-TU packages
  across all three legitimate diagnostic sinks (`capture`, `stdio`, `os_stdio`
  under `Stdio.Capture`), plus `--opt 0/3`, `prune_unexported`, `debug_safety`,
  `alloc_canary`, weak alias identity (`&optreset == &__optreset`,
  `getopt == __posix_getopt`), `optarg` borrowed-pointer identity, and exact
  stderr diagnostic byte equality.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
MUSL_DIR = ROOT / "runtime" / "musl" / "1.2.6"
LOCK_FILE = ROOT / "sources.lock.json"
MANIFEST_FILE = MUSL_DIR / "MANIFEST.json"

FNM_PATHNAME = 0x1
FNM_NOESCAPE = 0x2
FNM_PERIOD = 0x4
FNM_LEADING_DIR = 0x8
FNM_CASEFOLD = 0x10

MODE_GETOPT = 0
MODE_POSIX_GETOPT = 1
MODE_GETOPT_LONG = 2
MODE_GETOPT_LONG_ONLY = 3
MODE_MULTI_TU = 4

ERRNO_ZERO = 0
ERRNO_EILSEQ = 1
ERRNO_OTHER = 2


def find_blood():
    env_blood = os.environ.get("C2BLOOD_BLOOD")
    if env_blood and Path(env_blood).is_file():
        return env_blood
    for cand in (
        Path.home() / ".blood" / "bin" / "blood",
        Path("/usr/local/bin/blood"),
    ):
        if cand.is_file():
            return str(cand)
    return "blood"


def find_c2blood():
    cand = ROOT / ".local" / "bin" / "c2blood"
    if cand.is_file():
        return str(cand)
    return str(ROOT / "c2blood")


def run_checked(cmd, *, cwd=None, env=None, input_bytes=None, timeout=180):
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed (rc={proc.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{proc.stdout.decode('utf-8', 'replace')}\n"
            f"stderr:\n{proc.stderr.decode('utf-8', 'replace')}"
        )
    return proc


def verify_musl_manifest():
    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    if "musl-1.2.6" not in lock:
        raise RuntimeError("missing musl-1.2.6 entry in sources.lock.json")
    manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
    if manifest.get("schema") != 1 or manifest.get("version") != "1.2.6":
        raise RuntimeError("invalid runtime/musl/1.2.6/MANIFEST.json header")
    if manifest["tarball"]["sha256"] != lock["musl-1.2.6"]["sha256"]:
        raise RuntimeError("MANIFEST.json tarball sha256 disagrees with sources.lock.json")
    files = manifest.get("files", {})
    if "MANIFEST.json" in files:
        raise RuntimeError("MANIFEST.json must not include itself in its digest table")
    on_disk = sorted(
        p.relative_to(MUSL_DIR).as_posix()
        for p in MUSL_DIR.rglob("*")
        if p.is_file() and p.name != "MANIFEST.json"
    )
    if on_disk != sorted(files.keys()):
        raise RuntimeError(f"MANIFEST.json file set mismatch: disk={on_disk} manifest={sorted(files.keys())}")
    for rel, meta in files.items():
        raw = (MUSL_DIR / rel).read_bytes()
        got = hashlib.sha256(raw).hexdigest()
        if got != meta["sha256"] or len(raw) != meta["bytes"]:
            raise RuntimeError(f"MANIFEST.json digest/size mismatch for {rel}")
    return len(files)


def build_fnmatch_cases():
    """Return deterministic list of (flags, pat_bytes, str_bytes) tuples."""
    cases = []

    def add(flags, pat, text):
        pb = pat.encode("utf-8") if isinstance(pat, str) else pat
        tb = text.encode("utf-8") if isinstance(text, str) else text
        cases.append((flags, pb, tb))

    # 1. Empty, literals, wildcards, sea-of-stars
    for pat, text in [
        ("", ""),
        ("", "a"),
        ("a", ""),
        ("a", "a"),
        ("a", "b"),
        ("hello", "hello"),
        ("hello", "hell"),
        ("hello", "hello!"),
        ("*", ""),
        ("*", "a"),
        ("*", "hello/world"),
        ("**", ""),
        ("**", "abc"),
        ("a*", "a"),
        ("a*", "abcdef"),
        ("a*", "b"),
        ("*z", "z"),
        ("*z", "xyz"),
        ("*z", "xyza"),
        ("a*z", "az"),
        ("a*z", "abcz"),
        ("a*z", "abczz"),
        ("a*z", "abczx"),
        ("a*b*c*d*e", "abcde"),
        ("a*b*c*d*e", "aXXbYYcZZdWWe"),
        ("a*b*c*d*e", "aXXbYYcZZdWW"),
        ("a*b*c", "abbbbc"),
        ("*a*b*c*", "xxayybzzcww"),
        ("*a*a*a*a*b", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
        ("*a*a*a*a*b", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaab"),
        ("?", ""),
        ("?", "a"),
        ("?", "ab"),
        ("???", "abc"),
        ("???", "ab"),
        ("a?c", "abc"),
        ("a?c", "a/c"),
        ("a?*c", "abXYc"),
        ("a?*c", "ac"),
    ]:
        add(0, pat, text)

    # 2. Bracket expressions, ranges, negation, literal ']' and '-', malformed brackets
    for pat, text in [
        ("[abc]", "a"),
        ("[abc]", "b"),
        ("[abc]", "c"),
        ("[abc]", "d"),
        ("[abc]", ""),
        ("[!abc]", "a"),
        ("[!abc]", "d"),
        ("[^abc]", "a"),
        ("[^abc]", "d"),
        ("[]a]", "]"),
        ("[]a]", "a"),
        ("[]a]", "b"),
        ("[!]]", "]"),
        ("[!]]", "x"),
        ("[^]]", "]"),
        ("[^]]", "x"),
        ("[-a]", "-"),
        ("[-a]", "a"),
        ("[-a]", "b"),
        ("[a-]", "-"),
        ("[a-]", "a"),
        ("[a-]", "b"),
        ("[a-z]", "a"),
        ("[a-z]", "m"),
        ("[a-z]", "z"),
        ("[a-z]", "A"),
        ("[a-z]", "0"),
        ("[z-a]", "m"),
        ("[z-a]", "a"),
        ("[z-a]", "z"),
        ("[0-9a-fA-F]", "9"),
        ("[0-9a-fA-F]", "d"),
        ("[0-9a-fA-F]", "F"),
        ("[0-9a-fA-F]", "g"),
        ("[a-c-e]", "-"),
        ("[a-c-e]", "b"),
        ("[a-c-e]", "e"),
        ("[abc", "[abc"),
        ("[abc", "a"),
        ("[!", "[!"),
        ("[", "["),
        ("[]", "[]"),
        ("[]", "]"),
        ("[[:alpha:]", "[[:alpha:]"),
        ("a[b-d]*[x-z]", "ac123y"),
        ("a[b-d]*[x-z]", "ae123y"),
    ]:
        add(0, pat, text)

    # 3. POSIX character classes
    for cls, yes_chars, no_chars in [
        ("alpha", ["a", "Z"], ["0", " ", "!"]),
        ("digit", ["0", "5", "9"], ["a", " ", "/"]),
        ("alnum", ["a", "Z", "7"], [" ", "_", "-"]),
        ("xdigit", ["0", "9", "a", "f", "A", "F"], ["g", "G", " "]),
        ("space", [" ", "\t", "\n", "\r"], ["a", "0", "!"]),
        ("blank", [" ", "\t"], ["\n", "a"]),
        ("upper", ["A", "M", "Z"], ["a", "0", "!"]),
        ("lower", ["a", "m", "z"], ["A", "0", "!"]),
        ("punct", ["!", ".", "/", "[", "~"], ["a", "0", " "]),
        ("print", [" ", "a", "~"], ["\x01", "\x7f"]),
        ("graph", ["!", "a", "~"], [" ", "\x01"]),
        ("cntrl", ["\x01", "\x1f", "\x7f"], [" ", "a"]),
    ]:
        for ch in yes_chars + no_chars:
            add(0, f"[[:{cls}:]]", ch)
            add(0, f"[![:{cls}:]]", ch)
    add(0, "[[:bogus:]]", "a")
    add(0, "[![:bogus:]]", "a")
    add(0, "[[:digit:]_][[:alpha:]]*", "9foo")
    add(0, "[[:digit:]_][[:alpha:]]*", "_bar")
    add(0, "[[:digit:]_][[:alpha:]]*", "-baz")

    # 4. Backslash escapes with and without FNM_NOESCAPE
    for pat, text in [
        (r"\*", "*"),
        (r"\*", "a"),
        (r"\?", "?"),
        (r"\?", "a"),
        (r"\[a\]", "[a]"),
        (r"\[a\]", "a"),
        (r"\\", "\\"),
        (r"\a", "a"),
        (r"\a", r"\a"),
        ("abc\\", "abc\\"),
        ("abc\\", "abc"),
        (r"a\*b?c", "a*bXc"),
        (r"a\*b?c", "aXXbXc"),
    ]:
        add(0, pat, text)
        add(FNM_NOESCAPE, pat, text)

    # 5. FNM_PATHNAME, FNM_PERIOD, FNM_LEADING_DIR, FNM_CASEFOLD and combinations
    for flags in [
        0,
        FNM_PATHNAME,
        FNM_PERIOD,
        FNM_LEADING_DIR,
        FNM_CASEFOLD,
        FNM_PATHNAME | FNM_PERIOD,
        FNM_PATHNAME | FNM_LEADING_DIR,
        FNM_PATHNAME | FNM_CASEFOLD,
        FNM_PATHNAME | FNM_NOESCAPE,
        FNM_PERIOD | FNM_CASEFOLD,
        FNM_PATHNAME | FNM_PERIOD | FNM_LEADING_DIR | FNM_CASEFOLD,
    ]:
        for pat, text in [
            ("*", "a/b"),
            ("*/*", "a/b"),
            ("a*b", "a/b"),
            ("a?b", "a/b"),
            ("a[/]b", "a/b"),
            ("a[!x]b", "a/b"),
            ("*", ".hidden"),
            (".*", ".hidden"),
            ("?.hidden", "..hidden"),
            ("[.]hidden", ".hidden"),
            (r"\.hidden", ".hidden"),
            ("a/*", "a/.b"),
            ("a/.*", "a/.b"),
            ("a/*/c", "a/.b/c"),
            ("a/.*", "a/.b/c"),
            ("foo", "foo/bar/baz"),
            ("foo/bar", "foo/bar/baz"),
            ("f*", "foo/bar"),
            ("FOO", "foo"),
            ("foo", "FOO"),
            ("[a-z]*", "Hello"),
            ("[A-Z]*", "hello"),
            ("[[:lower:]]*", "HELLO"),
            ("[[:upper:]]*", "hello"),
            ("dir/[a-z]*.txt", "DIR/File.TXT"),
            ("dir/[a-z]*.txt", "DIR/.File.TXT"),
            ("dir/*", "DIR/sub/file"),
        ]:
            add(flags, pat, text)

    # 6. Multi-byte UTF-8 (2-, 3-, 4-byte codepoints), casefold Latin-1, and invalid UTF-8 bytes
    for pat, text, flags in [
        ("?", "é", 0),
        ("?", "中", 0),
        ("?", "🌍", 0),
        ("??", "é中", 0),
        ("???", "é中🌍", 0),
        ("?*", "éabc", 0),
        ("*?", "abcé", 0),
        ("*日", "hello日本", 0),
        ("*本", "hello日本", 0),
        ("a*é*中*🌍", "a123é456中789🌍", 0),
        ("a*é*中*🌍", "a123é456日789🌍", 0),
        ("[éü]", "é", 0),
        ("[éü]", "ü", 0),
        ("[éü]", "a", 0),
        ("[!éü]", "é", 0),
        ("[!éü]", "ñ", 0),
        ("[α-ω]", "β", 0),
        ("[α-ω]", "α", 0),
        ("[α-ω]", "a", 0),
        ("café", "CAFÉ", FNM_CASEFOLD),
        ("CAFÉ", "café", FNM_CASEFOLD),
        ("über", "ÜBER", FNM_CASEFOLD),
        ("[é]", "É", FNM_CASEFOLD),
        ("[É]", "é", FNM_CASEFOLD),
        ("[[:alpha:]]", "é", 0),
        ("[[:upper:]]", "É", 0),
        ("[[:lower:]]", "é", 0),
        ("[[:upper:]]", "é", FNM_CASEFOLD),
        ("[[:lower:]]", "É", FNM_CASEFOLD),
        # Invalid UTF-8 bytes in string and/or pattern (also exercises errno = EILSEQ)
        (b"*", b"\xff", 0),
        (b"?", b"\xff", 0),
        (b"a*b", b"a\xffb", 0),
        (b"a?b", b"a\xffb", 0),
        (b"a*b", b"a\x80\x81b", 0),
        (b"a*b", b"a\xc3\x28b", 0),
        (b"a*", b"a\xc3", 0),
        (b"*b", b"\xc3b", 0),
        (b"*b", b"\xe2\x82b", 0),
        (b"*b", b"\xf0\x9f\x98b", 0),
        (b"?", b"\xc0\xaf", 0),
        (b"?", b"\xed\xa0\x80", 0),
        (b"\xff", b"\xff", 0),
        (b"a\xffb", b"a\xffb", 0),
        (b"*\xff", b"abc\xff", 0),
        (b"[\xff]", b"\xff", 0),
        (b"[a-\xff]", b"b", 0),
        (b"a\xc3", b"a\xc3", 0),
        (b"a*z", b"a\xff\xfe\xfdz", 0),
        (b"a*b*c", b"a\xffb\x80c", 0),
    ]:
        add(flags, pat, text)

    # 7. Seeded randomized cases for broad coverage
    rng = random.Random(0xF11A7C4)
    pat_atoms = ["a", "b", "c", "/", ".", "*", "?", "[ab]", "[!a]", "[a-c]", r"\*", "é", "中"]
    str_atoms = ["a", "b", "c", "A", "B", "/", ".", "*", "?", "é", "É", "中"]
    flag_choices = [0, FNM_PATHNAME, FNM_NOESCAPE, FNM_PERIOD, FNM_LEADING_DIR, FNM_CASEFOLD,
                    FNM_PATHNAME | FNM_PERIOD, FNM_PATHNAME | FNM_CASEFOLD]
    for _ in range(120):
        fl = rng.choice(flag_choices)
        pat = "".join(rng.choices(pat_atoms, k=rng.randint(1, 7)))
        txt = "".join(rng.choices(str_atoms, k=rng.randint(0, 9)))
        add(fl, pat, txt)

    return cases


def encode_fnmatch_cases(cases):
    buf = bytearray()
    buf.extend(struct.pack("<I", len(cases)))
    for flags, pat, txt in cases:
        buf.extend(struct.pack("<iII", flags, len(pat), len(txt)))
        buf.extend(pat)
        buf.extend(txt)
    return bytes(buf)


def decode_fnmatch_results(raw, expected_n):
    off = 0
    if len(raw) < 4:
        raise RuntimeError(f"short fnmatch output ({len(raw)} bytes)")
    (n,) = struct.unpack_from("<I", raw, off)
    off += 4
    if n != expected_n:
        raise RuntimeError(f"fnmatch result count mismatch: got {n}, expected {expected_n}")
    out = []
    for _ in range(n):
        ret, err_tag = struct.unpack_from("<iB", raw, off)
        off += 5
        out.append((ret, err_tag))
    if off != len(raw):
        raise RuntimeError(f"trailing bytes in fnmatch output: {len(raw) - off}")
    return out


_NATIVE_FNMATCH_DRIVER_C = r'''
#include <errno.h>
#include <locale.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "musl_fnmatch_hdr.h"

int musl_fnmatch(const char *pat, const char *str, int flags);

static void read_exact(FILE *f, void *dst, size_t n) {
    if (n > 0 && fread(dst, 1, n, f) != n) {
        fprintf(stderr, "short read\n");
        exit(2);
    }
}

static uint32_t get_u32(FILE *f) {
    uint8_t b[4];
    read_exact(f, b, 4);
    return (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
}

static void put_u32(FILE *f, uint32_t v) {
    uint8_t b[4] = { (uint8_t)v, (uint8_t)(v >> 8), (uint8_t)(v >> 16), (uint8_t)(v >> 24) };
    if (fwrite(b, 1, 4, f) != 4) exit(3);
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    if (!setlocale(LC_CTYPE, "C.UTF-8") && !setlocale(LC_CTYPE, "en_US.UTF-8") && !setlocale(LC_CTYPE, "UTF-8")) {
        fprintf(stderr, "failed to activate UTF-8 locale\n");
        return 4;
    }
    if (MB_CUR_MAX < 4) {
        fprintf(stderr, "UTF-8 locale did not set MB_CUR_MAX >= 4 (got %zu)\n", (size_t)MB_CUR_MAX);
        return 5;
    }
    FILE *in = fopen(argv[1], "rb");
    FILE *out = fopen(argv[2], "wb");
    if (!in || !out) return 6;
    uint32_t count = get_u32(in);
    put_u32(out, count);
    for (uint32_t i = 0; i < count; i++) {
        int32_t flags = (int32_t)get_u32(in);
        uint32_t plen = get_u32(in);
        uint32_t slen = get_u32(in);
        char *pat = (char *)malloc((size_t)plen + 1);
        char *str = (char *)malloc((size_t)slen + 1);
        if (!pat || !str) return 7;
        read_exact(in, pat, plen);
        read_exact(in, str, slen);
        pat[plen] = '\0';
        str[slen] = '\0';
        errno = 0;
        int rc = musl_fnmatch(pat, str, flags);
        int e = errno;
        uint8_t tag = (e == 0) ? 0 : ((e == EILSEQ) ? 1 : 2);
        put_u32(out, (uint32_t)rc);
        if (fwrite(&tag, 1, 1, out) != 1) return 8;
        free(pat);
        free(str);
    }
    fclose(in);
    fclose(out);
    return 0;
}
'''

_FNMATCH_GUEST_C = r'''
#include <errno.h>
#include <fnmatch.h>

int run_fnmatch_case(const char *pat, const char *str, int flags, int *errno_tag_out) {
    errno = 0;
    int rc = fnmatch(pat, str, flags);
    int e = errno;
    if (errno_tag_out) {
        *errno_tag_out = (e == 0) ? 0 : ((e == EILSEQ) ? 1 : 2);
    }
    return rc;
}
'''

_FNMATCH_BLOOD_MAIN = r'''
namespace fnmtest

priv fn get_u32(raw: [u8], off: u64) -> u32 {
    raw[off].to_u32()
        | (raw[off + 1u64].to_u32() << 8u32)
        | (raw[off + 2u64].to_u32() << 16u32)
        | (raw[off + 3u64].to_u32() << 24u32)
}

priv fn push_u32(mut out: std.bytes.Bytes, v: u32) {
    out.push_byte((v & 0xffu32).to_u8())
    out.push_byte(((v >> 8u32) & 0xffu32).to_u8())
    out.push_byte(((v >> 16u32) & 0xffu32).to_u8())
    out.push_byte(((v >> 24u32) & 0xffu32).to_u8())
}

pub fn main() -> u8 {
    provide { std.sys.SystemFs, std.sys.SystemEnv } {
        let args = std.os.args()
        if args.len() != 2u64 { return 2u8 }
        let raw = std.sys.Fs.read(args[0]) catch { _ => { return 3u8 } }
        let data = raw.view_of()
        if data.len() < 4u64 { return 4u8 }
        let count = get_u32(data, 0u64)
        let off = 4u64
        let out = std.bytes.Bytes.with_capacity(4u64 + count.to_u64() * 5u64)
        push_u32(mut out, count)
        provide { fnmtest.code.call.All } {
            let vm = machine()
            let errp = vm.malloc(4u32)
            if errp == 0u32 { return 5u8 }
            for _ in 0u32..count {
                let flags = get_u32(data, off).to_i32()
                let plen = get_u32(data, off + 4u64)
                let slen = get_u32(data, off + 8u64)
                off += 12u64
                let pp = vm.malloc(plen + 1u32)
                let sp = vm.malloc(slen + 1u32)
                if pp == 0u32 || sp == 0u32 { return 6u8 }
                for j in 0u32..plen { vm.set_u8(pp + j, data[off + j.to_u64()]) }
                vm.set_u8(pp + plen, 0u8)
                off += plen.to_u64()
                for j in 0u32..slen { vm.set_u8(sp + j, data[off + j.to_u64()]) }
                vm.set_u8(sp + slen, 0u8)
                off += slen.to_u64()
                let rc = vm.run_fnmatch_case(pp, sp, flags, errp) catch { _ => { return 7u8 } }
                if vm.fault { return 8u8 }
                let etag = vm.i32(errp).to_u8()
                vm.free(pp)
                vm.free(sp)
                if vm.fault { return 9u8 }
                push_u32(mut out, rc.to_u32())
                out.push_byte(etag)
            }
            vm.free(errp)
            if vm.fault { return 10u8 }
        }
        std.sys.Fs.write_atomic(args[1], out.view_of()) catch { _ => { return 11u8 } }
        0u8
    }
}
'''


def run_stage1_fnmatch(work, blood_bin, c2blood_bin):
    cases = build_fnmatch_cases()
    in_bin = work / "fnmatch_cases.bin"
    in_bin.write_bytes(encode_fnmatch_cases(cases))

    # 1. Build and run host-native ASan + UBSan oracle against EXACT vendored fnmatch.c
    nat_dir = work / "native_fnmatch"
    nat_inc = nat_dir / "inc"
    nat_inc.mkdir(parents=True)
    (nat_inc / "locale_impl.h").write_text("#include <stdlib.h>\n", encoding="utf-8")
    (nat_inc / "fnmatch.h").write_text((ROOT / "include" / "fnmatch.h").read_text(encoding="utf-8"), encoding="utf-8")
    (nat_inc / "musl_fnmatch_hdr.h").write_text(
        (ROOT / "include" / "fnmatch.h").read_text(encoding="utf-8"), encoding="utf-8"
    )
    nat_driver = nat_dir / "driver.c"
    nat_driver.write_text(_NATIVE_FNMATCH_DRIVER_C, encoding="utf-8")
    nat_exe = nat_dir / "fnmatch_native"
    run_checked([
        "clang", "-O1", "-g",
        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
        f"-I{nat_inc}",
        "-Dfnmatch=musl_fnmatch",
        str(MUSL_DIR / "src" / "regex" / "fnmatch.c"),
        str(nat_driver),
        "-o", str(nat_exe),
    ])
    nat_out_bin = work / "fnmatch_native.out"
    run_checked([str(nat_exe), str(in_bin), str(nat_out_bin)])
    nat_results = decode_fnmatch_results(nat_out_bin.read_bytes(), len(cases))

    # 2. Translate & execute across (--opt 0, --opt 3, debug_safety, alloc_canary)
    configs = [
        ("opt0", 0, False, False),
        ("opt3", 3, False, False),
        ("debug_safety", 2, True, False),
        ("alloc_canary", 2, False, True),
    ]
    env = dict(os.environ)
    env["C2BLOOD_STATE"] = str(work / "state")
    env["C2BLOOD_BLOOD"] = blood_bin

    mismatches = 0
    for label, opt_lvl, debug_safety, alloc_canary in configs:
        rdir = work / f"port_fnm_{label}"
        pdir = work / f"pkg_fnm_{label}"
        (rdir / "src").mkdir(parents=True)
        (rdir / "src" / "runner.c").write_text(_FNMATCH_GUEST_C, encoding="utf-8")
        recipe = {
            "schema": 2,
            "package": "fnmtest",
            "namespace": "fnmtest",
            "files": ["runner.c"],
            "units": [{"path": "runner.c"}],
            "exports": ["run_fnmatch_case"],
            "runtime": ["core", "text", "wchar", "fnmatch"],
            "debug_safety": debug_safety,
            "alloc_canary": alloc_canary,
        }
        (rdir / "recipe.json").write_text(json.dumps(recipe, indent=2) + "\n", encoding="utf-8")
        run_checked(
            [c2blood_bin, "--no-lock", "build", str(rdir), "--dest", str(pdir), "--no-cache"],
            cwd=ROOT, env=env,
        )
        # Verify notices/musl.txt is automatically attached!
        if not (pdir / "generated" / "musl.txt").is_file():
            raise RuntimeError(f"fnmatch ({label}): generated/musl.txt missing")
        # Verify generated package has zero ambient caps (`caps: []`) before adding harness main
        pkg_text = (pdir / "package.blood").read_text(encoding="utf-8")
        if "caps: []" not in pkg_text:
            raise RuntimeError(f"fnmatch ({label}): expected caps: [], got:\n{pkg_text}")
        # Harness binary needs .Fs and .Env only to read argv and test vector files
        (pdir / "package.blood").write_text(
            'Package {\n    name: "fnmtest"\n    version: "0.1.0"\n    caps: [.Fs, .Env]\n}\n',
            encoding="utf-8",
        )
        (pdir / "main.blood").write_text(_FNMATCH_BLOOD_MAIN, encoding="utf-8")
        exe = work / f"fnm_blood_{label}"
        run_checked(
            [blood_bin, "build", "fnmtest.main", "--opt", str(opt_lvl), "-o", str(exe)],
            cwd=pdir,
        )
        out_bin = work / f"fnmatch_blood_{label}.out"
        run_checked([str(exe), str(in_bin), str(out_bin)])
        got_results = decode_fnmatch_results(out_bin.read_bytes(), len(cases))
        for i, ((fl, pat, txt), exp, got) in enumerate(zip(cases, nat_results, got_results)):
            if exp != got:
                mismatches += 1
                if mismatches <= 10:
                    print(
                        f"MISMATCH fnmatch[{label}] case #{i} flags=0x{fl:x} "
                        f"pat={pat!r} str={txt!r}: native={exp} blood={got}",
                        file=sys.stderr,
                    )
    if mismatches:
        raise RuntimeError(f"Stage 1 fnmatch oracle had {mismatches} mismatches")
    return {"cases": len(cases), "configs": [c[0] for c in configs], "mismatches": 0}


def build_getopt_scenarios():
    """Return deterministic scenarios exercising getopt, __posix_getopt, getopt_long, getopt_long_only, multi-TU."""
    scenarios = [
        # (mode, opterr_init, reset_mode, optstring, argv_bytes_list)
        # reset_mode: 0 = optind=0, 1 = optreset=1
        (MODE_GETOPT, 1, 0, b"ab:c::", [b"prog", b"-a", b"-bfoo", b"-b", b"bar", b"-c", b"-cbaz", b"pos1", b"pos2"]),
        (MODE_GETOPT, 1, 1, b"ab:c::", [b"prog", b"-ab", b"val1", b"-copt", b"--", b"-a", b"-b"]),
        (MODE_GETOPT, 1, 0, b"ab:", [b"prog", b"-x", b"-a", b"-b"]),
        (MODE_GETOPT, 0, 1, b"ab:", [b"prog", b"-x", b"-a", b"-b"]),
        (MODE_GETOPT, 1, 0, b":ab:", [b"prog", b"-x", b"-a", b"-b"]),
        (MODE_GETOPT, 1, 1, b"-ab:", [b"prog", b"posA", b"-a", b"posB", b"-bval", b"-", b"--", b"-a"]),
        (MODE_GETOPT, 1, 0, b"+ab:", [b"prog", b"-a", b"stop", b"-b", b"ignored"]),
        (MODE_GETOPT, 1, 1, b"ab:", [b"prog", b"-", b"-a"]),
        (MODE_GETOPT, 1, 0, b"ab:", [b"prog", b"-:", b"-a"]),
        (MODE_GETOPT, 1, 1, b":ab:", [b"prog", b"-:", b"-a"]),
        # Multi-byte UTF-8 and invalid UTF-8 byte in short option
        (MODE_GETOPT, 1, 0, "aé:b".encode("utf-8"), [b"prog", b"-a", "-\u00e9val".encode("utf-8"), b"-b"]),
        (MODE_GETOPT, 1, 1, b"ab", [b"prog", b"-\xff", b"-a"]),
        # __posix_getopt weak alias
        (MODE_POSIX_GETOPT, 1, 1, b"ab:", [b"prog", b"-a", b"-b", b"hello", b"-z", b"tail"]),
        # getopt_long: no_argument, required_argument, optional_argument, flag!=NULL, val, --opt=val, abbrev, ambiguous, errors, permutation
        (MODE_GETOPT_LONG, 1, 0, b"vf:o::", [
            b"prog", b"arg0", b"--verbose", b"--file=data.txt", b"arg1",
            b"--file", b"next.txt", b"--opt", b"--opt=maybe", b"--setflag", b"--", b"--verbose",
        ]),
        (MODE_GETOPT_LONG, 1, 1, b"vf:o::", [
            b"prog", b"--verb", b"--file=ok", b"--ver", b"--setflag=bad", b"--file",
        ]),
        (MODE_GETOPT_LONG, 1, 0, b":vf:o::", [
            b"prog", b"--nope", b"--ver", b"--setflag=bad", b"--file",
        ]),
        (MODE_GETOPT_LONG, 0, 1, b"vf:o::", [
            b"prog", b"--nope", b"--ver", b"--setflag=bad", b"--file",
        ]),
        (MODE_GETOPT_LONG, 1, 0, b"+vf:", [
            b"prog", b"-v", b"pos_stop", b"--file", b"never",
        ]),
        (MODE_GETOPT_LONG, 1, 1, b"-vf:", [
            b"prog", b"pos1", b"--verbose", b"pos2", b"--file=xy",
        ]),
        # getopt_long_only: single-dash long options and short fallback
        (MODE_GETOPT_LONG_ONLY, 1, 0, b"vf:o::", [
            b"prog", b"-verbose", b"-file=abc", b"-opt=yes", b"-v", b"-f", b"def", b"-unknown",
        ]),
        (MODE_GETOPT_LONG_ONLY, 1, 1, b"vf:o::", [
            b"prog", b"-setflag", b"-ver", b"--", b"-verbose",
        ]),
        # Multi-TU alternating getopt + getopt_long steps sharing optind/optarg/optopt/opterr/optreset
        (MODE_MULTI_TU, 1, 1, b"vf:o::", [
            b"prog", b"-v", b"--file=shared.bin", b"-f", b"two", b"--opt=three", b"--setflag", b"-q", b"rem",
        ]),
    ]
    return scenarios


def encode_getopt_scenarios(scenarios):
    buf = bytearray()
    buf.extend(struct.pack("<I", len(scenarios)))
    for mode, opterr_init, reset_mode, optstr, argv in scenarios:
        buf.extend(struct.pack("<BBBII", mode, opterr_init, reset_mode, len(optstr), len(argv)))
        buf.extend(optstr)
        for a in argv:
            buf.extend(struct.pack("<I", len(a)))
            buf.extend(a)
    return bytes(buf)


def decode_getopt_results(raw, expected_n):
    off = 0
    if len(raw) < 4:
        raise RuntimeError(f"short getopt output ({len(raw)} bytes)")
    (n,) = struct.unpack_from("<I", raw, off)
    off += 4
    if n != expected_n:
        raise RuntimeError(f"getopt scenario count mismatch: got {n}, expected {expected_n}")
    out = []
    for _ in range(n):
        (steps_n,) = struct.unpack_from("<I", raw, off)
        off += 4
        steps = []
        for _ in range(steps_n):
            rc, oind, oopt, arg_idx, arg_off, lidx, flag_v, alen = struct.unpack_from("<iiiiiiiI", raw, off)
            off += 32
            arg_bytes = raw[off:off + alen]
            off += alen
            steps.append((rc, oind, oopt, arg_idx, arg_off, lidx, flag_v, arg_bytes))
        (final_optind, perm_n) = struct.unpack_from("<iI", raw, off)
        off += 8
        perm = []
        for _ in range(perm_n):
            (plen,) = struct.unpack_from("<I", raw, off)
            off += 4
            perm.append(raw[off:off + plen])
            off += plen
        (err_len,) = struct.unpack_from("<I", raw, off)
        off += 4
        err_bytes = raw[off:off + err_len]
        off += err_len
        out.append({
            "steps": steps,
            "final_optind": final_optind,
            "permuted_argv": perm,
            "stderr": err_bytes,
        })
    if off != len(raw):
        raise RuntimeError(f"trailing bytes in getopt output: {len(raw) - off}")
    return out


_GETOPT_SHARED_BODY_C = r'''
static int g_flag_target = 0;

static const struct option k_longopts[] = {
    {"verbose", no_argument, 0, 'v'},
    {"version", no_argument, 0, 'V'},
    {"file",    required_argument, 0, 'f'},
    {"opt",     optional_argument, 0, 'o'},
    {"setflag", no_argument, &g_flag_target, 77},
    {0, 0, 0, 0}
};

static void find_borrowed_optarg(int argc, char **orig_argv, const size_t *orig_lens,
                                 const char *argp, int *idx_out, int *off_out) {
    *idx_out = -1;
    *off_out = -1;
    if (!argp) return;
    for (int i = 0; i < argc; i++) {
        const char *base = orig_argv[i];
        const char *end = base + orig_lens[i];
        if (argp >= base && argp <= end) {
            *idx_out = i;
            *off_out = (int)(argp - base);
            return;
        }
    }
    *idx_out = -2;
    *off_out = -2;
}
'''

_NATIVE_GETOPT_DRIVER_C = r'''
#include <locale.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "musl_getopt_hdr.h"

extern char *musl_optarg;
extern int musl_optind, musl_opterr, musl_optopt, musl___optreset;
int musl_getopt(int, char * const [], const char *);
int musl_getopt_long(int, char *const *, const char *, const struct option *, int *);
int musl_getopt_long_only(int, char *const *, const char *, const struct option *, int *);

FILE *c2_native_err_stream = NULL;

''' + _GETOPT_SHARED_BODY_C + r'''

static void read_exact(FILE *f, void *dst, size_t n) {
    if (n > 0 && fread(dst, 1, n, f) != n) exit(2);
}
static uint32_t get_u32(FILE *f) {
    uint8_t b[4]; read_exact(f, b, 4);
    return (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
}
static void put_u32(FILE *f, uint32_t v) {
    uint8_t b[4] = { (uint8_t)v, (uint8_t)(v >> 8), (uint8_t)(v >> 16), (uint8_t)(v >> 24) };
    if (fwrite(b, 1, 4, f) != 4) exit(3);
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    if (!setlocale(LC_CTYPE, "C.UTF-8") && !setlocale(LC_CTYPE, "en_US.UTF-8") && !setlocale(LC_CTYPE, "UTF-8")) {
        return 4;
    }
    FILE *in = fopen(argv[1], "rb");
    FILE *out = fopen(argv[2], "wb");
    if (!in || !out) return 5;
    uint32_t count = get_u32(in);
    put_u32(out, count);
    for (uint32_t s = 0; s < count; s++) {
        uint8_t hdr[3];
        read_exact(in, hdr, 3);
        uint8_t mode = hdr[0];
        uint8_t opterr_init = hdr[1];
        uint8_t reset_mode = hdr[2];
        uint32_t optlen = get_u32(in);
        uint32_t nargs = get_u32(in);
        char *optstr = (char *)malloc((size_t)optlen + 1);
        read_exact(in, optstr, optlen);
        optstr[optlen] = '\0';

        char **av = (char **)calloc((size_t)nargs + 1, sizeof(char *));
        char **orig_av = (char **)calloc((size_t)nargs + 1, sizeof(char *));
        size_t *orig_lens = (size_t *)calloc((size_t)nargs + 1, sizeof(size_t));
        for (uint32_t i = 0; i < nargs; i++) {
            uint32_t al = get_u32(in);
            char *buf = (char *)malloc((size_t)al + 1);
            read_exact(in, buf, al);
            buf[al] = '\0';
            av[i] = buf;
            orig_av[i] = buf;
            orig_lens[i] = al;
        }
        av[nargs] = NULL;

        char *err_buf = NULL;
        size_t err_len = 0;
        c2_native_err_stream = open_memstream(&err_buf, &err_len);
        if (!c2_native_err_stream) return 6;

        musl_opterr = (int)opterr_init;
        musl_optopt = 0;
        musl_optarg = NULL;
        if (reset_mode == 0) {
            musl_optind = 0;
        } else {
            musl___optreset = 1;
        }

        typedef struct {
            int32_t rc, oind, oopt, aidx, aoff, lidx, flagv;
            char *arg_copy;
            uint32_t arg_len;
        } Step;
        Step steps[64];
        uint32_t nsteps = 0;

        for (uint32_t turn = 0; turn < 64; turn++) {
            g_flag_target = -1;
            int lidx = -99;
            int rc = -1;
            if (mode == 0 || mode == 1) {
                rc = musl_getopt((int)nargs, av, optstr);
            } else if (mode == 2) {
                rc = musl_getopt_long((int)nargs, av, optstr, k_longopts, &lidx);
            } else if (mode == 3) {
                rc = musl_getopt_long_only((int)nargs, av, optstr, k_longopts, &lidx);
            } else {
                if ((turn & 1u) == 0u) {
                    rc = musl_getopt_long((int)nargs, av, optstr, k_longopts, &lidx);
                } else {
                    rc = musl_getopt_long((int)nargs, av, optstr, k_longopts, &lidx);
                }
            }
            if (rc == -1) break;
            int aidx = -1, aoff = -1;
            find_borrowed_optarg((int)nargs, orig_av, orig_lens, musl_optarg, &aidx, &aoff);
            Step *st = &steps[nsteps++];
            st->rc = rc;
            st->oind = musl_optind;
            st->oopt = musl_optopt;
            st->aidx = aidx;
            st->aoff = aoff;
            st->lidx = lidx;
            st->flagv = g_flag_target;
            if (musl_optarg) {
                st->arg_len = (uint32_t)strlen(musl_optarg);
                st->arg_copy = strdup(musl_optarg);
            } else {
                st->arg_len = 0;
                st->arg_copy = NULL;
            }
        }
        fclose(c2_native_err_stream);
        c2_native_err_stream = NULL;

        put_u32(out, nsteps);
        for (uint32_t i = 0; i < nsteps; i++) {
            put_u32(out, (uint32_t)steps[i].rc);
            put_u32(out, (uint32_t)steps[i].oind);
            put_u32(out, (uint32_t)steps[i].oopt);
            put_u32(out, (uint32_t)steps[i].aidx);
            put_u32(out, (uint32_t)steps[i].aoff);
            put_u32(out, (uint32_t)steps[i].lidx);
            put_u32(out, (uint32_t)steps[i].flagv);
            put_u32(out, steps[i].arg_len);
            if (steps[i].arg_len > 0 && fwrite(steps[i].arg_copy, 1, steps[i].arg_len, out) != steps[i].arg_len) exit(7);
            free(steps[i].arg_copy);
        }
        put_u32(out, (uint32_t)musl_optind);
        put_u32(out, nargs);
        for (uint32_t i = 0; i < nargs; i++) {
            uint32_t l = (uint32_t)strlen(av[i]);
            put_u32(out, l);
            if (l > 0 && fwrite(av[i], 1, l, out) != l) exit(8);
        }
        put_u32(out, (uint32_t)err_len);
        if (err_len > 0 && fwrite(err_buf, 1, err_len, out) != err_len) exit(9);
        free(err_buf);
        for (uint32_t i = 0; i < nargs; i++) free(orig_av[i]);
        free(av);
        free(orig_av);
        free(orig_lens);
        free(optstr);
    }
    fclose(in);
    fclose(out);
    return 0;
}
'''

_GETOPT_GUEST_UNIT_B_C = r'''
#include <getopt.h>
#include <stdint.h>

extern int __optreset;
extern int __posix_getopt(int, char * const [], const char *);

uintptr_t peer_addr_optind(void) { return (uintptr_t)&optind; }
uintptr_t peer_addr_optarg(void) { return (uintptr_t)&optarg; }
uintptr_t peer_addr_optopt(void) { return (uintptr_t)&optopt; }
uintptr_t peer_addr_opterr(void) { return (uintptr_t)&opterr; }
uintptr_t peer_addr_optreset(void) { return (uintptr_t)&optreset; }
uintptr_t peer_addr_dunder_optreset(void) { return (uintptr_t)&__optreset; }

int peer_step_long(int argc, char *const *argv, const char *optstring,
                   const struct option *longopts, int *idx) {
    return getopt_long(argc, argv, optstring, longopts, idx);
}

int peer_read_optind(void) { return optind; }
void peer_set_optreset(int v) { optreset = v; }
'''

_GETOPT_GUEST_UNIT_A_C = r'''
#include <getopt.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

extern int __optreset;
extern int __posix_getopt(int, char * const [], const char *);

extern uintptr_t peer_addr_optind(void);
extern uintptr_t peer_addr_optarg(void);
extern uintptr_t peer_addr_optopt(void);
extern uintptr_t peer_addr_opterr(void);
extern uintptr_t peer_addr_optreset(void);
extern uintptr_t peer_addr_dunder_optreset(void);
extern int peer_step_long(int argc, char *const *argv, const char *optstring,
                          const struct option *longopts, int *idx);
extern int peer_read_optind(void);
extern void peer_set_optreset(int v);

''' + _GETOPT_SHARED_BODY_C + r'''

int verify_aliases_and_multi_tu(void) {
    /* 1. Weak variable alias address identity: &optreset == &__optreset */
    if ((uintptr_t)&optreset != (uintptr_t)&__optreset) return 1;
    /* 2. Weak variable alias mutation visible through both names */
    optreset = 0;
    if (__optreset != 0) return 2;
    optreset = 1;
    if (__optreset != 1) return 3;
    __optreset = 0;
    if (optreset != 0) return 4;
    /* 3. Weak function alias pointer identity: getopt == __posix_getopt */
    int (*f1)(int, char * const [], const char *) = getopt;
    int (*f2)(int, char * const [], const char *) = __posix_getopt;
    if (f1 != f2 || !f1) return 5;
    /* 4. Multi-TU shared global addresses */
    if (peer_addr_optind() != (uintptr_t)&optind) return 6;
    if (peer_addr_optarg() != (uintptr_t)&optarg) return 7;
    if (peer_addr_optopt() != (uintptr_t)&optopt) return 8;
    if (peer_addr_opterr() != (uintptr_t)&opterr) return 9;
    if (peer_addr_optreset() != (uintptr_t)&optreset) return 10;
    if (peer_addr_dunder_optreset() != (uintptr_t)&__optreset) return 11;
    /* 5. Multi-TU write via optreset alias reflected in __optreset */
    peer_set_optreset(1);
    if (__optreset != 1 || optreset != 1) return 12;
    optreset = 0;
    return 0;
}

typedef struct {
    uint8_t *data;
    size_t len;
    size_t cap;
} OutBuf;

static void ob_push(OutBuf *b, const void *src, size_t n) {
    if (n == 0) return;
    if (b->len + n > b->cap) {
        size_t nc = b->cap ? b->cap * 2 : 512;
        while (nc < b->len + n) nc *= 2;
        uint8_t *nb = (uint8_t *)realloc(b->data, nc);
        if (!nb) return;
        b->data = nb;
        b->cap = nc;
    }
    memcpy(b->data + b->len, src, n);
    b->len += n;
}

static void ob_u32(OutBuf *b, uint32_t v) {
    uint8_t le[4] = { (uint8_t)v, (uint8_t)(v >> 8), (uint8_t)(v >> 16), (uint8_t)(v >> 24) };
    ob_push(b, le, 4);
}

static uint32_t rd_u32(const uint8_t *p, size_t off) {
    return (uint32_t)p[off] | ((uint32_t)p[off + 1] << 8)
         | ((uint32_t)p[off + 2] << 16) | ((uint32_t)p[off + 3] << 24);
}

/* Executes one serialized getopt scenario (without stderr footer; Blood appends stderr per sink). */
uint32_t run_one_getopt_scenario(const uint8_t *in_buf, uint32_t in_len, uint32_t *out_len_ptr) {
    size_t off = 0;
    if (in_len < 11) return 0;
    uint8_t mode = in_buf[off++];
    uint8_t opterr_init = in_buf[off++];
    uint8_t reset_mode = in_buf[off++];
    uint32_t optlen = rd_u32(in_buf, off); off += 4;
    uint32_t nargs = rd_u32(in_buf, off); off += 4;

    char *optstr = (char *)malloc((size_t)optlen + 1);
    if (!optstr) return 0;
    if (optlen > 0) memcpy(optstr, in_buf + off, optlen);
    optstr[optlen] = '\0';
    off += optlen;

    char **av = (char **)calloc((size_t)nargs + 1, sizeof(char *));
    char **orig_av = (char **)calloc((size_t)nargs + 1, sizeof(char *));
    size_t *orig_lens = (size_t *)calloc((size_t)nargs + 1, sizeof(size_t));
    for (uint32_t i = 0; i < nargs; i++) {
        uint32_t al = rd_u32(in_buf, off); off += 4;
        char *s = (char *)malloc((size_t)al + 1);
        if (al > 0) memcpy(s, in_buf + off, al);
        s[al] = '\0';
        off += al;
        av[i] = s;
        orig_av[i] = s;
        orig_lens[i] = al;
    }
    av[nargs] = NULL;

    opterr = (int)opterr_init;
    optopt = 0;
    optarg = NULL;
    if (reset_mode == 0) {
        optind = 0;
    } else {
        peer_set_optreset(1);
    }

    typedef struct {
        int32_t rc, oind, oopt, aidx, aoff, lidx, flagv;
        char *arg_copy;
        uint32_t arg_len;
    } Step;
    Step steps[64];
    uint32_t nsteps = 0;

    for (uint32_t turn = 0; turn < 64; turn++) {
        g_flag_target = -1;
        int lidx = -99;
        int rc = -1;
        if (mode == 0) {
            rc = getopt((int)nargs, av, optstr);
        } else if (mode == 1) {
            rc = __posix_getopt((int)nargs, av, optstr);
        } else if (mode == 2) {
            rc = getopt_long((int)nargs, av, optstr, k_longopts, &lidx);
        } else if (mode == 3) {
            rc = getopt_long_only((int)nargs, av, optstr, k_longopts, &lidx);
        } else {
            if ((turn & 1u) == 0u) {
                rc = getopt_long((int)nargs, av, optstr, k_longopts, &lidx);
            } else {
                rc = peer_step_long((int)nargs, av, optstr, k_longopts, &lidx);
            }
        }
        if (rc == -1) break;
        if (peer_read_optind() != optind) {
            /* Should never happen; force visible mismatch */
            optind = -9999;
        }
        int aidx = -1, aoff = -1;
        find_borrowed_optarg((int)nargs, orig_av, orig_lens, optarg, &aidx, &aoff);
        Step *st = &steps[nsteps++];
        st->rc = rc;
        st->oind = optind;
        st->oopt = optopt;
        st->aidx = aidx;
        st->aoff = aoff;
        st->lidx = lidx;
        st->flagv = g_flag_target;
        if (optarg) {
            st->arg_len = (uint32_t)strlen(optarg);
            st->arg_copy = (char *)malloc((size_t)st->arg_len + 1);
            memcpy(st->arg_copy, optarg, st->arg_len + 1);
        } else {
            st->arg_len = 0;
            st->arg_copy = NULL;
        }
    }

    OutBuf ob = {NULL, 0, 0};
    ob_u32(&ob, nsteps);
    for (uint32_t i = 0; i < nsteps; i++) {
        ob_u32(&ob, (uint32_t)steps[i].rc);
        ob_u32(&ob, (uint32_t)steps[i].oind);
        ob_u32(&ob, (uint32_t)steps[i].oopt);
        ob_u32(&ob, (uint32_t)steps[i].aidx);
        ob_u32(&ob, (uint32_t)steps[i].aoff);
        ob_u32(&ob, (uint32_t)steps[i].lidx);
        ob_u32(&ob, (uint32_t)steps[i].flagv);
        ob_u32(&ob, steps[i].arg_len);
        if (steps[i].arg_len > 0) ob_push(&ob, steps[i].arg_copy, steps[i].arg_len);
        free(steps[i].arg_copy);
    }
    ob_u32(&ob, (uint32_t)optind);
    ob_u32(&ob, nargs);
    for (uint32_t i = 0; i < nargs; i++) {
        uint32_t l = (uint32_t)strlen(av[i]);
        ob_u32(&ob, l);
        if (l > 0) ob_push(&ob, av[i], l);
    }

    for (uint32_t i = 0; i < nargs; i++) free(orig_av[i]);
    free(av);
    free(orig_av);
    free(orig_lens);
    free(optstr);

    *out_len_ptr = (uint32_t)ob.len;
    return (uint32_t)(uintptr_t)ob.data;
}
'''


def make_getopt_blood_main(sink):
    if sink == "capture":
        world_provide = ""
        world_close = ""
        reset_err = "let prev_err_len = vm.captured().len()"
        read_err = "let all_cap = vm.captured()\n                    let err_slice = all_cap.view_of()[prev_err_len..all_cap.len()]"
    elif sink == "stdio":
        world_provide = ""
        world_close = ""
        reset_err = "let prev_err_len = vm.c2_stderr().len()"
        read_err = "let all_err = vm.c2_stderr()\n                    let err_slice = all_err.view_of()[prev_err_len..all_err.len()]"
    elif sink == "os_stdio":
        world_provide = "            provide { std.sys.Stdio.Capture } {\n"
        world_close = "            }\n"
        reset_err = "std.sys.Stdio.CaptureControl.clear_stderr()"
        read_err = "let cap_err = std.sys.Stdio.CaptureControl.stderr_bytes()\n                    let err_slice = cap_err.view_of()"
    else:
        raise ValueError(f"unknown sink {sink}")

    return f'''
namespace gottest

priv fn get_u32(raw: [u8], off: u64) -> u32 {{
    raw[off].to_u32()
        | (raw[off + 1u64].to_u32() << 8u32)
        | (raw[off + 2u64].to_u32() << 16u32)
        | (raw[off + 3u64].to_u32() << 24u32)
}}

priv fn push_u32(mut out: std.bytes.Bytes, v: u32) {{
    out.push_byte((v & 0xffu32).to_u8())
    out.push_byte(((v >> 8u32) & 0xffu32).to_u8())
    out.push_byte(((v >> 16u32) & 0xffu32).to_u8())
    out.push_byte(((v >> 24u32) & 0xffu32).to_u8())
}}

pub fn main() -> u8 {{
    provide {{ std.sys.SystemFs, std.sys.SystemEnv }} {{
        let args = std.os.args()
        if args.len() != 2u64 {{ return 2u8 }}
        let raw = std.sys.Fs.read(args[0]) catch {{ _ => {{ return 3u8 }} }}
        let data = raw.view_of()
        if data.len() < 4u64 {{ return 4u8 }}
        let count = get_u32(data, 0u64)
        let off = 4u64
        let out = std.bytes.Bytes.with_capacity(4096u64)
        push_u32(mut out, count)
{world_provide}        provide {{ gottest.code.call.All }} {{
            let vm = machine()
            let alias_rc = vm.verify_aliases_and_multi_tu()
            if alias_rc != 0i32 || vm.fault {{ return (60i32 + alias_rc).to_u8() }}
            let out_len_p = vm.malloc(4u32)
            if out_len_p == 0u32 {{ return 5u8 }}
            for _ in 0u32..count {{
                let start = off
                let optlen = get_u32(data, off + 3u64)
                let nargs = get_u32(data, off + 7u64)
                off += 11u64 + optlen.to_u64()
                for _ in 0u32..nargs {{
                    let al = get_u32(data, off)
                    off += 4u64 + al.to_u64()
                }}
                let slen = (off - start).to_u32()
                let in_p = vm.malloc(slen)
                if in_p == 0u32 {{ return 6u8 }}
                for j in 0u32..slen {{ vm.set_u8(in_p + j, data[start + j.to_u64()]) }}
                {reset_err}
                let res_p = vm.run_one_getopt_scenario(in_p, slen, out_len_p) catch {{ _ => {{ return 7u8 }} }}
                if vm.fault || res_p == 0u32 {{ return 8u8 }}
                let res_len = vm.u32(out_len_p)
                for j in 0u32..res_len {{ out.push_byte(vm.u8(res_p + j)) }}
                vm.free(res_p)
                vm.free(in_p)
                if vm.fault {{ return 9u8 }}
                {read_err}
                push_u32(mut out, err_slice.len().to_u32())
                out.push_bytes(err_slice)
            }}
            vm.free(out_len_p)
            if vm.fault {{ return 10u8 }}
        }}
{world_close}        std.sys.Fs.write_atomic(args[1], out.view_of()) catch {{ _ => {{ return 11u8 }} }}
        0u8
    }}
}}
'''


def run_stage2_getopt(work, blood_bin, c2blood_bin):
    scenarios = build_getopt_scenarios()
    in_bin = work / "getopt_scenarios.bin"
    in_bin.write_bytes(encode_getopt_scenarios(scenarios))

    # 1. Build and run host-native ASan + UBSan oracle against EXACT vendored getopt.c + getopt_long.c
    nat_dir = work / "native_getopt"
    nat_inc = nat_dir / "inc"
    nat_inc.mkdir(parents=True)
    (nat_inc / "locale_impl.h").write_text(
        "#include <stdlib.h>\n"
        "static inline const char *__lctrans_cur(const char *m) { return m; }\n"
        "#define weak_alias(old, new) typedef int c2_nat_alias_##new\n",
        encoding="utf-8",
    )
    (nat_inc / "stdio_impl.h").write_text(
        "#include <stddef.h>\n"
        "#include <stdio.h>\n"
        "extern FILE *c2_native_err_stream;\n"
        "#undef stderr\n"
        "#define stderr c2_native_err_stream\n"
        "#define FLOCK(f) do { (void)(f); } while (0)\n"
        "#define FUNLOCK(f) do { (void)(f); } while (0)\n"
        "#define weak_alias(old, new) typedef int c2_nat_alias_##new\n"
        "void __getopt_msg(const char *, const char *, const char *, size_t);\n",
        encoding="utf-8",
    )
    (nat_inc / "getopt.h").write_text((ROOT / "include" / "getopt.h").read_text(encoding="utf-8"), encoding="utf-8")
    (nat_inc / "musl_getopt_hdr.h").write_text(
        (ROOT / "include" / "getopt.h").read_text(encoding="utf-8"), encoding="utf-8"
    )
    nat_driver = nat_dir / "driver.c"
    nat_driver.write_text(_NATIVE_GETOPT_DRIVER_C, encoding="utf-8")
    nat_exe = nat_dir / "getopt_native"
    rename_defs = [
        "-Dgetopt=musl_getopt",
        "-Dgetopt_long=musl_getopt_long",
        "-Dgetopt_long_only=musl_getopt_long_only",
        "-Doptarg=musl_optarg",
        "-Doptind=musl_optind",
        "-Dopterr=musl_opterr",
        "-Doptopt=musl_optopt",
        "-Doptreset=musl_optreset",
        "-D__optpos=musl___optpos",
        "-D__optreset=musl___optreset",
        "-D__getopt_msg=musl___getopt_msg",
    ]
    # Compile the two vendored musl files as objects with renamed symbols, then link with driver.c.
    obj_go = nat_dir / "getopt.o"
    obj_gl = nat_dir / "getopt_long.o"
    common_cc = ["clang", "-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", f"-I{nat_inc}"]
    run_checked(common_cc + rename_defs + ["-c", str(MUSL_DIR / "src" / "misc" / "getopt.c"), "-o", str(obj_go)])
    run_checked(common_cc + rename_defs + ["-c", str(MUSL_DIR / "src" / "misc" / "getopt_long.c"), "-o", str(obj_gl)])
    run_checked(common_cc + [str(obj_go), str(obj_gl), str(nat_driver), "-o", str(nat_exe)])

    nat_out_bin = work / "getopt_native.out"
    run_checked([str(nat_exe), str(in_bin), str(nat_out_bin)])
    nat_results = decode_getopt_results(nat_out_bin.read_bytes(), len(scenarios))

    # Sanity-check that diagnostics were actually produced on invalid/missing option scenarios!
    nonempty_diags = sum(1 for r in nat_results if len(r["stderr"]) > 0)
    if nonempty_diags < 6:
        raise RuntimeError(f"expected >= 6 scenarios with non-empty stderr diagnostics, got {nonempty_diags}")

    # 2. Translate & test across ALL 3 sinks + opt levels + prune + safety modes
    configs = [
        ("capture_opt0", "capture", 0, False, False, False, "caps: []"),
        ("stdio_opt3", "stdio", 3, False, False, False, "caps: []"),
        ("os_stdio_opt2", "os_stdio", 2, False, False, False, "caps: [.Fs, .Stdio]"),
        ("stdio_prune_safety", "stdio", 2, True, True, True, "caps: []"),
    ]
    env = dict(os.environ)
    env["C2BLOOD_STATE"] = str(work / "state")
    env["C2BLOOD_BLOOD"] = blood_bin

    mismatches = 0
    for label, sink, opt_lvl, prune, debug_safety, alloc_canary, want_caps in configs:
        rdir = work / f"port_got_{label}"
        pdir = work / f"pkg_got_{label}"
        (rdir / "src").mkdir(parents=True)
        (rdir / "src" / "unit_a.c").write_text(_GETOPT_GUEST_UNIT_A_C, encoding="utf-8")
        (rdir / "src" / "unit_b.c").write_text(_GETOPT_GUEST_UNIT_B_C, encoding="utf-8")
        recipe = {
            "schema": 2,
            "package": "gottest",
            "namespace": "gottest",
            "files": ["unit_a.c", "unit_b.c"],
            "units": [{"path": "unit_a.c"}, {"path": "unit_b.c"}],
            "exports": ["verify_aliases_and_multi_tu", "run_one_getopt_scenario"],
            "runtime": ["core", "text", "wchar", sink, "getopt"],
            "prune_unexported": prune,
            "debug_safety": debug_safety,
            "alloc_canary": alloc_canary,
        }
        (rdir / "recipe.json").write_text(json.dumps(recipe, indent=2) + "\n", encoding="utf-8")
        run_checked(
            [c2blood_bin, "--no-lock", "build", str(rdir), "--dest", str(pdir), "--no-cache"],
            cwd=ROOT, env=env,
        )
        if not (pdir / "generated" / "musl.txt").is_file():
            raise RuntimeError(f"getopt ({label}): generated/musl.txt missing")
        pkg_text = (pdir / "package.blood").read_text(encoding="utf-8")
        if want_caps not in pkg_text:
            raise RuntimeError(f"getopt ({label}): expected {want_caps!r} in package.blood, got:\n{pkg_text}")
        # Harness binary needs .Fs and .Env (and .Stdio for os_stdio) to read/write test data files
        harness_caps = ".Fs, .Env, .Stdio" if sink == "os_stdio" else ".Fs, .Env"
        (pdir / "package.blood").write_text(
            f'Package {{\n    name: "gottest"\n    version: "0.1.0"\n    caps: [{harness_caps}]\n}}\n',
            encoding="utf-8",
        )
        (pdir / "main.blood").write_text(make_getopt_blood_main(sink), encoding="utf-8")
        exe = work / f"got_blood_{label}"
        run_checked(
            [blood_bin, "build", "gottest.main", "--opt", str(opt_lvl), "-o", str(exe)],
            cwd=pdir,
        )
        out_bin = work / f"getopt_blood_{label}.out"
        run_checked([str(exe), str(in_bin), str(out_bin)])
        got_results = decode_getopt_results(out_bin.read_bytes(), len(scenarios))
        for i, (exp, got) in enumerate(zip(nat_results, got_results)):
            if exp != got:
                mismatches += 1
                if mismatches <= 10:
                    print(
                        f"MISMATCH getopt[{label}] scenario #{i}:\n"
                        f"  native={exp!r}\n  blood ={got!r}",
                        file=sys.stderr,
                    )
    if mismatches:
        raise RuntimeError(f"Stage 2 getopt oracle had {mismatches} mismatches")
    return {
        "scenarios": len(scenarios),
        "nonempty_diagnostic_scenarios": nonempty_diags,
        "configs": [c[0] for c in configs],
        "mismatches": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("all", "fnmatch", "getopt"), default="all")
    args = parser.parse_args()

    blood_bin = find_blood()
    c2blood_bin = find_c2blood()
    manifest_files = verify_musl_manifest()

    report = {"manifest_files": manifest_files}
    with tempfile.TemporaryDirectory(prefix="c2blood-musl-oracle-") as td:
        work = Path(td).resolve()
        if args.stage in ("all", "fnmatch"):
            report["stage1_fnmatch"] = run_stage1_fnmatch(work, blood_bin, c2blood_bin)
        if args.stage in ("all", "getopt"):
            report["stage2_getopt"] = run_stage2_getopt(work, blood_bin, c2blood_bin)

    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

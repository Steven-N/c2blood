#!/usr/bin/env python3
"""Automated §9.2 strict genericity and documentation hygiene audit for c2blood v1.0.

Stdlib-only Python 3.9+ verifier that:
1. Scans all non-test compiler and runtime Blood sources
   (`compiler/src/*.blood` excluding `*_tests.blood`, `assets*.blood`, and
   `oracle_assets.blood`; plus `runtime/**/*.blood` excluding `runtime/musl/**`)
   and asserts zero library-specific package-name dispatches or upstream-library
   name branches (`sqlite`, `lua`, `lz4`, `cjson`, `qoi`, `stb_rect`, `cmark`,
   `tree_sitter`, `brotli`, `fnmatch`, `getopt` outside `recipe.blood` module
   registry declarations).
2. Verifies `docs/compatibility.md`, `docs/upstream-blood-watch.md`,
   `docs/porting.md`, `docs/production-spec.md`, and `README.md` exist, are clean
   UTF-8, contain zero private host paths, and pass `tools/release.py:audit_file`.
3. Exits 0 with a concise JSON summary on pass, or non-zero listing exact
   offending `file:line` entries on any violation.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Sequence

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from common import ROOT, Problem  # noqa: E402
import release  # noqa: E402

FORBIDDEN_LIBRARIES = (
    "sqlite",
    "lua",
    "lz4",
    "cjson",
    "qoi",
    "stb_rect",
    "cmark",
    "tree_sitter",
    "brotli",
    "fnmatch",
    "getopt",
)

# Match library tokens bounded away from adjacent ASCII letters so ordinary words
# such as "evaluate" do not false-match "lua", while identifiers like
# "cJSON_Parse", "SQLITE_THREADSAFE", "c2libc_fnmatch", and string literals like
# "\"sqlite\"" are always caught.
_LIB_TOKEN_RE = re.compile(
    r"(?<![A-Za-z])(" + "|".join(re.escape(t) for t in FORBIDDEN_LIBRARIES) + r")(?![A-Za-z])",
    re.IGNORECASE,
)

REQUIRED_DOCS = (
    "docs/compatibility.md",
    "docs/upstream-blood-watch.md",
    "docs/porting.md",
    "docs/production-spec.md",
    "README.md",
)

# Explicit, narrowly-scoped non-dispatch allowlists:
# 1. `compiler/src/recipe.blood` `pub fn runtime_registry()` declares the
#    curated `fnmatch` and `getopt` runtime modules (and nothing else).
_RECIPE_REGISTRY_ALLOWED_TERMS = {"fnmatch", "getopt"}
# 2. Checkout-only repository catalog harness helpers in `compiler/src/cli.blood`
#    (never invoked by compilation, lowering, linking, importing, or runtime).
_CLI_CATALOG_HELPERS = {"run_consumer", "run_update", "bench_build"}
# 3. Pure user-facing diagnostic help-text functions where library macro names
#    may appear ONLY inside `(e.g., ...)` example parentheticals inside returned
#    string literals (never in conditions, branches, or flag injection).
_HELP_TEXT_FNS = {
    ("compiler/src/gen.blood", "trouble_help"),
    ("compiler/src/suggest.blood", "external_symbol_tip"),
}

_FN_DECL_RE = re.compile(r"^\s*(?:pub\s+|priv\s+)?(?:@\w+(?:\([^)]*\))?\s+)*fn\s+(?:[A-Za-z_][A-Za-z0-9_]*\.)?([A-Za-z_][A-Za-z0-9_]*)\b")
_TEST_DECL_RE = re.compile(r'^\s*test\s+"')
_EXAMPLE_PAREN_RE = re.compile(r"\(e\.g\.,[^)]*\)")
_RETURN_HELP_LINE_RE = re.compile(r'^\s*return\s+(?:\.Some\()?"(?:\\.|[^"\\])*"\)?\s*$')


def _strip_comments_and_track_strings(text: str) -> list[tuple[int, str, str]]:
    """Return `(lineno, raw_line, code_without_comments)` for each 1-based line.

    Also preserves string literals in `code_without_comments` while blanking out
    `//` and `/* ... */` comments so string-literal dispatches are caught while
    comments do not produce false positives.
    """
    out: list[tuple[int, str, str]] = []
    in_block_comment = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        buf: list[str] = []
        i = 0
        n = len(raw)
        in_str = False
        in_char = False
        while i < n:
            ch = raw[i]
            nxt = raw[i + 1] if i + 1 < n else ""
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    buf.append("  ")
                    i += 2
                else:
                    buf.append(" ")
                    i += 1
                continue
            if in_str:
                buf.append(ch)
                if ch == "\\" and i + 1 < n:
                    buf.append(nxt)
                    i += 2
                    continue
                if ch == '"':
                    in_str = False
                i += 1
                continue
            if in_char:
                buf.append(ch)
                if ch == "\\" and i + 1 < n:
                    buf.append(nxt)
                    i += 2
                    continue
                if ch == "'":
                    in_char = False
                i += 1
                continue
            if ch == "/" and nxt == "/":
                break
            if ch == "/" and nxt == "*":
                in_block_comment = True
                buf.append("  ")
                i += 2
                continue
            if ch == '"':
                in_str = True
                buf.append(ch)
                i += 1
                continue
            if ch == "'":
                in_char = True
                buf.append(ch)
                i += 1
                continue
            buf.append(ch)
            i += 1
        out.append((lineno, raw, "".join(buf)))
    return out


def _brace_delta(code_line: str) -> int:
    """Count net `{` minus `}` outside string and character literals."""
    delta = 0
    i = 0
    n = len(code_line)
    in_str = False
    in_char = False
    while i < n:
        ch = code_line[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if in_char:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "'":
                in_char = False
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == "'":
            in_char = True
        elif ch == "{":
            delta += 1
        elif ch == "}":
            delta -= 1
        i += 1
    return delta


def collect_source_files(root: Path) -> list[Path]:
    """Collect non-test compiler sources and non-musl runtime sources."""
    files: list[Path] = []
    comp_dir = root / "compiler" / "src"
    if comp_dir.is_dir():
        for p in sorted(comp_dir.glob("*.blood")):
            name = p.name
            if name.endswith("_tests.blood"):
                continue
            if name == "oracle_assets.blood" or name.startswith("assets"):
                continue
            files.append(p)
    rt_dir = root / "runtime"
    if rt_dir.is_dir():
        for p in sorted(rt_dir.rglob("*.blood")):
            rel_parts = p.relative_to(rt_dir).parts
            if "musl" in rel_parts:
                continue
            files.append(p)
    return files


def audit_blood_source(rel: str, text: str) -> list[dict[str, Any]]:
    """Audit one Blood source file for library-specific branches or references."""
    violations: list[dict[str, Any]] = []
    depth = 0
    current_fn: str | None = None
    in_inline_test = False
    block_start_depth = 0

    for lineno, _raw, code in _strip_comments_and_track_strings(text):
        stripped = code.strip()
        if depth == 0 and stripped:
            if _TEST_DECL_RE.match(code):
                in_inline_test = True
                current_fn = None
                block_start_depth = 0
            else:
                m_fn = _FN_DECL_RE.match(code)
                if m_fn:
                    current_fn = m_fn.group(1)
                    in_inline_test = False
                    block_start_depth = 0

        if stripped and not in_inline_test:
            matches = list(_LIB_TOKEN_RE.finditer(code))
            if matches:
                # 1. `recipe.blood:runtime_registry()` declares `fnmatch` and `getopt`.
                if rel == "compiler/src/recipe.blood" and current_fn == "runtime_registry":
                    bad = [m.group(1) for m in matches if m.group(1).lower() not in _RECIPE_REGISTRY_ALLOWED_TERMS]
                    if bad:
                        violations.append({
                            "site": f"{rel}:{lineno}",
                            "kind": "genericity",
                            "token": bad[0],
                            "context": current_fn,
                            "line": stripped[:160],
                        })
                # 2. Checkout-only repo catalog runner functions in `cli.blood`.
                elif rel == "compiler/src/cli.blood" and current_fn in _CLI_CATALOG_HELPERS:
                    pass
                # 3. Diagnostic example text strictly inside `(e.g., ...)` on pure return lines.
                elif (rel, current_fn) in _HELP_TEXT_FNS and _RETURN_HELP_LINE_RE.match(code):
                    scrubbed = _EXAMPLE_PAREN_RE.sub("", code)
                    leftover = _LIB_TOKEN_RE.search(scrubbed)
                    if leftover:
                        violations.append({
                            "site": f"{rel}:{lineno}",
                            "kind": "genericity",
                            "token": leftover.group(1),
                            "context": current_fn or "<top-level>",
                            "line": stripped[:160],
                        })
                else:
                    violations.append({
                        "site": f"{rel}:{lineno}",
                        "kind": "genericity",
                        "token": matches[0].group(1),
                        "context": current_fn or "<top-level>",
                        "line": stripped[:160],
                    })

        delta = _brace_delta(code)
        prev_depth = depth
        depth = max(0, depth + delta)
        if depth == block_start_depth and prev_depth > block_start_depth:
            current_fn = None
            in_inline_test = False
        elif depth == 0 and delta == 0 and stripped.endswith("}"):
            current_fn = None
            in_inline_test = False

    return violations


def audit_doc_file(root: Path, rel: str) -> list[dict[str, Any]]:
    """Verify one documentation file exists, is clean UTF-8, has no private paths, and passes release.audit_file."""
    violations: list[dict[str, Any]] = []
    path = root / rel
    if not path.is_file() or path.is_symlink():
        violations.append({
            "site": f"{rel}:1",
            "kind": "doc_missing",
            "message": f"required documentation file missing or symlink: {rel}",
        })
        return violations

    data = path.read_bytes()
    if not data.strip():
        violations.append({
            "site": f"{rel}:1",
            "kind": "doc_empty",
            "message": f"documentation file is empty: {rel}",
        })
        return violations

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        violations.append({
            "site": f"{rel}:1",
            "kind": "doc_utf8",
            "message": f"invalid UTF-8 in {rel}: {exc}",
        })
        return violations

    root_str = str(root)
    for lineno, line in enumerate(text.splitlines(), 1):
        if root_str in line or release.FORBIDDEN.search(line):
            violations.append({
                "site": f"{rel}:{lineno}",
                "kind": "doc_private_path",
                "message": "private or host-specific path detected",
                "line": line.strip()[:160],
            })

    try:
        release.audit_file(rel, data)
    except Problem as exc:
        violations.append({
            "site": f"{rel}:1",
            "kind": "release_audit",
            "message": str(exc),
        })

    return violations


def run_audit(root: Path = ROOT) -> dict[str, Any]:
    """Run the full genericity and documentation hygiene audit against `root`."""
    sources = collect_source_files(root)
    violations: list[dict[str, Any]] = []

    for path in sources:
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            violations.append({
                "site": f"{rel}:1",
                "kind": "source_read",
                "message": str(exc),
            })
            continue
        violations.extend(audit_blood_source(rel, text))

    for rel in REQUIRED_DOCS:
        violations.extend(audit_doc_file(root, rel))

    return {
        "ok": len(violations) == 0,
        "schema": 1,
        "audited_sources": len(sources),
        "audited_docs": len(REQUIRED_DOCS),
        "violations_count": len(violations),
        "violations": violations,
    }


def self_test() -> int:
    """Verify positive allowances and negative rejections on synthetic fixtures."""
    checks = 0

    # 1. Negative: library-specific dispatch in compiler/driver/unit/runtime must fail
    for rel, snippet, expected_tok in (
        ("compiler/src/driver.blood", 'pub fn build_it(pkg: str) {\n    if pkg == "sqlite" { return }\n}\n', "sqlite"),
        ("compiler/src/unit.blood", 'pub fn emit_fn(name: str) {\n    if name.starts_with("lua_") { return }\n}\n', "lua"),
        ("compiler/src/link.blood", 'pub fn resolve(s: str) {\n    if s == "lz4" { return }\n}\n', "lz4"),
        ("compiler/src/import_db.blood", 'pub fn classify(p: str) {\n    if p.contains("brotli") { return }\n}\n', "brotli"),
        ("compiler/src/recipe.blood", 'pub fn parse_recipe(n: str) {\n    if n == "fnmatch" { return }\n}\n', "fnmatch"),
        ("compiler/src/recipe.blood", 'pub fn runtime_registry() {\n    let x = "sqlite"\n}\n', "sqlite"),
        ("compiler/src/gen.blood", 'priv fn trouble_help(w: str) -> Option<str> {\n    if w.contains("sqlite") { return .None }\n    .None\n}\n', "sqlite"),
        ("compiler/src/cli.blood", 'pub fn run_translate_batch(k: str) {\n    if k == "cjson" { return }\n}\n', "cjson"),
        ("runtime/os_fs.blood", 'pub fn Cx.open_file(p: str) {\n    if p == "qoi" { return }\n}\n', "qoi"),
        ("runtime/alloc.blood", 'pub fn Cx.malloc_custom(s: str) {\n    let x = "tree_sitter"\n}\n', "tree_sitter"),
        ("runtime/cx.blood", 'pub fn Cx.check(s: str) {\n    let x = "stb_rect"\n}\n', "stb_rect"),
        ("compiler/src/expr.blood", 'pub fn lower_expr(s: str) {\n    let x = "cmark"\n}\n', "cmark"),
        ("runtime/stdio.blood", 'pub fn Cx.helper(s: str) {\n    let x = "getopt"\n}\n', "getopt"),
    ):
        v = audit_blood_source(rel, snippet)
        if len(v) != 1 or v[0]["token"].lower() != expected_tok or not v[0]["site"].endswith(":2"):
            raise AssertionError(f"expected violation for {rel} ({expected_tok}), got {v}")
        checks += 1

    # 2. Positive: ordinary words ("evaluate"), comments, inline tests, recipe registry, and (e.g., ...) hints pass
    for rel, snippet in (
        ("compiler/src/expr.blood", "// Comment mentioning sqlite, lua, cjson, getopt\npub fn evaluate_const() -> i32 { 1 }\n"),
        ("compiler/src/recipe.blood", 'pub fn runtime_registry() {\n    let a = "fnmatch"\n    let b = "getopt"\n}\n'),
        ("compiler/src/scaffold.blood", 'test "sample signature" {\n    let s = "cJSON_Parse"\n}\n'),
        ("compiler/src/gen.blood", 'priv fn trouble_help(w: str) -> Option<str> {\n    return .Some("disable threading (e.g., \\"SQLITE_THREADSAFE\\": 0)")\n}\n'),
    ):
        v = audit_blood_source(rel, snippet)
        if v:
            raise AssertionError(f"unexpected violation for {rel}: {v}")
        checks += 1

    # 3. Negative: private host path and missing doc file caught by audit_doc_file
    with tempfile.TemporaryDirectory(prefix="c2blood-audit-selftest-") as tmp:
        tmp_root = Path(tmp)
        (tmp_root / "docs").mkdir()
        bad_doc = tmp_root / "docs" / "bad.md"
        bad_doc.write_bytes(b"path: /" + b"Users/someone/project\n")
        v_bad = audit_doc_file(tmp_root, "docs/bad.md")
        if not any(item["kind"] == "doc_private_path" and item["site"] == "docs/bad.md:1" for item in v_bad):
            raise AssertionError(f"failed to flag private host path: {v_bad}")
        checks += 1

        v_missing = audit_doc_file(tmp_root, "docs/missing.md")
        if not any(item["kind"] == "doc_missing" for item in v_missing):
            raise AssertionError(f"failed to flag missing doc: {v_missing}")
        checks += 1

    return checks


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit c2blood compiler/runtime genericity and v1.0 documentation hygiene."
    )
    parser.add_argument("--self-test", action="store_true", help="Run synthetic positive and negative audit self-tests")
    args = parser.parse_args(argv)

    if args.self_test:
        count = self_test()
        print(json.dumps({"ok": True, "self_test_checks": count}, sort_keys=True))
        return 0

    report = run_audit(ROOT)
    print(json.dumps(report, sort_keys=True))
    if not report["ok"]:
        for v in report["violations"]:
            detail = v.get("token") or v.get("message") or v.get("kind")
            print(f"VIOLATION {v['site']}: {v['kind']} ({detail})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

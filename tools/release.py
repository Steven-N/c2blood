"""Produce and optionally rehearse a private source archive from a clean commit."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

from build import VERSION, exclusive, fingerprint, rename_exchange
from common import BUILD, ROOT, Problem, checked, hashes, run, save_json, sha
from inputs import require

NAME = "c2blood-" + VERSION
ARCHIVE = NAME + ".tar.gz"
AREAS = {"catalog", "compiler", "docs", "evidence", "include", "notices", "packaging",
         "recipes", "runtime", "tests", "tools"}
TOP = {"AGENTS.md", "c2blood", "ci", "dev", "install.sh", "LICENSE", "README.md", "REPORT.md", "STATUS.md",
       "PROVENANCE.md", "sources.lock.json", ".gitignore"}
TEXT = {".md", ".json", ".txt", ".blood", ".c", ".h", ".py", ".yml", ".sh", ".rb",
        ".cmake", ".ini", ".cmd", ".ps1"}
CAPTURE_WRAPPERS = {"c2blood-cc", "c2blood-ar"}
EXTENSIONLESS_NOTICES = {"COPYRIGHT", "LICENSE"}

ASSET_FILE_MAX_BYTES = 1 * 1024 * 1024
ASSET_TOTAL_MAX_BYTES = 4 * 1024 * 1024
MEMBER_MAX_BYTES = 16 * 1024 * 1024
ARCHIVE_MAX_BYTES = 64 * 1024 * 1024

FIXTURE = "tests/fixtures/independent.lz4"
FIXTURE_SHA = "18ea71b94828c6e4a873ac048fcfbac9993116ba7039345cca330d2ae372e06f"
FORBIDDEN = re.compile(
    r"(?<![\w.])/(?:Users|Volumes|home|private|Applications|var/folders)/"
    r"|file:/{3}(?!/)|[A-Za-z]:\\Users\\|-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"
    r"|(?:ghp|github_pat|sk_live)_[A-Za-z0-9_]{20,}"
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def is_capture_wrapper(relative):
    path = relative if isinstance(relative, PurePosixPath) else PurePosixPath(relative)
    if path.name not in CAPTURE_WRAPPERS:
        return False
    if len(path.parts) == 1:
        return True
    return len(path.parts) <= 3 and path.parts[0] in ("tools", "packaging")


def is_extensionless_notice(relative):
    path = relative if isinstance(relative, PurePosixPath) else PurePosixPath(relative)
    if path.name not in EXTENSIONLESS_NOTICES:
        return False
    if len(path.parts) == 1:
        return True
    return path.parts[0] in ("notices", "runtime", "catalog", "packaging", "docs")


def is_embedded_asset_source(name):
    if name in ("compiler/src/assets.blood", "compiler/src/oracle_assets.blood"):
        return True
    return name.startswith("compiler/src/assets_") and name.endswith(".blood")


def audit_asset_layout(sizes_by_path, *, allow_legacy_only=True):
    """Enforce §3.5 embedded asset file/total budgets and five-file split hygiene."""
    asset_sizes = {p: sz for p, sz in sizes_by_path.items() if is_embedded_asset_source(p)}
    has_split = any(p.startswith("compiler/src/assets_") and p.endswith(".blood") for p in asset_sizes)
    has_legacy = "compiler/src/assets.blood" in asset_sizes
    if has_legacy and (has_split or not allow_legacy_only):
        raise Problem("legacy compiler/src/assets.blood is forbidden once five-file assets_*.blood split lands")
    total = 0
    for path, size in sorted(asset_sizes.items()):
        require(0 <= size <= ASSET_FILE_MAX_BYTES,
                f"embedded asset source {path} exceeds 1 MiB budget ({size} > {ASSET_FILE_MAX_BYTES})")
        total += size
    require(total <= ASSET_TOTAL_MAX_BYTES,
            f"total embedded asset sources exceed 4 MiB budget ({total} > {ASSET_TOTAL_MAX_BYTES})")
    return {"files": len(asset_sizes), "total_bytes": total, "split": has_split}


def check_asset_budgets(root=ROOT, *, allow_legacy_only=True):
    src_dir = Path(root) / "compiler" / "src"
    require(src_dir.is_dir(), f"missing compiler/src directory under {root}")
    sizes = {}
    for p in sorted(src_dir.glob("*.blood")):
        rel = f"compiler/src/{p.name}"
        if is_embedded_asset_source(rel):
            sizes[rel] = p.stat().st_size
    return audit_asset_layout(sizes, allow_legacy_only=allow_legacy_only)


def member_path(entry):
    path = PurePosixPath(entry.name)
    require((entry.isdir() or entry.isfile()) and not path.is_absolute() and path.parts
            and path.parts[0] == NAME and ".." not in path.parts and "\\" not in entry.name
            and path.as_posix() == entry.name.rstrip("/"), f"unsafe archive path or type {entry.name!r}")
    relative = PurePosixPath(*path.parts[1:])
    if relative.parts:
        is_workflow = (len(relative.parts) == 3 and relative.parts[0] == ".github" and
                       relative.parts[1] == "workflows" and relative.parts[2].endswith(".yml") and
                       not relative.parts[2].startswith("."))
        is_workflow_dir = (entry.isdir() and relative.parts in ((".github",), (".github", "workflows")))
        require(relative.parts[0] in AREAS or relative.as_posix() in TOP
                or is_capture_wrapper(relative) or is_workflow or is_workflow_dir,
                f"unexpected top-level path {entry.name}")
        require(relative.as_posix() == ".gitignore" or is_workflow or is_workflow_dir or
                all(not p.startswith(".") and p != "__pycache__" and not p.endswith(".dSYM")
                    for p in relative.parts), f"private path in archive {entry.name}")
    if not entry.isdir():
        require(0 <= entry.size < MEMBER_MAX_BYTES, f"oversize file {entry.name}")
        expected_exec = relative.as_posix() in ("ci", "c2blood", "dev", "install.sh") or is_capture_wrapper(relative)
        require(expected_exec == bool(entry.mode & 0o111),
                f"unexpected executable bit {entry.name}")
    return relative


def audit_file(name, data, *, reject_legacy_assets=False):
    if name == FIXTURE:
        require(digest(data) == FIXTURE_SHA, "unexpected binary fixture")
        return
    require(len(data) < MEMBER_MAX_BYTES, f"oversize file {name}")
    if name == "compiler/src/assets.blood" and (
        reject_legacy_assets or (ROOT / "compiler/src/assets_rt.blood").exists()
    ):
        raise Problem("legacy compiler/src/assets.blood is forbidden after five-file assets_* split")
    if is_embedded_asset_source(name):
        require(len(data) <= ASSET_FILE_MAX_BYTES,
                f"embedded asset source {name} exceeds 1 MiB budget ({len(data)} > {ASSET_FILE_MAX_BYTES})")
    rel = PurePosixPath(name)
    require(name in TOP or rel.suffix in TEXT or is_capture_wrapper(rel) or is_extensionless_notice(rel),
            f"unrecognized artifact {name}")
    require(b"\0" not in data, f"binary content in {name}")
    text = data.decode("utf-8")
    require(str(ROOT) not in text and not FORBIDDEN.search(text),
            f"private data or host-dependent path in {name}")
    if name.startswith("catalog/") and name.endswith(".blood"):
        require(not any(mark in text for mark in ("allow_ffi", "extern service",
                                                  "std.sys.Process", "std.sys.Net")),
                f"unexpected host dependency in {name}")
        if not name.startswith(("catalog/packages/sqlite_fs/", "catalog/examples/sql_disk/")):
            require(not any(mark in text for mark in ("std.sys.Fs", "std.sys.Env")),
                    f"unexpected host dependency in {name}")


def inspect(archive, dest=None):
    """Validate the entire member list and budgets before extracting any file."""
    manifest = {}
    sizes = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        entries = tar.getmembers()
        paths = [(entry, member_path(entry)) for entry in entries]
        names = [str(path).casefold() for _, path in paths]
        require(len(names) == len(set(names)), "archive name collision")
        require(sum(entry.size for entry, _ in paths) < ARCHIVE_MAX_BYTES, "oversized release")
        reject_legacy = any(str(path) == "compiler/src/assets_rt.blood" for _, path in paths)
        for entry, path in paths:
            if entry.isdir():
                continue
            with tar.extractfile(entry) as f:
                data = f.read()
            rel = str(path)
            audit_file(rel, data, reject_legacy_assets=reject_legacy)
            manifest[rel] = digest(data)
            sizes[rel] = len(data)
        audit_asset_layout(sizes)
        require(TOP <= set(manifest) and FIXTURE in manifest, "missing required release files")
        if dest is not None:
            dest.mkdir()
            for entry, path in paths:
                if entry.isdir():
                    continue
                target = checked(dest, path)
                target.parent.mkdir(exist_ok=True, parents=True)
                with tar.extractfile(entry) as f, target.open("xb") as out:
                    shutil.copyfileobj(f, out)
                target.chmod(0o755 if entry.mode & 0o111 else 0o644)
            require(hashes(dest) == manifest, "extracted files differ from archive")
    return manifest


def check_version_sync():
    """Require tools/build.py VERSION to match C2BLOOD_VERSION in compiler/src/driver.blood."""
    driver = checked(ROOT, "compiler/src/driver.blood")
    m = re.search(r'(?m)^pub const C2BLOOD_VERSION:\s*str\s*=\s*"([^"]+)"\s*$', driver.read_text())
    require(m is not None, "missing C2BLOOD_VERSION constant in compiler/src/driver.blood")
    require(m.group(1) == VERSION,
            f"version drift: tools/build.py has {VERSION!r} but compiler/src/driver.blood has {m.group(1)!r}")
    formula = checked(ROOT, "packaging/homebrew/c2blood.rb")
    if formula.is_file():
        fm = re.search(r'(?m)^\s*version\s+"([^"]+)"\s*$', formula.read_text())
        require(fm is not None and fm.group(1) == VERSION,
                f"version drift: packaging/homebrew/c2blood.rb does not match {VERSION!r}")
    return VERSION


def self_test():
    """Exercise refusals and allowances using synthetic paths, without opening those locations."""
    check_version_sync()
    check_asset_budgets(ROOT)
    if (ROOT / ".git").exists():
        reject_legacy = (ROOT / "compiler/src/assets_rt.blood").exists()
        tracked = git("ls-files", "-z").decode().split("\0")[:-1]
        for rel in tracked:
            p = checked(ROOT, rel)
            if p.is_file():
                audit_file(rel, p.read_bytes(), reject_legacy_assets=reject_legacy)
    cases = 0

    # Positive path & content allowances
    for rel, mode, sample in (
        (".github/workflows/ci.yml", 0o644, b"name: ci\n"),
        ("dev", 0o755, b"#!/bin/sh\n"),
        ("install.sh", 0o755, b"#!/bin/sh\n"),
        ("packaging/homebrew/c2blood.rb", 0o644, b"class C2blood; end\n"),
        ("packaging/toolchain.cmake", 0o644, b"set(FOO 1)\n"),
        ("tests/sample.ini", 0o644, b"[section]\nk=v\n"),
        ("packaging/build.cmd", 0o644, b"@echo off\n"),
        ("packaging/install.ps1", 0o644, b"$ErrorActionPreference = 'Stop'\n"),
        ("c2blood-cc", 0o755, b"#!/bin/sh\nexec clang \"$@\"\n"),
        ("tools/c2blood-ar", 0o755, b"#!/bin/sh\nexec ar \"$@\"\n"),
        ("runtime/musl/1.2.6/COPYRIGHT", 0o644, b"musl copyright notice\n"),
        ("runtime/musl/1.2.6/src/regex/fnmatch.c", 0o644, b"int fnmatch(void);\n"),
        ("notices/LICENSE", 0o644, b"MIT License\n"),
    ):
        ti = tarfile.TarInfo(NAME + "/" + rel)
        ti.type = tarfile.REGTYPE
        ti.mode = mode
        ti.size = len(sample)
        require(member_path(ti).as_posix() == rel, f"valid release path rejected: {rel}")
        audit_file(rel, sample)

    # Positive split five-file asset budget check
    audit_asset_layout({
        "compiler/src/assets_rt.blood": 600 * 1024,
        "compiler/src/assets_inc.blood": 120 * 1024,
        "compiler/src/assets_musl.blood": 256 * 1024,
        "compiler/src/assets_wrappers.blood": 32 * 1024,
        "compiler/src/oracle_assets.blood": 64 * 1024,
    }, allow_legacy_only=False)

    # Negative archive member path/type/mode/size checks
    for path, kind, mode, size in (
        ("../escape", tarfile.REGTYPE, 0o644, 1),
        ("/outside", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/recipes/../../x", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/catalog/link", tarfile.SYMTYPE, 0o644, 0),
        (NAME + "/catalog/hard", tarfile.LNKTYPE, 0o644, 0),
        (NAME + "/tools/.local/root", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/.github/secret.txt", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/.hidden/x", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/compiler/__pycache__/obj", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/vendor/musl/fnmatch.c", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/tools/c2blood-cc", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/dev", tarfile.REGTYPE, 0o644, 1),
        (NAME + "/docs/too_big.txt", tarfile.REGTYPE, 0o644, MEMBER_MAX_BYTES),
    ):
        entry = tarfile.TarInfo(path)
        entry.type = kind
        entry.mode = mode
        entry.size = size
        try:
            member_path(entry)
        except Problem:
            cases += 1
        else:
            raise Problem(f"failed to reject {path}")

    # Negative file content & single-file asset budget checks
    for path, data, reject_legacy in (
        ("tools/test.md", b"/" + b"Users/example/x", False),
        ("tools/link.md", b"file:" + b"///tmp/example", False),
        ("catalog/examples/t.blood", b"allow_ffi", False),
        ("tests/module.py", b"a\0", False),
        ("tools/private.pem", b"value", False),
        (FIXTURE, b"different", False),
        ("compiler/src/assets_rt.blood", b"a" * (ASSET_FILE_MAX_BYTES + 1), False),
        ("compiler/src/oracle_assets.blood", b"a" * (ASSET_FILE_MAX_BYTES + 1), False),
        ("compiler/src/assets.blood", b"namespace port\n", True),
    ):
        try:
            audit_file(path, data, reject_legacy_assets=reject_legacy)
        except Problem:
            cases += 1
        else:
            raise Problem(f"failed to reject {path}")

    # Negative aggregate asset budget & legacy-coexistence checks
    for bad_layout, allow_legacy, label in (
        (
            {
                "compiler/src/assets.blood": 1024,
                "compiler/src/assets_rt.blood": 1024,
            },
            True,
            "legacy assets.blood coexisting with assets_rt.blood",
        ),
        (
            {
                "compiler/src/assets_rt.blood": 950 * 1024,
                "compiler/src/assets_inc.blood": 950 * 1024,
                "compiler/src/assets_musl.blood": 950 * 1024,
                "compiler/src/assets_wrappers.blood": 950 * 1024,
                "compiler/src/oracle_assets.blood": 950 * 1024,
            },
            False,
            "aggregate embedded assets > 4 MiB",
        ),
        (
            {"compiler/src/assets.blood": 1024},
            False,
            "legacy assets.blood forbidden when split required",
        ),
    ):
        try:
            audit_asset_layout(bad_layout, allow_legacy_only=allow_legacy)
        except Problem:
            cases += 1
        else:
            raise Problem(f"failed to reject {label}")

    return cases


def git(*args):
    return run(["git", "--no-optional-locks", *args],
               env={"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})


def make_archive(revision):
    raw = git("archive", "--format=tar", f"--prefix={NAME}/", revision)
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=buf, mode="wb", mtime=0, compresslevel=9) as f:
        f.write(raw)
    return buf.getvalue()


def checksums(directory):
    return "".join(f"{sha(directory / f)}  {f}\n" for f in (ARCHIVE, "verification.json"))


def existing_release(directory):
    require(directory.is_dir() and {p.name for p in directory.iterdir()} ==
            {ARCHIVE, "verification.json", "SHA256SUMS"}, "unexpected files in release directory")
    for name in (ARCHIVE, "verification.json", "SHA256SUMS"):
        require(checked(directory, name).is_file(), f"invalid release file {name}")
    require(checksums(directory) == (directory / "SHA256SUMS").read_text(),
            "existing release checksum mismatch")
    report = json.loads((directory / "verification.json").read_text())
    require(isinstance(report, dict) and type(report.get("rehearsed")) is bool and
            report.get("sha256") == sha(directory / ARCHIVE), "release record does not match archive")
    return report


def publish(directory, destination):
    # Swap only an intact, owned release. Interruption before the swap keeps
    # the prior archive, checksums and evidence together.
    report = existing_release(directory)
    if destination.exists():
        old = existing_release(destination)
        require(old["sha256"] == report["sha256"],
                "archive version already exists with different contents")
        if old.get("rehearsed") and not report["rehearsed"]:
            return old
        rename_exchange(directory, destination)
    else:
        os.rename(directory, destination)
    return existing_release(destination)


def test_publish():
    """Exercise replacement, refusal and retention inside disposable staging."""
    with tempfile.TemporaryDirectory(prefix="publish test ", dir=BUILD) as tmp:
        target = Path(tmp) / "dist"

        def stage(name, rehearsed, data=b"candidate"):
            folder = Path(tmp) / name
            folder.mkdir()
            (folder / ARCHIVE).write_bytes(data)
            save_json(folder / "verification.json", dict(sha256=digest(data), rehearsed=rehearsed))
            (folder / "SHA256SUMS").write_text(checksums(folder))
            return folder

        require(not publish(stage("first", False), target)["rehearsed"], "missing initial release")
        require(publish(stage("second", True), target)["rehearsed"], "missing verified release")
        before = hashes(target)
        require(publish(stage("third", False), target)["rehearsed"], "verification was lost")
        require(before == hashes(target), "verification was replaced")

        def refused(src, expected):
            old = hashes(target)
            try:
                publish(src, target)
            except Problem as err:
                require(expected in str(err), f"unexpected publication failure: {err}")
            else:
                raise Problem("published an invalid release")
            require(old == hashes(target), "refused publication modified the destination")

        refused(stage("rebuilt", True, b"different"), "different contents")
        for index, name in enumerate((ARCHIVE, "verification.json")):
            broken = stage("broken" + str(index), True)
            (broken / name).write_bytes(b"corrupted")
            refused(broken, "checksum mismatch")
        (target / "other.txt").write_text("unrelated")
        refused(stage("unrelated", True), "unexpected files")
        return 7


def release(rehearse):
    check_version_sync()
    check_asset_budgets(ROOT)
    require((ROOT / ".git").is_dir() and not (ROOT / ".git").is_symlink(),
            "assemble a release in the independent Git checkout")
    require(Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() == ROOT,
            "incorrect Git root")
    require(not git("status", "--porcelain", "--untracked-files=all"),
            "commit source changes before assembling a release")
    revision = git("rev-parse", "HEAD^{commit}").decode().strip()
    files = git("ls-files", "-z").decode().split("\0")[:-1]
    require(all(checked(ROOT, name).is_file() for name in files), "invalid working tree entry")
    raw = make_archive(revision)
    require(raw == make_archive(revision), "nonreproducible archive")
    manifest = inspect(raw)
    require(manifest == {name: sha(ROOT / name) for name in files},
            "archive differs from tracked files")
    report = dict(archive=ARCHIVE, sha256=digest(raw), bytes=len(raw), revision=revision,
                  files=len(files), tree_sha256=fingerprint(manifest), reproduced=True,
                  scanner_rejections=self_test(), publication_checks=test_publish(), rehearsed=False)
    target = checked(ROOT, "dist")
    with tempfile.TemporaryDirectory(prefix="release candidate ", dir=BUILD) as staging:
        staging = Path(staging)
        product = staging / "dist"
        product.mkdir()
        (product / ARCHIVE).write_bytes(raw)
        if rehearse:
            from rehearse import exercise
            root = staging / NAME
            inspect((product / ARCHIVE).read_bytes(), root)
            report.update(rehearsed=True, rehearsal=exercise(root, manifest))
        require(git("rev-parse", "HEAD^{commit}").decode().strip() == revision and
                not git("status", "--porcelain", "--untracked-files=all"),
                "source changed during release verification")
        save_json(product / "verification.json", report)
        (product / "SHA256SUMS").write_text(checksums(product))
        return publish(product, target)


if __name__ == "__main__":
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--rehearse", action="store_true", help="extract and run the offline release gates")
    options.add_argument("--self-test", action="store_true", help="test archive validation and publication without packaging")
    args = options.parse_args()
    try:
        with exclusive():
            if args.self_test:
                print(f"PASS {self_test()} archive scanner and {test_publish()} publication checks")
            else:
                result = release(args.rehearse)
                print(f"{result['sha256']}  dist/{ARCHIVE}")
                print("Offline rehearsal:", "passed" if result["rehearsed"] else "not run")
    except (Problem, OSError, ValueError, tarfile.TarError, subprocess.TimeoutExpired) as error:
        sys.exit(f"release: {error}")

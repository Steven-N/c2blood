#!/usr/bin/env python3
"""Stdlib-only validator and replayer for c2blood-failure-bundle-v1 bundles."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import selectors
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

BUNDLE_SCHEMA = "c2blood-failure-bundle-v1"
SIG_SCHEMA = "c2r2-sig-v1"

C2R2_MAGIC = b"C2R2"
C2R2_MAX_PAYLOAD = 64 * 1024 * 1024
C2R2_STDERR_CAP = 1 * 1024 * 1024
C2R2_CHUNK_BYTES = 64 * 1024
C2R2_DEFAULT_TIMEOUT = 45.0
C2R2_KILL_GRACE = 2.0

TAG_OK = 0
TAG_REJECTED = 1
TAG_GUEST_FAULT = 2
TAG_GUEST_EXCEPTION = 3
TAG_HOST_ERROR = 4

TAG_NAMES = {
    TAG_OK: "ok",
    TAG_REJECTED: "rejected",
    TAG_GUEST_FAULT: "guest_fault",
    TAG_GUEST_EXCEPTION: "guest_exception",
    TAG_HOST_ERROR: "host_error",
}

FAULT_NAMES = {
    0: "FAULT_NONE",
    1: "FAULT_OOB",
    2: "FAULT_STACK",
    3: "FAULT_CALL",
    4: "FAULT_BAD_FREE",
    5: "FAULT_DOUBLE_FREE",
    6: "FAULT_HEAP",
    7: "FAULT_STEP_LIMIT",
    8: "FAULT_NULL_DEREF",
    9: "FAULT_RO_WRITE",
    10: "FAULT_CANARY",
    11: "FAULT_BAD_JMP",
    12: "FAULT_UNREACHABLE",
}

FAULT_GROUP = 0x6661756C
EXIT_GROUP = 0x65786974

_STREAM_HDR = struct.Struct("<4sI")
_REC_HDR = struct.Struct("<IB3sI")
_REQ_HDR = struct.Struct("<III")
_FAULT_HDR = struct.Struct("<B3sIIQIIII")
assert _FAULT_HDR.size == 36

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PHASES = {"build", "stream", "classify", "compare"}
_MANIFEST_KEYS = {
    "schema",
    "id",
    "group",
    "created_utc",
    "tool",
    "target",
    "batch",
    "failure",
    "bisection",
    "files",
}
_TOOL_KEYS = {"c2blood_version", "blood_version", "host", "opt"}
_TARGET_KEYS = {"package", "recipe_sha256", "oracle_json_sha256"}
_BATCH_KEYS = {"record_count", "committed_record_count", "sha256"}
_FAILURE_KEYS = {"index", "unknown_failing_index", "signature"}
_BISECTION_KEYS = {
    "deterministic",
    "determinism_trials",
    "prefix_len",
    "single_record",
    "minimized",
    "minimal",
    "trials",
    "verified",
    "artifact",
}
_SIG_KEYS = {"schema", "phase", "original_op", "expected", "actual"}
_EXPECTED_KEYS = {"kind", "tag", "payload_sha256", "exit_code", "signal"}
_ACTUAL_KEYS = {
    "kind",
    "tag",
    "payload_sha256",
    "fault_code",
    "fault_addr",
    "sp",
    "brk",
    "exc_group",
    "exc_code",
    "exc_msg",
    "exc_data",
    "message_sha256",
    "stderr_sha256",
    "exit_code",
    "signal",
}
_FAULT_FIELD_KEYS = (
    "fault_code",
    "fault_addr",
    "sp",
    "brk",
    "exc_group",
    "exc_code",
    "exc_msg",
    "exc_data",
)
_SYSTEM_LINKS = {"/tmp", "/var", "/etc"} if sys.platform == "darwin" else set()


class ReproError(Exception):
    """Raised on bundle validation, C2R2 framing, or replay errors."""


def _require(ok: bool, msg: str) -> None:
    if not ok:
        raise ReproError(msg)


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _parse_json_strict(raw: str, label: str) -> Any:
    def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ReproError(f"{label}: duplicate JSON key {k!r}")
            out[k] = v
        return out

    def _reject_const(tok: str) -> Any:
        raise ReproError(f"{label}: invalid JSON constant {tok!r}")

    try:
        return json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_const)
    except json.JSONDecodeError as exc:
        raise ReproError(f"{label}: invalid JSON: {exc}") from exc


def _validate_rel_file(name: Any, label: str) -> PurePosixPath:
    _require(isinstance(name, str) and bool(name), f"{label}: filename must be a nonempty string")
    _require("\0" not in name and "\\" not in name, f"{label}: unsafe characters in path {name!r}")
    _require(not name.startswith("/") and not name.endswith("/"), f"{label}: unsafe path {name!r}")
    rel = PurePosixPath(name)
    _require(not rel.is_absolute() and bool(rel.parts), f"{label}: unsafe path {name!r}")
    for part in rel.parts:
        _require(part not in ("", ".", ".."), f"{label}: path traversal in {name!r}")
    _require(rel.as_posix() == name, f"{label}: non-canonical path {name!r}")
    return rel


def _resolve_bundle_dir(raw: str | Path) -> Path:
    s = str(raw)
    _require(bool(s) and "\0" not in s and "\\" not in s, f"unsafe bundle path {raw!r}")
    p = Path(s)
    if p.is_absolute():
        cur = Path(p.anchor)
        parts = p.parts[1:]
    else:
        cur = Path.cwd().resolve()
        parts = p.parts
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            if str(cur) not in _SYSTEM_LINKS and cur.is_symlink():
                raise ReproError(f"unsafe symlink in bundle path: {cur}")
            cur = cur.parent
            continue
        cur = cur / part
        if str(cur) not in _SYSTEM_LINKS and cur.is_symlink():
            raise ReproError(f"unsafe symlink in bundle path: {cur}")
    _require(cur.exists(), f"bundle directory not found: {cur}")
    _require(not cur.is_symlink(), f"bundle path must not be a symlink: {cur}")
    _require(cur.is_dir(), f"bundle path is not a directory: {cur}")
    return cur


def _checked_bundle_child(bundle_dir: Path, rel: PurePosixPath) -> Path:
    cur = bundle_dir
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ReproError(f"symlink forbidden inside bundle: {rel.as_posix()}")
    return cur


def _audit_bundle_tree(bundle_dir: Path) -> set[str]:
    """Walk bundle_dir without following symlinks; reject symlinks and non-regular entries."""
    regular_files: set[str] = set()
    stack: list[tuple[Path, PurePosixPath]] = [(bundle_dir, PurePosixPath())]
    while stack:
        current, prefix = stack.pop()
        with os.scandir(current) as it:
            for entry in it:
                st = os.lstat(entry.path)
                rel = prefix / entry.name if prefix.parts else PurePosixPath(entry.name)
                if stat.S_ISLNK(st.st_mode):
                    raise ReproError(f"symlink forbidden inside bundle: {rel.as_posix()}")
                if stat.S_ISDIR(st.st_mode):
                    stack.append((Path(entry.path), rel))
                elif stat.S_ISREG(st.st_mode):
                    regular_files.add(rel.as_posix())
                else:
                    raise ReproError(f"non-regular file entry inside bundle: {rel.as_posix()}")
    return regular_files


# ============================================================================
# C2R2 Wire Protocol Primitives (shared interface for Wave C2 harness.py)
# ============================================================================

def encode_fault_header(
    *,
    fault_code: int,
    fault_addr: int = 0,
    sp: int = 0,
    brk: int = 0,
    exc_group: int = 0,
    exc_code: int = 0,
    exc_msg: int = 0,
    exc_data: int = 0,
) -> bytes:
    _require(0 <= fault_code <= 0xFF, f"fault_code out of range: {fault_code}")
    for name, val in (
        ("fault_addr", fault_addr),
        ("sp", sp),
        ("exc_group", exc_group),
        ("exc_code", exc_code),
        ("exc_msg", exc_msg),
        ("exc_data", exc_data),
    ):
        _require(0 <= val <= 0xFFFFFFFF, f"{name} out of u32 range: {val}")
    _require(0 <= brk <= 0xFFFFFFFFFFFFFFFF, f"brk out of u64 range: {brk}")
    return _FAULT_HDR.pack(
        fault_code,
        b"\x00\x00\x00",
        fault_addr,
        sp,
        brk,
        exc_group,
        exc_code,
        exc_msg,
        exc_data,
    )


def decode_fault_header(payload: bytes) -> dict[str, int]:
    _require(len(payload) >= _FAULT_HDR.size, f"short 36-byte fault header ({len(payload)} bytes)")
    fault_code, reserved, fault_addr, sp, brk, exc_group, exc_code, exc_msg, exc_data = (
        _FAULT_HDR.unpack_from(payload, 0)
    )
    _require(reserved == b"\x00\x00\x00", f"non-zero reserved bytes in fault header: {reserved!r}")
    return {
        "fault_code": fault_code,
        "fault_addr": fault_addr,
        "sp": sp,
        "brk": brk,
        "exc_group": exc_group,
        "exc_code": exc_code,
        "exc_msg": exc_msg,
        "exc_data": exc_data,
    }


def encode_c2r2_requests(records: Sequence[tuple[int, int, bytes]]) -> bytes:
    out = bytearray(_STREAM_HDR.pack(C2R2_MAGIC, len(records)))
    for idx, (op, arg, data) in enumerate(records):
        _require(isinstance(data, (bytes, bytearray)), f"request[{idx}] data must be bytes")
        payload = _REQ_HDR.pack(op, arg, len(data)) + bytes(data)
        _require(len(payload) <= C2R2_MAX_PAYLOAD, f"request[{idx}] exceeds 64 MiB C2R2 cap")
        out.extend(_REC_HDR.pack(idx, TAG_OK, b"\x00\x00\x00", len(payload)))
        out.extend(payload)
    return bytes(out)


def decode_c2r2_requests(data: bytes) -> list[tuple[int, int, bytes]]:
    _require(len(data) >= _STREAM_HDR.size, "truncated C2R2 request stream header")
    magic, count = _STREAM_HDR.unpack_from(data, 0)
    _require(magic == C2R2_MAGIC, f"bad C2R2 magic {magic!r}")
    pos = _STREAM_HDR.size
    records: list[tuple[int, int, bytes]] = []
    for expected_idx in range(count):
        _require(pos + _REC_HDR.size <= len(data), f"truncated C2R2 request record header {expected_idx}")
        idx, tag, reserved, plen = _REC_HDR.unpack_from(data, pos)
        pos += _REC_HDR.size
        _require(idx == expected_idx, f"C2R2 request index mismatch: got {idx}, expected {expected_idx}")
        _require(tag == TAG_OK, f"C2R2 request record {idx} must use tag 0, got {tag}")
        _require(reserved == b"\x00\x00\x00", f"non-zero reserved bytes in request record {idx}")
        _require(plen <= C2R2_MAX_PAYLOAD, f"C2R2 request record {idx} exceeds 64 MiB cap")
        _require(pos + plen <= len(data), f"truncated C2R2 request payload at record {idx}")
        payload = data[pos : pos + plen]
        pos += plen
        _require(len(payload) >= _REQ_HDR.size, f"short C2R2 request body at record {idx}")
        op, arg, dlen = _REQ_HDR.unpack_from(payload, 0)
        _require(len(payload) == _REQ_HDR.size + dlen, f"C2R2 request dlen mismatch at record {idx}")
        records.append((op, arg, payload[_REQ_HDR.size :]))
    _require(pos == len(data), f"trailing bytes in C2R2 request stream ({len(data) - pos} extra)")
    return records


def encode_c2r2_responses(records: Sequence[Mapping[str, Any]]) -> bytes:
    out = bytearray(_STREAM_HDR.pack(C2R2_MAGIC, len(records)))
    for idx, rec in enumerate(records):
        tag = rec["tag"]
        _require(_is_int(tag) and tag in TAG_NAMES, f"invalid response tag {tag!r} at index {idx}")
        if tag in (TAG_OK, TAG_REJECTED):
            payload = bytes(rec.get("payload", b""))
        elif tag == TAG_GUEST_FAULT:
            hdr = rec["header"]
            payload = encode_fault_header(**hdr)
        elif tag == TAG_GUEST_EXCEPTION:
            hdr = rec["header"]
            msg = rec.get("message", "")
            _require(isinstance(msg, str), f"exception message at {idx} must be str")
            payload = encode_fault_header(**hdr) + msg.encode("utf-8")
        elif tag == TAG_HOST_ERROR:
            msg = rec.get("message", "")
            _require(isinstance(msg, str), f"host_error message at {idx} must be str")
            payload = msg.encode("utf-8")
        else:
            raise ReproError(f"unsupported response tag {tag}")
        _require(len(payload) <= C2R2_MAX_PAYLOAD, f"response[{idx}] exceeds 64 MiB C2R2 cap")
        out.extend(_REC_HDR.pack(idx, tag, b"\x00\x00\x00", len(payload)))
        out.extend(payload)
    return bytes(out)


def decode_c2r2_responses(
    data: bytes,
    expected_count: int | None = None,
    *,
    allow_partial: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    if len(data) < _STREAM_HDR.size:
        if allow_partial:
            return [], False
        raise ReproError("truncated C2R2 response stream header")
    magic, count = _STREAM_HDR.unpack_from(data, 0)
    if magic != C2R2_MAGIC:
        if allow_partial:
            return [], False
        raise ReproError(f"bad C2R2 response magic {magic!r}")
    if expected_count is not None and count != expected_count:
        if allow_partial:
            return [], False
        raise ReproError(f"C2R2 response count mismatch: got {count}, expected {expected_count}")

    pos = _STREAM_HDR.size
    parsed: list[dict[str, Any]] = []
    for expected_idx in range(count):
        if pos + _REC_HDR.size > len(data):
            if allow_partial:
                return parsed, False
            raise ReproError(f"truncated C2R2 response header at index {expected_idx}")
        idx, tag, reserved, plen = _REC_HDR.unpack_from(data, pos)
        pos += _REC_HDR.size
        if idx != expected_idx or tag not in TAG_NAMES or reserved != b"\x00\x00\x00" or plen > C2R2_MAX_PAYLOAD:
            if allow_partial:
                return parsed, False
            raise ReproError(f"malformed C2R2 response header at index {expected_idx}")
        if pos + plen > len(data):
            if allow_partial:
                return parsed, False
            raise ReproError(f"truncated C2R2 response payload at index {expected_idx}")
        payload = data[pos : pos + plen]
        pos += plen

        entry: dict[str, Any] = {"index": idx, "tag": tag, "kind": TAG_NAMES[tag], "payload": payload}
        if tag == TAG_GUEST_FAULT:
            if len(payload) != _FAULT_HDR.size:
                if allow_partial:
                    return parsed, False
                raise ReproError(f"GuestFault record {idx} must be exactly 36 bytes, got {len(payload)}")
            hdr = decode_fault_header(payload)
            if hdr["fault_code"] == 0:
                if allow_partial:
                    return parsed, False
                raise ReproError(f"GuestFault record {idx} cannot have fault_code == 0")
            entry["header"] = hdr
        elif tag == TAG_GUEST_EXCEPTION:
            if len(payload) < _FAULT_HDR.size:
                if allow_partial:
                    return parsed, False
                raise ReproError(f"GuestException record {idx} shorter than 36 bytes")
            hdr = decode_fault_header(payload)
            if hdr["fault_code"] != 0:
                if allow_partial:
                    return parsed, False
                raise ReproError(f"GuestException record {idx} must have fault_code == 0")
            try:
                msg = payload[_FAULT_HDR.size :].decode("utf-8")
            except UnicodeDecodeError as exc:
                if allow_partial:
                    return parsed, False
                raise ReproError(f"GuestException record {idx} has invalid UTF-8 message") from exc
            entry["header"] = hdr
            entry["message"] = msg
        elif tag == TAG_HOST_ERROR:
            try:
                msg = payload.decode("utf-8")
            except UnicodeDecodeError as exc:
                if allow_partial:
                    return parsed, False
                raise ReproError(f"HostError record {idx} has invalid UTF-8 message") from exc
            entry["message"] = msg
        parsed.append(entry)

    if pos != len(data):
        if allow_partial:
            return parsed, False
        raise ReproError(f"trailing bytes after C2R2 response stream ({len(data) - pos} extra)")
    return parsed, True


# ============================================================================
# Canonical Signature (c2r2-sig-v1)
# ============================================================================

def validate_signature(sig: Any, *, unknown_failing_index: bool = False) -> dict[str, Any]:
    _require(isinstance(sig, dict), "failure.signature must be an object")
    extra = set(sig) - _SIG_KEYS
    _require(not extra, f"failure.signature has unknown keys: {sorted(extra)}")
    missing = _SIG_KEYS - set(sig)
    _require(not missing, f"failure.signature missing keys: {sorted(missing)}")
    _require(sig["schema"] == SIG_SCHEMA, f"expected signature schema {SIG_SCHEMA!r}, got {sig['schema']!r}")
    _require(sig["phase"] in _PHASES, f"invalid signature phase {sig['phase']!r}")

    orig = sig["original_op"]
    if orig is None:
        _require(
            unknown_failing_index or sig["phase"] in ("build", "stream"),
            "original_op may only be null on build/stream failures or unknown_failing_index",
        )
    else:
        _require(isinstance(orig, dict) and set(orig) == {"op", "arg"}, "original_op must have exact keys {op, arg}")
        _require(_is_int(orig["op"]) and 0 <= orig["op"] <= 0xFFFFFFFF, "original_op.op must be u32")
        _require(_is_int(orig["arg"]) and 0 <= orig["arg"] <= 0xFFFFFFFF, "original_op.arg must be u32")

    exp = sig["expected"]
    _require(isinstance(exp, dict), "signature.expected must be an object")
    _require(not (set(exp) - _EXPECTED_KEYS), f"signature.expected unknown keys: {sorted(set(exp) - _EXPECTED_KEYS)}")
    _require(isinstance(exp.get("kind"), str) and bool(exp["kind"]), "signature.expected.kind must be nonempty str")
    if exp.get("tag") is not None:
        _require(_is_int(exp["tag"]) and exp["tag"] in TAG_NAMES, "signature.expected.tag invalid")
    if exp.get("payload_sha256") is not None:
        _require(isinstance(exp["payload_sha256"], str) and bool(_HEX64.match(exp["payload_sha256"])),
                 "signature.expected.payload_sha256 must be 64-char hex")
    if exp.get("exit_code") is not None:
        _require(_is_int(exp["exit_code"]), "signature.expected.exit_code must be int")
    if exp.get("signal") is not None:
        _require(_is_int(exp["signal"]), "signature.expected.signal must be int")

    act = sig["actual"]
    _require(isinstance(act, dict), "signature.actual must be an object")
    _require(not (set(act) - _ACTUAL_KEYS), f"signature.actual unknown keys: {sorted(set(act) - _ACTUAL_KEYS)}")
    _require(isinstance(act.get("kind"), str) and bool(act["kind"]), "signature.actual.kind must be nonempty str")
    if act.get("tag") is not None:
        _require(_is_int(act["tag"]) and act["tag"] in TAG_NAMES, "signature.actual.tag invalid")
    for sha_key in ("payload_sha256", "message_sha256", "stderr_sha256"):
        if act.get(sha_key) is not None:
            _require(isinstance(act[sha_key], str) and bool(_HEX64.match(act[sha_key])),
                     f"signature.actual.{sha_key} must be 64-char hex")
    for int_key in (*_FAULT_FIELD_KEYS, "exit_code", "signal"):
        if act.get(int_key) is not None:
            _require(_is_int(act[int_key]), f"signature.actual.{int_key} must be int")
    if act.get("tag") in (TAG_GUEST_FAULT, TAG_GUEST_EXCEPTION):
        for fk in _FAULT_FIELD_KEYS:
            _require(fk in act and _is_int(act[fk]), f"signature.actual missing fault header field {fk}")
    return sig


def build_actual_from_response(
    response: Mapping[str, Any],
    *,
    stderr: bytes = b"",
    exit_code: int = 0,
    sig_num: int | None = None,
) -> dict[str, Any]:
    tag = response["tag"]
    actual: dict[str, Any] = {
        "kind": TAG_NAMES[tag],
        "tag": tag,
        "payload_sha256": sha256_bytes(response["payload"]),
        "stderr_sha256": sha256_bytes(stderr),
        "exit_code": exit_code,
        "signal": sig_num,
    }
    if tag in (TAG_GUEST_FAULT, TAG_GUEST_EXCEPTION):
        hdr = response["header"]
        for fk in _FAULT_FIELD_KEYS:
            actual[fk] = hdr[fk]
    if tag in (TAG_GUEST_EXCEPTION, TAG_HOST_ERROR):
        actual["message_sha256"] = sha256_bytes(response.get("message", "").encode("utf-8"))
    return actual


def build_expected_from_response(
    response: Mapping[str, Any],
    *,
    exit_code: int = 0,
    sig_num: int | None = None,
) -> dict[str, Any]:
    tag = response["tag"]
    return {
        "kind": TAG_NAMES[tag],
        "tag": tag,
        "payload_sha256": sha256_bytes(response["payload"]),
        "exit_code": exit_code,
        "signal": sig_num,
    }


def make_signature(
    *,
    phase: str,
    original_op: dict[str, int] | None,
    expected: dict[str, Any],
    actual: dict[str, Any],
    unknown_failing_index: bool = False,
) -> dict[str, Any]:
    sig = {
        "schema": SIG_SCHEMA,
        "phase": phase,
        "original_op": original_op,
        "expected": expected,
        "actual": actual,
    }
    return validate_signature(sig, unknown_failing_index=unknown_failing_index)


def signatures_equal(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return canonical_json(a) == canonical_json(b)


# ============================================================================
# Isolated Subprocess C2R2 Probe Execution
# ============================================================================

@dataclass
class ProbeOutcome:
    responses: list[dict[str, Any]]
    complete: bool
    committed_record_count: int
    raw_stdout: bytes
    stderr: bytes
    stderr_truncated: bool
    exit_code: int | None
    signal_num: int | None
    timed_out: bool


def _terminate_pgroup(proc: subprocess.Popen[bytes], grace: float = C2R2_KILL_GRACE) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        proc.terminate()
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.02)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except PermissionError:
        proc.kill()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def run_c2r2_probe(
    cmd: Sequence[str],
    request_bytes: bytes,
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    timeout: float = C2R2_DEFAULT_TIMEOUT,
    expected_count: int | None = None,
) -> ProbeOutcome:
    """Execute a C2R2 probe in an isolated process group with non-blocking I/O draining."""
    proc = subprocess.Popen(
        [str(c) for c in cmd],
        cwd=str(cwd),
        env=dict(env) if env is not None else None,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    os.set_blocking(proc.stdin.fileno(), False)
    os.set_blocking(proc.stdout.fileno(), False)
    os.set_blocking(proc.stderr.fileno(), False)

    sel = selectors.DefaultSelector()
    in_view = memoryview(request_bytes)
    in_pos = 0
    if len(in_view) == 0:
        proc.stdin.close()
    else:
        sel.register(proc.stdin, selectors.EVENT_WRITE, "stdin")
    sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
    sel.register(proc.stderr, selectors.EVENT_READ, "stderr")

    stdout_buf = bytearray()
    stderr_buf = bytearray()
    stderr_truncated = False
    timed_out = False
    deadline = time.monotonic() + timeout

    try:
        while sel.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _terminate_pgroup(proc)
                break
            events = sel.select(timeout=min(0.1, remaining))
            for key, _ in events:
                tag = key.data
                fd = key.fileobj.fileno()
                if tag == "stdin":
                    end = min(in_pos + C2R2_CHUNK_BYTES, len(in_view))
                    try:
                        written = os.write(fd, in_view[in_pos:end])
                        if written > 0:
                            in_pos += written
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        in_pos = len(in_view)
                    if in_pos >= len(in_view):
                        sel.unregister(key.fileobj)
                        key.fileobj.close()
                elif tag == "stdout":
                    try:
                        chunk = os.read(fd, C2R2_CHUNK_BYTES)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        sel.unregister(key.fileobj)
                        key.fileobj.close()
                    else:
                        stdout_buf.extend(chunk)
                elif tag == "stderr":
                    try:
                        chunk = os.read(fd, C2R2_CHUNK_BYTES)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        sel.unregister(key.fileobj)
                        key.fileobj.close()
                    else:
                        avail = C2R2_STDERR_CAP - len(stderr_buf)
                        if avail > 0:
                            stderr_buf.extend(chunk[:avail])
                        if len(chunk) > avail:
                            stderr_truncated = True
    finally:
        for key in list(sel.get_map().values()):
            sel.unregister(key.fileobj)
            try:
                key.fileobj.close()
            except OSError:
                pass
        sel.close()
        if proc.poll() is None:
            if timed_out:
                _terminate_pgroup(proc)
            else:
                try:
                    proc.wait(timeout=max(0.1, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    _terminate_pgroup(proc)

    rc = proc.returncode
    exit_code: int | None = None
    signal_num: int | None = None
    if rc is not None:
        if rc < 0:
            signal_num = -rc
        else:
            exit_code = rc

    raw_stdout = bytes(stdout_buf)
    responses, complete = decode_c2r2_responses(
        raw_stdout,
        expected_count=expected_count,
        allow_partial=True,
    )
    return ProbeOutcome(
        responses=responses,
        complete=complete and not timed_out and exit_code == 0 and signal_num is None,
        committed_record_count=len(responses),
        raw_stdout=raw_stdout,
        stderr=bytes(stderr_buf),
        stderr_truncated=stderr_truncated,
        exit_code=exit_code,
        signal_num=signal_num,
        timed_out=timed_out,
    )


# ============================================================================
# Bundle Writer (0700 dirs, 0600 files, never overwrites)
# ============================================================================

def write_failure_bundle(
    bundle_dir: Path,
    *,
    manifest_fields: Mapping[str, Any],
    files: Mapping[str, bytes],
) -> Path:
    """Create an owner-only failure bundle without overwriting existing bundles."""
    _require(not bundle_dir.exists() and not bundle_dir.is_symlink(),
             f"refusing to overwrite existing bundle {bundle_dir}")
    bundle_dir.parent.mkdir(parents=True, exist_ok=True)
    bundle_dir.mkdir(mode=0o700, exist_ok=False)
    os.chmod(bundle_dir, 0o700)

    digests: dict[str, str] = {}
    for rel_name, content in sorted(files.items()):
        rel = _validate_rel_file(rel_name, "write_failure_bundle")
        _require(rel.as_posix() != "manifest.json", "files must not contain manifest.json")
        dest = _checked_bundle_child(bundle_dir, rel)
        if dest.parent != bundle_dir:
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        os.chmod(dest, 0o600)
        digests[rel.as_posix()] = sha256_bytes(content)

    manifest = dict(manifest_fields)
    manifest["schema"] = BUNDLE_SCHEMA
    manifest["files"] = digests
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    mpath = bundle_dir / "manifest.json"
    fd = os.open(mpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(manifest_bytes)
    os.chmod(mpath, 0o600)
    verify_bundle(bundle_dir)
    return bundle_dir


# ============================================================================
# Bundle Validator
# ============================================================================

def verify_bundle(bundle_path: str | Path) -> dict[str, Any]:
    """Validate bundle directory safety, manifest.json schema, SHA-256 digests, and C2R2 streams."""
    bundle_dir = _resolve_bundle_dir(bundle_path)
    tree_files = _audit_bundle_tree(bundle_dir)
    _require("manifest.json" in tree_files, f"{bundle_dir}: missing manifest.json")

    manifest_path = _checked_bundle_child(bundle_dir, PurePosixPath("manifest.json"))
    try:
        raw_manifest = manifest_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ReproError(f"{bundle_dir}: manifest.json is not valid UTF-8") from exc
    manifest = _parse_json_strict(raw_manifest, "manifest.json")
    _require(isinstance(manifest, dict), "manifest.json must be a JSON object")

    extra = set(manifest) - _MANIFEST_KEYS
    _require(not extra, f"manifest.json has unknown keys: {sorted(extra)}")
    missing = _MANIFEST_KEYS - set(manifest)
    _require(not missing, f"manifest.json missing keys: {sorted(missing)}")

    _require(manifest["schema"] == BUNDLE_SCHEMA,
             f"manifest.json schema must be {BUNDLE_SCHEMA!r}, got {manifest['schema']!r}")
    _require(isinstance(manifest["id"], str) and bool(_SAFE_ID.match(manifest["id"])),
             f"manifest.json invalid id {manifest['id']!r}")
    _require(isinstance(manifest["group"], str) and bool(_SAFE_ID.match(manifest["group"])),
             f"manifest.json invalid group {manifest['group']!r}")
    _require(isinstance(manifest["created_utc"], str) and bool(manifest["created_utc"].strip()),
             "manifest.json created_utc must be a nonempty ISO-8601 string")

    tool = manifest["tool"]
    _require(isinstance(tool, dict) and set(tool) == _TOOL_KEYS, "manifest.json tool has invalid keys")
    _require(isinstance(tool["c2blood_version"], str) and bool(tool["c2blood_version"]), "invalid tool.c2blood_version")
    _require(isinstance(tool["blood_version"], str) and bool(tool["blood_version"]), "invalid tool.blood_version")
    _require(isinstance(tool["host"], str) and bool(tool["host"]), "invalid tool.host")
    _require(_is_int(tool["opt"]) and 0 <= tool["opt"] <= 3, "invalid tool.opt")

    target = manifest["target"]
    _require(isinstance(target, dict) and set(target) == _TARGET_KEYS, "manifest.json target has invalid keys")
    _require(isinstance(target["package"], str) and bool(_SAFE_ID.match(target["package"])), "invalid target.package")
    _require(isinstance(target["recipe_sha256"], str) and bool(_HEX64.match(target["recipe_sha256"])),
             "target.recipe_sha256 must be 64-char hex")
    if target["oracle_json_sha256"] is not None:
        _require(
            isinstance(target["oracle_json_sha256"], str) and bool(_HEX64.match(target["oracle_json_sha256"])),
            "target.oracle_json_sha256 must be null or 64-char hex",
        )

    batch = manifest["batch"]
    _require(isinstance(batch, dict) and set(batch) == _BATCH_KEYS, "manifest.json batch has invalid keys")
    _require(_is_int(batch["record_count"]) and batch["record_count"] >= 0, "invalid batch.record_count")
    _require(
        _is_int(batch["committed_record_count"])
        and 0 <= batch["committed_record_count"] <= batch["record_count"],
        "batch.committed_record_count out of bounds",
    )
    _require(isinstance(batch["sha256"], str) and bool(_HEX64.match(batch["sha256"])),
             "batch.sha256 must be 64-char hex")

    failure = manifest["failure"]
    _require(isinstance(failure, dict) and set(failure) == _FAILURE_KEYS, "manifest.json failure has invalid keys")
    unknown_idx = failure["unknown_failing_index"]
    _require(isinstance(unknown_idx, bool), "failure.unknown_failing_index must be bool")
    idx = failure["index"]
    if unknown_idx:
        _require(idx is None, "failure.index must be null when unknown_failing_index is true")
    else:
        _require(_is_int(idx) and idx >= 0, "failure.index must be a nonnegative integer")
        if batch["record_count"] > 0:
            _require(idx < batch["record_count"], "failure.index exceeds batch.record_count")
    validate_signature(failure["signature"], unknown_failing_index=unknown_idx)

    bis = manifest["bisection"]
    _require(isinstance(bis, dict) and set(bis) == _BISECTION_KEYS, "manifest.json bisection has invalid keys")
    for bkey in ("deterministic", "single_record", "minimized", "minimal", "verified"):
        _require(isinstance(bis[bkey], bool), f"bisection.{bkey} must be bool")
    for ikey in ("determinism_trials", "prefix_len", "trials"):
        _require(_is_int(bis[ikey]) and bis[ikey] >= 0, f"bisection.{ikey} must be nonnegative int")
    if not bis["deterministic"]:
        _require(
            not bis["minimized"] and not bis["minimal"] and not bis["verified"],
            "non-deterministic bundle cannot claim minimized, minimal, or verified",
        )
    if bis["minimal"] and not bis["single_record"]:
        _require(bis["prefix_len"] <= 1, "stateful multi-record bundle cannot claim global minimality")
    artifact_rel = _validate_rel_file(bis["artifact"], "bisection.artifact")

    files = manifest["files"]
    _require(isinstance(files, dict) and bool(files), "manifest.json files must be a nonempty object")
    _require("manifest.json" not in files, "manifest.json must not list itself in files")
    _require("batch.bin" in files, "manifest.json files must include batch.bin")
    _require(artifact_rel.as_posix() in files, f"bisection.artifact {artifact_rel.as_posix()!r} missing from files")

    for fname, expected_sha in files.items():
        rel = _validate_rel_file(fname, "manifest.files")
        _require(isinstance(expected_sha, str) and bool(_HEX64.match(expected_sha)),
                 f"invalid SHA-256 digest for {fname!r}")
        child = _checked_bundle_child(bundle_dir, rel)
        _require(child.is_file() and not child.is_symlink(), f"missing bundle file {fname!r}")
        actual_sha = sha256_file(child)
        _require(actual_sha == expected_sha,
                 f"SHA-256 mismatch for {fname}: expected {expected_sha}, got {actual_sha}")

    _require(files["batch.bin"] == batch["sha256"],
             f"batch.sha256 ({batch['sha256']}) != files['batch.bin'] ({files['batch.bin']})")

    batch_records = decode_c2r2_requests((bundle_dir / "batch.bin").read_bytes())
    _require(
        len(batch_records) == batch["record_count"],
        f"batch.bin record count ({len(batch_records)}) != batch.record_count ({batch['record_count']})",
    )
    artifact_records = decode_c2r2_requests((bundle_dir / artifact_rel).read_bytes())
    if bis["single_record"]:
        _require(len(artifact_records) == 1,
                 f"single_record artifact {artifact_rel.as_posix()} must have 1 record, got {len(artifact_records)}")

    return manifest


# ============================================================================
# Replay Engine & Wave C2 Integration Seam
# ============================================================================

def _derive_signature_from_outcome(
    outcome: ProbeOutcome,
    artifact_records: Sequence[tuple[int, int, bytes]],
    manifest: Mapping[str, Any],
    expected_responses: Sequence[dict[str, Any]] | None,
) -> dict[str, Any]:
    recorded_sig = manifest["failure"]["signature"]
    unknown_idx = manifest["failure"]["unknown_failing_index"]
    target_idx = manifest["failure"]["index"]

    if not outcome.complete:
        if outcome.timed_out:
            act_kind = "timeout"
        elif outcome.signal_num is not None:
            act_kind = "signal"
        elif outcome.exit_code not in (None, 0):
            act_kind = "exit_nonzero"
        else:
            act_kind = "truncated_stream"
        actual: dict[str, Any] = {
            "kind": act_kind,
            "tag": None,
            "payload_sha256": sha256_bytes(outcome.raw_stdout),
            "stderr_sha256": sha256_bytes(outcome.stderr),
            "exit_code": outcome.exit_code,
            "signal": outcome.signal_num,
        }
        return make_signature(
            phase="stream",
            original_op=None if unknown_idx else recorded_sig["original_op"],
            expected=dict(recorded_sig["expected"]),
            actual=actual,
            unknown_failing_index=unknown_idx,
        )

    # Complete response stream: inspect either the failing record matching the artifact tail
    # or the first diverging record against expected_responses.
    if expected_responses is not None and len(expected_responses) == len(outcome.responses):
        for i, (exp_rec, act_rec) in enumerate(zip(expected_responses, outcome.responses)):
            if act_rec["tag"] != exp_rec["tag"] or act_rec["payload"] != exp_rec["payload"]:
                op, arg, _ = artifact_records[i]
                phase = "classify" if act_rec["tag"] in (TAG_GUEST_FAULT, TAG_GUEST_EXCEPTION, TAG_HOST_ERROR) else "compare"
                return make_signature(
                    phase=phase,
                    original_op={"op": op, "arg": arg},
                    expected=build_expected_from_response(exp_rec),
                    actual=build_actual_from_response(
                        act_rec,
                        stderr=outcome.stderr,
                        exit_code=outcome.exit_code or 0,
                        sig_num=outcome.signal_num,
                    ),
                )

    # No mismatch found against expected_responses, or using recorded expected slot.
    inspect_idx = len(outcome.responses) - 1
    if not unknown_idx and target_idx is not None and target_idx < len(outcome.responses):
        inspect_idx = target_idx
    if 0 <= inspect_idx < len(outcome.responses):
        act_rec = outcome.responses[inspect_idx]
        op, arg, _ = artifact_records[inspect_idx]
        phase = recorded_sig["phase"]
        return make_signature(
            phase=phase,
            original_op={"op": op, "arg": arg},
            expected=dict(recorded_sig["expected"]),
            actual=build_actual_from_response(
                act_rec,
                stderr=outcome.stderr,
                exit_code=outcome.exit_code or 0,
                sig_num=outcome.signal_num,
            ),
            unknown_failing_index=unknown_idx,
        )

    return make_signature(
        phase="stream",
        original_op=None,
        expected=dict(recorded_sig["expected"]),
        actual={
            "kind": "empty_stream",
            "tag": None,
            "payload_sha256": sha256_bytes(outcome.raw_stdout),
            "stderr_sha256": sha256_bytes(outcome.stderr),
            "exit_code": outcome.exit_code,
            "signal": outcome.signal_num,
        },
        unknown_failing_index=True,
    )


def _synthetic_probe_command(bundle_dir: Path, repro_meta: Mapping[str, Any], workdir: Path) -> list[str]:
    """Build a safe stdlib-only C2R2 responder subprocess from declarative synthetic fixtures."""
    resp_rel = _validate_rel_file(repro_meta["response_file"], "repro.json.response_file")
    resp_path = _checked_bundle_child(bundle_dir, resp_rel)
    _require(resp_path.is_file(), f"missing synthetic response file {resp_rel.as_posix()}")
    exit_code = repro_meta.get("exit_code", 0)
    _require(_is_int(exit_code), "repro.json.exit_code must be int")
    stderr_text = repro_meta.get("stderr", "")
    _require(isinstance(stderr_text, str), "repro.json.stderr must be str")

    script = workdir / "synthetic_c2r2_probe.py"
    script.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "_ = sys.stdin.buffer.read()\n"
        "err = Path(sys.argv[2]).read_bytes()\n"
        "if err:\n"
        "    sys.stderr.buffer.write(err)\n"
        "    sys.stderr.buffer.flush()\n"
        "sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())\n"
        "sys.stdout.buffer.flush()\n"
        "sys.exit(int(sys.argv[3]))\n",
        encoding="utf-8",
    )
    err_file = workdir / "synthetic_stderr.bin"
    err_file.write_bytes(stderr_text.encode("utf-8"))
    return [sys.executable, "-B", str(script), str(resp_path), str(err_file), str(exit_code)]


def _try_harness_c2r2_replay(
    bundle_dir: Path,
    manifest: Mapping[str, Any],
    repro_meta: Mapping[str, Any],
    artifact_bytes: bytes,
    workdir: Path,
) -> ProbeOutcome | None:
    """Clean integration seam for Wave C2 tools/harness.py C2R2 live replay."""
    tools_dir = str(Path(__file__).resolve().parent)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    try:
        import harness  # type: ignore
    except Exception:
        return None
    hook = getattr(harness, "replay_c2r2_bundle", None)
    if callable(hook):
        return hook(bundle_dir, manifest, repro_meta, artifact_bytes, workdir)
    return None


def replay_bundle(
    bundle_path: str | Path,
    *,
    probe_cmd: Sequence[str] | None = None,
    runner: Callable[[bytes, Mapping[str, Any], Mapping[str, Any], Path], ProbeOutcome] | None = None,
    timeout: float = C2R2_DEFAULT_TIMEOUT,
) -> tuple[bool, dict[str, Any], dict[str, Any], str]:
    """Validate bundle, replay bisection.artifact in a fresh temp dir, and compare c2r2-sig-v1."""
    bundle_dir = _resolve_bundle_dir(bundle_path)
    manifest = verify_bundle(bundle_dir)
    artifact_name = manifest["bisection"]["artifact"]
    artifact_bytes = (bundle_dir / artifact_name).read_bytes()
    artifact_records = decode_c2r2_requests(artifact_bytes)

    repro_meta: dict[str, Any] = {}
    if "repro.json" in manifest["files"]:
        repro_meta = _parse_json_strict((bundle_dir / "repro.json").read_text(encoding="utf-8"), "repro.json")
        _require(isinstance(repro_meta, dict), "repro.json must be a JSON object")

    expected_responses: list[dict[str, Any]] | None = None
    if "native_expected.bin" in manifest["files"]:
        raw_exp = (bundle_dir / "native_expected.bin").read_bytes()
        if raw_exp.startswith(C2R2_MAGIC):
            expected_responses, _ = decode_c2r2_responses(raw_exp, expected_count=len(artifact_records))

    with tempfile.TemporaryDirectory(prefix="c2blood-repro-") as tmp:
        workdir = Path(tmp)
        if runner is not None:
            outcome = runner(artifact_bytes, manifest, repro_meta, workdir)
        elif probe_cmd is not None:
            outcome = run_c2r2_probe(
                probe_cmd,
                artifact_bytes,
                cwd=workdir,
                timeout=timeout,
                expected_count=len(artifact_records),
            )
        elif repro_meta.get("mode") == "synthetic_c2r2":
            cmd = _synthetic_probe_command(bundle_dir, repro_meta, workdir)
            outcome = run_c2r2_probe(
                cmd,
                artifact_bytes,
                cwd=workdir,
                timeout=timeout,
                expected_count=len(artifact_records),
            )
        else:
            hook_outcome = _try_harness_c2r2_replay(bundle_dir, manifest, repro_meta, artifact_bytes, workdir)
            if hook_outcome is None:
                raise ReproError(
                    "live C2R2 probe rebuild unavailable (pass --probe <executable> or enable C2R2 harness replay)"
                )
            outcome = hook_outcome

    replayed_sig = _derive_signature_from_outcome(outcome, artifact_records, manifest, expected_responses)
    recorded_sig = manifest["failure"]["signature"]
    matched = signatures_equal(recorded_sig, replayed_sig)
    status = "reproduced" if matched else "signature-mismatch"
    line = format_diagnosis(manifest, status=status, actual_override=replayed_sig["actual"])
    return matched, manifest, replayed_sig, line


# ============================================================================
# One-Line Diagnosis Formatting
# ============================================================================

def _describe_outcome(side: Mapping[str, Any]) -> str:
    kind = side.get("kind", "unknown")
    parts: list[str] = []
    if side.get("tag") is not None:
        parts.append(f"tag={side['tag']}")
    if side.get("fault_code") is not None and side.get("tag") == TAG_GUEST_FAULT:
        fc = side["fault_code"]
        fname = FAULT_NAMES.get(fc, str(fc))
        parts.append(f"code={fname}")
        parts.append(f"addr=0x{side.get('fault_addr', 0):08x}")
    elif side.get("tag") == TAG_GUEST_EXCEPTION:
        parts.append(f"exc=0x{side.get('exc_group', 0):08x}:{side.get('exc_code', 0)}")
    if side.get("signal") is not None:
        parts.append(f"sig={side['signal']}")
    elif side.get("exit_code") not in (None, 0):
        parts.append(f"exit={side['exit_code']}")
    if side.get("payload_sha256"):
        parts.append(f"sha={side['payload_sha256'][:8]}")
    return f"{kind}({','.join(parts)})" if parts else str(kind)


def format_diagnosis(
    manifest: Mapping[str, Any],
    *,
    status: str,
    actual_override: Mapping[str, Any] | None = None,
) -> str:
    pkg = manifest["target"]["package"]
    group = manifest["group"]
    bid = manifest["id"]
    failure = manifest["failure"]
    sig = failure["signature"]
    idx_text = "unknown_failing_index" if failure["unknown_failing_index"] else str(failure["index"])
    exp_text = _describe_outcome(sig["expected"])
    act_text = _describe_outcome(actual_override if actual_override is not None else sig["actual"])
    verdict = "PASS" if status in ("reproduced", "verified-only") else "FAIL"
    return (
        f"REPRO {verdict} pkg={pkg} group={group} id={bid} index={idx_text} "
        f"phase={sig['phase']} expected={exp_text} actual={act_text} status={status}"
    )


# ============================================================================
# Self-Test Suite
# ============================================================================

def _make_synthetic_bundle(
    root: Path,
    name: str,
    *,
    records: list[tuple[int, int, bytes]],
    responses: list[dict[str, Any]] | None,
    raw_response_bytes: bytes | None = None,
    expected_responses: list[dict[str, Any]] | None = None,
    fail_index: int | None = 0,
    unknown_failing_index: bool = False,
    phase: str = "classify",
    exit_code: int = 0,
    stderr_text: str = "",
    deterministic: bool = True,
    verified: bool = True,
    single_record: bool = False,
) -> Path:
    batch_bytes = encode_c2r2_requests(records)
    resp_bytes = raw_response_bytes if raw_response_bytes is not None else encode_c2r2_responses(responses or [])
    stderr_bytes = stderr_text.encode("utf-8")

    if unknown_failing_index:
        parsed_partial, _ = decode_c2r2_responses(resp_bytes, expected_count=len(records), allow_partial=True)
        committed = len(parsed_partial)
        sig = make_signature(
            phase="stream",
            original_op=None,
            expected={
                "kind": "ok",
                "tag": TAG_OK,
                "payload_sha256": sha256_bytes(b"ok"),
                "exit_code": 0,
                "signal": None,
            },
            actual={
                "kind": "exit_nonzero" if exit_code else "truncated_stream",
                "tag": None,
                "payload_sha256": sha256_bytes(resp_bytes),
                "stderr_sha256": sha256_bytes(stderr_bytes),
                "exit_code": exit_code,
                "signal": None,
            },
            unknown_failing_index=True,
        )
    else:
        assert fail_index is not None and responses is not None and expected_responses is not None
        committed = len(responses)
        op, arg, _ = records[fail_index]
        # Round-trip decode to populate payload field cleanly.
        decoded_resp, _ = decode_c2r2_responses(resp_bytes, expected_count=len(records))
        decoded_exp, _ = decode_c2r2_responses(encode_c2r2_responses(expected_responses), expected_count=len(records))
        sig = make_signature(
            phase=phase,
            original_op={"op": op, "arg": arg},
            expected=build_expected_from_response(decoded_exp[fail_index]),
            actual=build_actual_from_response(decoded_resp[fail_index], stderr=stderr_bytes, exit_code=exit_code),
            unknown_failing_index=False,
        )

    artifact_name = "case.bin" if single_record else "prefix.bin"
    extra_files: dict[str, bytes] = {
        "batch.bin": batch_bytes,
        artifact_name: batch_bytes,
        "synthetic_response.bin": resp_bytes,
        "stderr.txt": stderr_bytes,
        "repro.json": (
            json.dumps(
                {
                    "mode": "synthetic_c2r2",
                    "response_file": "synthetic_response.bin",
                    "exit_code": exit_code,
                    "stderr": stderr_text,
                },
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8"),
    }
    if expected_responses is not None:
        extra_files["native_expected.bin"] = encode_c2r2_responses(expected_responses)

    manifest_fields: dict[str, Any] = {
        "id": name,
        "group": "selftest",
        "created_utc": "2026-01-01T00:00:00Z",
        "tool": {
            "c2blood_version": "0.2.0-dev",
            "blood_version": "0.0.28",
            "host": sys.platform,
            "opt": 3,
        },
        "target": {
            "package": "selftest_pkg",
            "recipe_sha256": sha256_bytes(b"recipe"),
            "oracle_json_sha256": None,
        },
        "batch": {
            "record_count": len(records),
            "committed_record_count": committed,
            "sha256": sha256_bytes(batch_bytes),
        },
        "failure": {
            "index": None if unknown_failing_index else fail_index,
            "unknown_failing_index": unknown_failing_index,
            "signature": sig,
        },
        "bisection": {
            "deterministic": deterministic,
            "determinism_trials": 3,
            "prefix_len": len(records),
            "single_record": single_record,
            "minimized": deterministic and len(records) == 1,
            "minimal": deterministic and single_record,
            "trials": 4,
            "verified": verified and deterministic,
            "artifact": artifact_name,
        },
    }
    return write_failure_bundle(root / name, manifest_fields=manifest_fields, files=extra_files)


def self_test() -> int:
    """Exercise valid replay bundles and negative security/integrity cases in a temp directory."""
    checks = 0
    with tempfile.TemporaryDirectory(prefix="c2blood-repro-selftest-") as tmp:
        root = Path(tmp)

        # 1. Valid GuestFault (36-byte header) + HostError("state_terminal") bundle
        fault_hdr = {
            "fault_code": 9,  # FAULT_RO_WRITE
            "fault_addr": 0x00810004,
            "sp": 0x00010200,
            "brk": 0x00820000,
            "exc_group": 0,
            "exc_code": 0,
            "exc_msg": 0,
            "exc_data": 0,
        }
        b_fault = _make_synthetic_bundle(
            root,
            "fault-ro-write",
            records=[(1, 0, b"init"), (2, 7, b"poke"), (3, 0, b"after")],
            responses=[
                {"tag": TAG_OK, "payload": b"ok0"},
                {"tag": TAG_GUEST_FAULT, "header": fault_hdr},
                {"tag": TAG_HOST_ERROR, "message": "state_terminal"},
            ],
            expected_responses=[
                {"tag": TAG_OK, "payload": b"ok0"},
                {"tag": TAG_OK, "payload": b"ok1"},
                {"tag": TAG_OK, "payload": b"ok2"},
            ],
            fail_index=1,
            phase="classify",
        )
        m1 = verify_bundle(b_fault)
        d1 = format_diagnosis(m1, status="verified-only")
        _require("FAULT_RO_WRITE" in d1 and "0x00810004" in d1 and "index=1" in d1, f"bad diagnosis: {d1}")
        ok1, _, _, rep1 = replay_bundle(b_fault)
        _require(ok1 and "REPRO PASS" in rep1 and "status=reproduced" in rep1, f"fault replay failed: {rep1}")
        checks += 2

        # 2. Valid GuestException (EXIT_GROUP + UTF-8 message) single-record bundle
        exc_hdr = {
            "fault_code": 0,
            "fault_addr": 0,
            "sp": 0x00010000,
            "brk": 0x00810000,
            "exc_group": EXIT_GROUP,
            "exc_code": 42,
            "exc_msg": 0,
            "exc_data": 0,
        }
        b_exc = _make_synthetic_bundle(
            root,
            "guest-exit-single",
            records=[(9, 42, b"")],
            responses=[{"tag": TAG_GUEST_EXCEPTION, "header": exc_hdr, "message": "guest_exit"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"done"}],
            fail_index=0,
            phase="classify",
            single_record=True,
        )
        ok2, _, _, rep2 = replay_bundle(b_exc)
        _require(ok2 and "REPRO PASS" in rep2 and "guest_exception" in rep2, f"exception replay failed: {rep2}")
        checks += 1

        # 3. Valid buffered-stream early crash bundle with unknown_failing_index: true
        partial_bytes = _STREAM_HDR.pack(C2R2_MAGIC, 2) + _REC_HDR.pack(0, TAG_OK, b"\x00\x00\x00", 2) + b"hi"
        b_trunc = _make_synthetic_bundle(
            root,
            "truncated-crash",
            records=[(1, 0, b"a"), (2, 0, b"b")],
            responses=None,
            raw_response_bytes=partial_bytes,
            expected_responses=None,
            fail_index=None,
            unknown_failing_index=True,
            phase="stream",
            exit_code=134,
            stderr_text="aborted",
        )
        ok3, m3, _, rep3 = replay_bundle(b_trunc)
        _require(
            ok3 and m3["batch"]["committed_record_count"] == 1 and "index=unknown_failing_index" in rep3,
            f"truncated replay failed: {rep3}",
        )
        checks += 1

        # 4. Replay signature mismatch detection via custom probe override
        alt_resp = encode_c2r2_responses([
            {"tag": TAG_OK, "payload": b"ok0"},
            {"tag": TAG_OK, "payload": b"ok1"},
            {"tag": TAG_OK, "payload": b"ok2"},
        ])
        alt_file = root / "alt_resp.bin"
        alt_file.write_bytes(alt_resp)
        alt_script = root / "alt_probe.py"
        alt_script.write_text(
            "import sys\nfrom pathlib import Path\n"
            "_ = sys.stdin.buffer.read()\n"
            "sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())\n",
            encoding="utf-8",
        )
        ok4, _, _, rep4 = replay_bundle(
            b_fault,
            probe_cmd=[sys.executable, "-B", str(alt_script), str(alt_file)],
        )
        _require(not ok4 and "REPRO FAIL" in rep4 and "signature-mismatch" in rep4,
                 f"expected mismatch diagnosis, got {rep4}")
        checks += 1

        # 5. Negative: write_failure_bundle refuses overwrite
        try:
            write_failure_bundle(b_fault, manifest_fields={}, files={})
        except ReproError:
            checks += 1
        else:
            raise ReproError("write_failure_bundle allowed overwriting an existing bundle")

        # Helper for negative bundle mutation tests
        def expect_reject(bundle: Path, needle: str) -> None:
            nonlocal checks
            try:
                verify_bundle(bundle)
            except ReproError as exc:
                _require(needle in str(exc), f"expected {needle!r} in error, got {exc}")
                checks += 1
            else:
                raise ReproError(f"expected verify_bundle to reject {bundle.name} ({needle})")

        # 6. Negative: corrupted file digest
        b_corrupt = _make_synthetic_bundle(
            root, "neg-corrupt",
            records=[(1, 0, b"a")],
            responses=[{"tag": TAG_REJECTED, "payload": b"no"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"yes"}],
            fail_index=0, phase="compare", single_record=True,
        )
        (b_corrupt / "case.bin").write_bytes(b"corrupted")
        expect_reject(b_corrupt, "SHA-256 mismatch")

        # 7. Negative: symlink inside bundle (both listed and unlisted)
        b_sym = _make_synthetic_bundle(
            root, "neg-symlink",
            records=[(1, 0, b"a")],
            responses=[{"tag": TAG_REJECTED, "payload": b"no"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"yes"}],
            fail_index=0, phase="compare", single_record=True,
        )
        (b_sym / "sneaky.link").symlink_to(b_sym / "batch.bin")
        expect_reject(b_sym, "symlink forbidden")

        # 8. Negative: symlinked bundle root itself
        sym_root = root / "neg-root-link"
        sym_root.symlink_to(b_fault)
        expect_reject(sym_root, "unsafe symlink")

        # 9. Negative: missing file listed in manifest.json
        b_missing = _make_synthetic_bundle(
            root, "neg-missing",
            records=[(1, 0, b"a")],
            responses=[{"tag": TAG_REJECTED, "payload": b"no"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"yes"}],
            fail_index=0, phase="compare", single_record=True,
        )
        (b_missing / "stderr.txt").unlink()
        expect_reject(b_missing, "missing bundle file")

        # 10. Negative: path traversal in files
        b_trav = _make_synthetic_bundle(
            root, "neg-traversal",
            records=[(1, 0, b"a")],
            responses=[{"tag": TAG_REJECTED, "payload": b"no"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"yes"}],
            fail_index=0, phase="compare", single_record=True,
        )
        m_trav = json.loads((b_trav / "manifest.json").read_text(encoding="utf-8"))
        m_trav["files"]["../escape.bin"] = sha256_bytes(b"x")
        (b_trav / "manifest.json").write_text(json.dumps(m_trav), encoding="utf-8")
        expect_reject(b_trav, "path traversal")

        # 11. Negative: batch.sha256 mismatch
        b_batch = _make_synthetic_bundle(
            root, "neg-batch-sha",
            records=[(1, 0, b"a")],
            responses=[{"tag": TAG_REJECTED, "payload": b"no"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"yes"}],
            fail_index=0, phase="compare", single_record=True,
        )
        m_batch = json.loads((b_batch / "manifest.json").read_text(encoding="utf-8"))
        m_batch["batch"]["sha256"] = "0" * 64
        (b_batch / "manifest.json").write_text(json.dumps(m_batch), encoding="utf-8")
        expect_reject(b_batch, "batch.sha256")

        # 12. Negative: bad schema version
        b_schema = _make_synthetic_bundle(
            root, "neg-schema",
            records=[(1, 0, b"a")],
            responses=[{"tag": TAG_REJECTED, "payload": b"no"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"yes"}],
            fail_index=0, phase="compare", single_record=True,
        )
        m_schema = json.loads((b_schema / "manifest.json").read_text(encoding="utf-8"))
        m_schema["schema"] = "c2blood-failure-bundle-v99"
        (b_schema / "manifest.json").write_text(json.dumps(m_schema), encoding="utf-8")
        expect_reject(b_schema, "schema must be")

        # 13. Negative: duplicate JSON key in manifest.json
        b_dup = _make_synthetic_bundle(
            root, "neg-dup-key",
            records=[(1, 0, b"a")],
            responses=[{"tag": TAG_REJECTED, "payload": b"no"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"yes"}],
            fail_index=0, phase="compare", single_record=True,
        )
        (b_dup / "manifest.json").write_text('{"schema": "a", "schema": "b"}', encoding="utf-8")
        expect_reject(b_dup, "duplicate JSON key")

        # 14. Negative: non-deterministic bundle claiming verified=true
        b_nondet = _make_synthetic_bundle(
            root, "neg-nondet",
            records=[(1, 0, b"a")],
            responses=[{"tag": TAG_REJECTED, "payload": b"no"}],
            expected_responses=[{"tag": TAG_OK, "payload": b"yes"}],
            fail_index=0, phase="compare", single_record=True,
            deterministic=False, verified=False,
        )
        m_nondet = json.loads((b_nondet / "manifest.json").read_text(encoding="utf-8"))
        m_nondet["bisection"]["verified"] = True
        (b_nondet / "manifest.json").write_text(json.dumps(m_nondet), encoding="utf-8")
        expect_reject(b_nondet, "non-deterministic")

        # 15. Negative: malformed C2R2 wire streams (bad magic, non-zero reserved, bad fault length)
        for bad_wire in (
            b"BAD!" + struct.pack("<I", 0),
            _STREAM_HDR.pack(C2R2_MAGIC, 1) + _REC_HDR.pack(0, TAG_OK, b"\x01\x00\x00", 0),
            _STREAM_HDR.pack(C2R2_MAGIC, 1) + _REC_HDR.pack(1, TAG_OK, b"\x00\x00\x00", 0),
            _STREAM_HDR.pack(C2R2_MAGIC, 1) + _REC_HDR.pack(0, TAG_GUEST_FAULT, b"\x00\x00\x00", 12) + bytes(12),
        ):
            try:
                decode_c2r2_responses(bad_wire)
            except ReproError:
                checks += 1
            else:
                raise ReproError(f"failed to reject malformed C2R2 wire bytes: {bad_wire!r}")

    return checks


# ============================================================================
# CLI Entrypoint
# ============================================================================

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate and replay c2blood-failure-bundle-v1 failure bundles."
    )
    parser.add_argument("bundle", nargs="?", help="Path to a failure bundle directory")
    parser.add_argument("--verify-only", action="store_true",
                        help="Validate bundle structure, schema, and SHA-256 digests without executing probes")
    parser.add_argument("--replay", metavar="BUNDLE",
                        help="Validate and replay the recorded bisection artifact from BUNDLE")
    parser.add_argument("--probe", metavar="EXECUTABLE",
                        help="Explicit C2R2 probe executable to use during replay")
    parser.add_argument("--timeout", type=float, default=C2R2_DEFAULT_TIMEOUT,
                        help="Probe timeout in seconds (default: 45)")
    parser.add_argument("--self-test", action="store_true",
                        help="Run synthetic positive and negative failure-bundle self-tests")
    args = parser.parse_args(argv)

    try:
        if args.self_test:
            count = self_test()
            print(f"PASS repro self-test ({count} checks)")
            return 0

        target = args.replay or args.bundle
        if not target:
            parser.error("provide a bundle path, --replay <bundle>, or --self-test")
        if args.replay and args.bundle and args.replay != args.bundle:
            parser.error("specify bundle either positionally or via --replay, not both")

        if args.verify_only:
            manifest = verify_bundle(target)
            print(format_diagnosis(manifest, status="verified-only"))
            return 0

        probe_cmd = [args.probe] if args.probe else None
        matched, _, _, line = replay_bundle(target, probe_cmd=probe_cmd, timeout=args.timeout)
        print(line)
        return 0 if matched else 1
    except (ReproError, OSError, ValueError) as exc:
        print(f"repro: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

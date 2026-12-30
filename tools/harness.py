"""C2R2 wire protocol, isolated native ASan/UBSan probes, Blood Driver, and honest bisection."""
from __future__ import annotations

import argparse
import ctypes as ct
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import selectors
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Iterable, Mapping, Sequence
import weakref

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    BUILD, ENV, PACKAGES, ROOT, TOOLS,
    NativeReferenceFailure, Problem, linked_libraries, run, sha,
)

# ============================================================================
# C2R2 Wire Protocol Constants & Codec (§5.1, byte-identical to tools/repro.py)
# ============================================================================

BUNDLE_SCHEMA = "c2blood-failure-bundle-v1"
SIG_SCHEMA = "c2r2-sig-v1"
C2R2_MAGIC = b"C2R2"
C2R2_MAX_PAYLOAD = 64 * 1024 * 1024
C2R2_STDERR_CAP = 1 * 1024 * 1024
C2R2_CHUNK_BYTES = 64 * 1024
C2R2_DEFAULT_TIMEOUT = 45.0
C2R2_KILL_GRACE = 2.0
MAX_DDMIN_TRIALS = 200

TAG_OK, TAG_REJECTED, TAG_GUEST_FAULT, TAG_GUEST_EXCEPTION, TAG_HOST_ERROR = 0, 1, 2, 3, 4
TAG_NAMES = {0: "ok", 1: "rejected", 2: "guest_fault", 3: "guest_exception", 4: "host_error"}
FAULT_NAMES = {
    0: "FAULT_NONE", 1: "FAULT_OOB", 2: "FAULT_STACK", 3: "FAULT_CALL",
    4: "FAULT_BAD_FREE", 5: "FAULT_DOUBLE_FREE", 6: "FAULT_HEAP", 7: "FAULT_STEP_LIMIT",
    8: "FAULT_NULL_DEREF", 9: "FAULT_RO_WRITE", 10: "FAULT_CANARY", 11: "FAULT_BAD_JMP",
    12: "FAULT_UNREACHABLE",
}
FAULT_GROUP = 0x6661756C
EXIT_GROUP = 0x65786974

_STREAM_HDR = struct.Struct("<4sI")
_REC_HDR = struct.Struct("<IB3sI")
_REQ_HDR = struct.Struct("<III")
_FAULT_HDR = struct.Struct("<B3sIIQIIII")
assert _FAULT_HDR.size == 36

_FAULT_FIELD_KEYS = ("fault_code", "fault_addr", "sp", "brk", "exc_group", "exc_code", "exc_msg", "exc_data")
_SANITIZER_MARKERS = (
    b"AddressSanitizer", b"UndefinedBehaviorSanitizer", b"LeakSanitizer",
    b"runtime error:", b"SUMMARY: UndefinedBehaviorSanitizer", b"ERROR: AddressSanitizer",
)
_FATAL_SIGNALS = {
    s for s in (getattr(signal, n, None) for n in ("SIGABRT", "SIGILL", "SIGTRAP", "SIGSEGV", "SIGBUS"))
    if s is not None
}


class C2R2Failure(Problem):
    """Structured C2R2 differential, fault, or stream failure with optional failure bundle."""

    def __init__(
        self, message: str, *, outcome: ProbeOutcome | None = None,
        signature: dict[str, Any] | None = None, fail_index: int | None = None,
        unknown_failing_index: bool = False, committed_record_count: int = 0,
        bundle_dir: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.signature = signature
        self.fail_index = fail_index
        self.unknown_failing_index = unknown_failing_index
        self.committed_record_count = committed_record_count
        self.bundle_dir = bundle_dir


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sanitize_id(raw: str, fallback: str = "case") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw)).strip("._-") or fallback
    return ("x" + cleaned if not cleaned[0].isalnum() else cleaned)[:120]


def encode_fault_header(
    *, fault_code: int, fault_addr: int = 0, sp: int = 0, brk: int = 0,
    exc_group: int = 0, exc_code: int = 0, exc_msg: int = 0, exc_data: int = 0,
) -> bytes:
    if not (0 <= fault_code <= 0xFF):
        raise Problem(f"fault_code out of range: {fault_code}")
    for name, val in (("fault_addr", fault_addr), ("sp", sp), ("exc_group", exc_group),
                      ("exc_code", exc_code), ("exc_msg", exc_msg), ("exc_data", exc_data)):
        if not (0 <= val <= 0xFFFFFFFF):
            raise Problem(f"{name} out of u32 range: {val}")
    if not (0 <= brk <= 0xFFFFFFFFFFFFFFFF):
        raise Problem(f"brk out of u64 range: {brk}")
    return _FAULT_HDR.pack(fault_code, b"\x00\x00\x00", fault_addr, sp, brk,
                           exc_group, exc_code, exc_msg, exc_data)


def decode_fault_header(payload: bytes) -> dict[str, int]:
    if len(payload) < _FAULT_HDR.size:
        raise Problem(f"short 36-byte fault header ({len(payload)} bytes)")
    fc, res, fa, sp, brk, eg, ec, em, ed = _FAULT_HDR.unpack_from(payload, 0)
    if res != b"\x00\x00\x00":
        raise Problem(f"non-zero reserved bytes in fault header: {res!r}")
    return {"fault_code": fc, "fault_addr": fa, "sp": sp, "brk": brk,
            "exc_group": eg, "exc_code": ec, "exc_msg": em, "exc_data": ed}


def encode_c2r2_requests(records: Sequence[tuple[int, int, bytes]]) -> bytes:
    out = bytearray(_STREAM_HDR.pack(C2R2_MAGIC, len(records)))
    for idx, (op, arg, data) in enumerate(records):
        if not isinstance(data, (bytes, bytearray)):
            raise Problem(f"C2R2 request[{idx}] data must be bytes")
        payload = _REQ_HDR.pack(op & 0xFFFFFFFF, arg & 0xFFFFFFFF, len(data)) + bytes(data)
        if len(payload) > C2R2_MAX_PAYLOAD:
            raise Problem(f"C2R2 request[{idx}] exceeds 64 MiB cap")
        out.extend(_REC_HDR.pack(idx, TAG_OK, b"\x00\x00\x00", len(payload)))
        out.extend(payload)
    return bytes(out)


def decode_c2r2_requests(data: bytes) -> list[tuple[int, int, bytes]]:
    if len(data) < _STREAM_HDR.size:
        raise Problem("truncated C2R2 request stream header")
    magic, count = _STREAM_HDR.unpack_from(data, 0)
    if magic != C2R2_MAGIC:
        raise Problem(f"bad C2R2 request magic {magic!r}")
    pos = _STREAM_HDR.size
    records: list[tuple[int, int, bytes]] = []
    for expected_idx in range(count):
        if pos + _REC_HDR.size > len(data):
            raise Problem(f"truncated C2R2 request record header {expected_idx}")
        idx, tag, reserved, plen = _REC_HDR.unpack_from(data, pos)
        pos += _REC_HDR.size
        if idx != expected_idx or tag != TAG_OK or reserved != b"\x00\x00\x00" or plen > C2R2_MAX_PAYLOAD:
            raise Problem(f"malformed C2R2 request header at {expected_idx}")
        if pos + plen > len(data):
            raise Problem(f"truncated C2R2 request payload at {expected_idx}")
        payload = data[pos : pos + plen]
        pos += plen
        if len(payload) < _REQ_HDR.size:
            raise Problem(f"short C2R2 request body at {expected_idx}")
        op, arg, dlen = _REQ_HDR.unpack_from(payload, 0)
        if len(payload) != _REQ_HDR.size + dlen:
            raise Problem(f"C2R2 request dlen mismatch at {expected_idx}")
        records.append((op, arg, payload[_REQ_HDR.size :]))
    if pos != len(data):
        raise Problem(f"trailing bytes in C2R2 request stream ({len(data) - pos} extra)")
    return records


def encode_c2r2_responses(records: Sequence[Mapping[str, Any]]) -> bytes:
    out = bytearray(_STREAM_HDR.pack(C2R2_MAGIC, len(records)))
    for idx, rec in enumerate(records):
        tag = rec["tag"]
        if tag not in TAG_NAMES:
            raise Problem(f"invalid C2R2 response tag {tag!r} at index {idx}")
        if tag in (TAG_OK, TAG_REJECTED):
            payload = bytes(rec.get("payload", b""))
        elif tag == TAG_GUEST_FAULT:
            payload = encode_fault_header(**rec["header"])
        elif tag == TAG_GUEST_EXCEPTION:
            payload = encode_fault_header(**rec["header"]) + rec.get("message", "").encode("utf-8")
        else:
            payload = rec.get("message", "").encode("utf-8")
        if len(payload) > C2R2_MAX_PAYLOAD:
            raise Problem(f"C2R2 response[{idx}] exceeds 64 MiB cap")
        out.extend(_REC_HDR.pack(idx, tag, b"\x00\x00\x00", len(payload)))
        out.extend(payload)
    return bytes(out)


def decode_c2r2_responses(
    data: bytes, expected_count: int | None = None, *, allow_partial: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    def fail(msg: str, parsed: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
        if allow_partial:
            return parsed, False
        raise Problem(msg)

    if len(data) < _STREAM_HDR.size:
        return fail("truncated C2R2 response stream header", [])
    magic, count = _STREAM_HDR.unpack_from(data, 0)
    if magic != C2R2_MAGIC:
        return fail(f"bad C2R2 response magic {magic!r}", [])
    if expected_count is not None and count != expected_count:
        return fail(f"C2R2 response count mismatch: got {count}, expected {expected_count}", [])

    pos = _STREAM_HDR.size
    parsed: list[dict[str, Any]] = []
    for expected_idx in range(count):
        if pos + _REC_HDR.size > len(data):
            return fail(f"truncated C2R2 response header at {expected_idx}", parsed)
        idx, tag, reserved, plen = _REC_HDR.unpack_from(data, pos)
        pos += _REC_HDR.size
        if idx != expected_idx or tag not in TAG_NAMES or reserved != b"\x00\x00\x00" or plen > C2R2_MAX_PAYLOAD:
            return fail(f"malformed C2R2 response header at {expected_idx}", parsed)
        if pos + plen > len(data):
            return fail(f"truncated C2R2 response payload at {expected_idx}", parsed)
        payload = data[pos : pos + plen]
        pos += plen

        entry: dict[str, Any] = {"index": idx, "tag": tag, "kind": TAG_NAMES[tag], "payload": payload}
        if tag == TAG_GUEST_FAULT:
            if len(payload) != _FAULT_HDR.size:
                return fail(f"GuestFault record {idx} must be 36 bytes", parsed)
            hdr = decode_fault_header(payload)
            if hdr["fault_code"] == 0:
                return fail(f"GuestFault record {idx} has fault_code == 0", parsed)
            entry["header"] = hdr
        elif tag == TAG_GUEST_EXCEPTION:
            if len(payload) < _FAULT_HDR.size:
                return fail(f"GuestException record {idx} shorter than 36 bytes", parsed)
            hdr = decode_fault_header(payload)
            if hdr["fault_code"] != 0:
                return fail(f"GuestException record {idx} must have fault_code == 0", parsed)
            try:
                entry["message"] = payload[_FAULT_HDR.size :].decode("utf-8")
            except UnicodeDecodeError:
                return fail(f"GuestException record {idx} invalid UTF-8", parsed)
            entry["header"] = hdr
        elif tag == TAG_HOST_ERROR:
            try:
                entry["message"] = payload.decode("utf-8")
            except UnicodeDecodeError:
                return fail(f"HostError record {idx} invalid UTF-8", parsed)
        parsed.append(entry)

    if pos != len(data):
        return fail(f"trailing bytes after C2R2 response stream ({len(data) - pos} extra)", parsed)
    return parsed, True


# ============================================================================
# Canonical Signature (c2r2-sig-v1) & Isolated Subprocess Execution (§5.2)
# ============================================================================

def build_expected_from_response(
    response: Mapping[str, Any], *, exit_code: int = 0, sig_num: int | None = None,
) -> dict[str, Any]:
    tag = response["tag"]
    return {
        "kind": TAG_NAMES[tag], "tag": tag,
        "payload_sha256": sha256_bytes(response["payload"]),
        "exit_code": exit_code, "signal": sig_num,
    }


def build_actual_from_response(
    response: Mapping[str, Any], *, stderr: bytes = b"", exit_code: int = 0, sig_num: int | None = None,
) -> dict[str, Any]:
    tag = response["tag"]
    actual: dict[str, Any] = {
        "kind": TAG_NAMES[tag], "tag": tag,
        "payload_sha256": sha256_bytes(response["payload"]),
        "stderr_sha256": sha256_bytes(stderr),
        "exit_code": exit_code, "signal": sig_num,
    }
    if tag in (TAG_GUEST_FAULT, TAG_GUEST_EXCEPTION):
        hdr = response["header"]
        for fk in _FAULT_FIELD_KEYS:
            actual[fk] = hdr[fk]
    if tag in (TAG_GUEST_EXCEPTION, TAG_HOST_ERROR):
        actual["message_sha256"] = sha256_bytes(response.get("message", "").encode("utf-8"))
    return actual


def make_signature(
    *, phase: str, original_op: dict[str, int] | None, expected: dict[str, Any], actual: dict[str, Any],
) -> dict[str, Any]:
    return {"schema": SIG_SCHEMA, "phase": phase, "original_op": original_op, "expected": expected, "actual": actual}


def signatures_equal(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> bool:
    return a is not None and b is not None and canonical_json(a) == canonical_json(b)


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


def terminate_process_group(proc: subprocess.Popen[bytes], grace: float = C2R2_KILL_GRACE) -> None:
    """Terminate a child's process group cleanly via SIGTERM, grace period, then SIGKILL."""
    if proc.poll() is not None:
        return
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
    cwd: Path | str = BUILD,
    env: Mapping[str, str] | None = None,
    timeout: float = C2R2_DEFAULT_TIMEOUT,
    expected_count: int | None = None,
) -> ProbeOutcome:
    """Execute a C2R2 probe in its own process group with concurrent non-blocking I/O."""
    child_env = {**ENV, **(dict(env) if env is not None else {})}
    proc = subprocess.Popen(
        [str(c) for c in cmd], cwd=str(cwd), env=child_env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        os.set_blocking(stream.fileno(), False)

    sel = selectors.DefaultSelector()
    in_view = memoryview(request_bytes)
    in_pos = 0
    if len(in_view) == 0:
        proc.stdin.close()
    else:
        sel.register(proc.stdin, selectors.EVENT_WRITE, "stdin")
    sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
    sel.register(proc.stderr, selectors.EVENT_READ, "stderr")

    stdout_buf, stderr_buf = bytearray(), bytearray()
    stderr_truncated = timed_out = False
    deadline = time.monotonic() + timeout
    try:
        while sel.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                terminate_process_group(proc)
                break
            for key, _ in sel.select(timeout=min(0.1, remaining)):
                tag, fd = key.data, key.fileobj.fileno()
                if tag == "stdin":
                    try:
                        n = os.write(fd, in_view[in_pos : min(in_pos + C2R2_CHUNK_BYTES, len(in_view))])
                        if n > 0:
                            in_pos += n
                    except BlockingIOError:
                        continue
                    except (BrokenPipeError, OSError):
                        in_pos = len(in_view)
                    if in_pos >= len(in_view):
                        sel.unregister(key.fileobj)
                        try:
                            key.fileobj.close()
                        except OSError:
                            pass
                else:
                    try:
                        chunk = os.read(fd, C2R2_CHUNK_BYTES)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        sel.unregister(key.fileobj)
                        key.fileobj.close()
                    elif tag == "stdout":
                        stdout_buf.extend(chunk)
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
                terminate_process_group(proc)
            else:
                try:
                    proc.wait(timeout=max(0.1, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    timed_out = True
                    terminate_process_group(proc)

    rc = proc.returncode
    exit_code = rc if (rc is not None and rc >= 0) else None
    signal_num = -rc if (rc is not None and rc < 0) else None
    raw_stdout = bytes(stdout_buf)
    responses, wire_ok = decode_c2r2_responses(raw_stdout, expected_count=expected_count, allow_partial=True)
    return ProbeOutcome(
        responses=responses,
        complete=wire_ok and not timed_out and exit_code == 0 and signal_num is None,
        committed_record_count=len(responses),
        raw_stdout=raw_stdout,
        stderr=bytes(stderr_buf),
        stderr_truncated=stderr_truncated,
        exit_code=exit_code,
        signal_num=signal_num,
        timed_out=timed_out,
    )


# ============================================================================
# Native Sanitizer Probing, §2.4 long double Probe, and Native C2R2 Driver
# ============================================================================

_SAN_CACHE: dict[tuple[str, bool], tuple[list[str], str]] = {}
_LDBL_CACHE: dict[str, list[str] | None] = {}


def ubsan_enabled(ubsan: bool = False) -> bool:
    return bool(ubsan) or os.getenv("C2BLOOD_UBSAN", "").strip().lower() in ("1", "true", "yes")


def sanitizer_env(enabled: bool = True) -> dict[str, str]:
    if not enabled:
        return {}
    return {
        "ASAN_OPTIONS": "detect_leaks=0:abort_on_error=1:handle_segv=1",
        "UBSAN_OPTIONS": "print_stacktrace=1:halt_on_error=1",
    }


def probe_sanitizer_flags(clang: str | None = None, *, want_asan: bool = True) -> tuple[list[str], str]:
    """Probe host clang for ASan+UBSan support, falling back cleanly if ASan is unavailable."""
    cc = clang or TOOLS["clang"]
    key = (cc, bool(want_asan))
    if key in _SAN_CACHE:
        return list(_SAN_CACHE[key][0]), _SAN_CACHE[key][1]
    base = ["-O1", "-g", "-fno-omit-frame-pointer"]
    cands: list[tuple[list[str], str]] = []
    if want_asan:
        cands.append(([*base, "-fsanitize=address,undefined", "-fno-sanitize-recover=all"], "asan+ubsan"))
    cands.append(([*base, "-fsanitize=undefined", "-fno-sanitize-recover=all"], "ubsan"))
    cands.append(([*base, "-fsanitize=undefined", "-fsanitize-trap=undefined", "-fno-sanitize-recover=all"], "ubsan-trap"))
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="san-probe-") as tmp:
        src, exe = Path(tmp) / "p.c", Path(tmp) / "p"
        src.write_text("int main(void) { volatile int x = 1; return x - 1; }\n", encoding="utf-8")
        for flags, label in cands:
            c = subprocess.run([cc, "-std=c11", *flags, str(src), "-o", str(exe)],
                               cwd=tmp, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            if c.returncode != 0:
                continue
            r = subprocess.run([str(exe)], cwd=tmp, env={**ENV, **sanitizer_env(True)},
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
            if r.returncode == 0:
                _SAN_CACHE[key] = (list(flags), label)
                return list(flags), label
    _SAN_CACHE[key] = (["-O1", "-g"], "none")
    return ["-O1", "-g"], "none"


def probe_host_long_double_flags(clang: str | None = None) -> list[str] | None:
    """Probe host C compiler for 8-byte IEEE-754 binary64 long double (§2.4)."""
    cc = clang or TOOLS["clang"]
    if cc in _LDBL_CACHE:
        cached = _LDBL_CACHE[cc]
        return list(cached) if cached is not None else None
    code = (
        '#include <float.h>\n'
        '_Static_assert(sizeof(long double) == 8, "ldbl size");\n'
        '_Static_assert(LDBL_MANT_DIG == 53, "ldbl mant");\n'
        'int main(void) { return 0; }\n'
    )
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="ldbl-probe-") as tmp:
        src, exe = Path(tmp) / "ld.c", Path(tmp) / "ld"
        src.write_text(code, encoding="utf-8")
        for extra in ([], ["-mlong-double-64"]):
            flags = [*extra, "-ffp-contract=off"]
            c = subprocess.run([cc, "-std=c11", *flags, str(src), "-o", str(exe)],
                               cwd=tmp, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            if c.returncode == 0:
                _LDBL_CACHE[cc] = flags
                return list(flags)
    _LDBL_CACHE[cc] = None
    return None


def is_sanitizer_failure(outcome: ProbeOutcome) -> bool:
    return any(m in outcome.stderr for m in _SANITIZER_MARKERS) or outcome.signal_num in _FATAL_SIGNALS


C2R2_NATIVE_C_HEADER = r'''#ifndef C2R2_NATIVE_H
#define C2R2_NATIVE_H
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define C2R2_TAG_OK 0u
#define C2R2_TAG_REJECTED 1u
#define C2R2_TAG_GUEST_FAULT 2u
#define C2R2_TAG_GUEST_EXCEPTION 3u
#define C2R2_TAG_HOST_ERROR 4u
#define C2R2_MAX_PAYLOAD (64u * 1024u * 1024u)
#define C2R2_FLUSH_THRESHOLD 65536u
#define C2R2_EXIT_GROUP 0x65786974u
#define C2R2_FAULT_GROUP 0x6661756cu

static const uint8_t C2R2_EMPTY[1] = {0};

typedef struct {
    uint8_t fault_code; uint32_t fault_addr; uint32_t sp; uint64_t brk;
    uint32_t exc_group; uint32_t exc_code; uint32_t exc_msg; uint32_t exc_data;
} C2R2FaultHeader;

typedef struct { uint8_t *buf; size_t len; size_t cap; int terminal; } C2R2Out;

static uint32_t c2r2_get_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void c2r2_put_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xffu); p[1] = (uint8_t)((v >> 8) & 0xffu);
    p[2] = (uint8_t)((v >> 16) & 0xffu); p[3] = (uint8_t)((v >> 24) & 0xffu);
}
static void c2r2_put_u64_le(uint8_t *p, uint64_t v) {
    for (int i = 0; i < 8; i++) p[i] = (uint8_t)((v >> (8 * i)) & 0xffu);
}
static void c2r2_out_append(C2R2Out *o, const void *src, size_t n) {
    if (n == 0) return;
    if (o->len + n > o->cap) {
        size_t nc = o->cap ? o->cap * 2 : 4096;
        while (nc < o->len + n) nc *= 2;
        uint8_t *nb = (uint8_t *)realloc(o->buf, nc);
        if (!nb) _Exit(11);
        o->buf = nb; o->cap = nc;
    }
    memcpy(o->buf + o->len, src, n);
    o->len += n;
}
static int c2r2_out_flush(C2R2Out *o, int force) {
    if ((force && o->len > 0) || o->len >= C2R2_FLUSH_THRESHOLD) {
        if (fwrite(o->buf, 1, o->len, stdout) != o->len || fflush(stdout) != 0) return 0;
        o->len = 0;
    }
    return 1;
}
static int c2r2_read_exact(void *dst, size_t n) {
    uint8_t *p = (uint8_t *)dst; size_t got = 0;
    while (got < n) { size_t r = fread(p + got, 1, n - got, stdin); if (!r) return 0; got += r; }
    return 1;
}
static void c2r2_pack_fault_header(uint8_t out[36], const C2R2FaultHeader *h) {
    out[0] = h->fault_code; out[1] = out[2] = out[3] = 0;
    c2r2_put_u32_le(out + 4, h->fault_addr); c2r2_put_u32_le(out + 8, h->sp);
    c2r2_put_u64_le(out + 12, h->brk); c2r2_put_u32_le(out + 20, h->exc_group);
    c2r2_put_u32_le(out + 24, h->exc_code); c2r2_put_u32_le(out + 28, h->exc_msg);
    c2r2_put_u32_le(out + 32, h->exc_data);
}
static void c2r2_emit_raw(C2R2Out *o, uint32_t idx, uint8_t tag, const void *data, size_t len) {
    uint8_t rh[12]; c2r2_put_u32_le(rh, idx); rh[4] = tag; rh[5] = rh[6] = rh[7] = 0;
    c2r2_put_u32_le(rh + 8, (uint32_t)len);
    c2r2_out_append(o, rh, 12);
    if (len > 0) c2r2_out_append(o, data, len);
}
static void c2r2_reply_ok(C2R2Out *o, uint32_t idx, const void *d, size_t n) { c2r2_emit_raw(o, idx, C2R2_TAG_OK, d, n); }
static void c2r2_reply_rejected(C2R2Out *o, uint32_t idx, const void *d, size_t n) { c2r2_emit_raw(o, idx, C2R2_TAG_REJECTED, d, n); }
static void c2r2_reply_guest_fault(C2R2Out *o, uint32_t idx, const C2R2FaultHeader *h) {
    uint8_t fh[36]; C2R2FaultHeader c = *h; if (c.fault_code == 0) c.fault_code = 12;
    c2r2_pack_fault_header(fh, &c); c2r2_emit_raw(o, idx, C2R2_TAG_GUEST_FAULT, fh, 36); o->terminal = 1;
}
static void c2r2_reply_guest_exception(C2R2Out *o, uint32_t idx, const C2R2FaultHeader *h, const char *msg) {
    uint8_t fh[36], rh[12]; C2R2FaultHeader c = *h; c.fault_code = 0; c2r2_pack_fault_header(fh, &c);
    size_t mlen = msg ? strlen(msg) : 0;
    c2r2_put_u32_le(rh, idx); rh[4] = C2R2_TAG_GUEST_EXCEPTION; rh[5] = rh[6] = rh[7] = 0;
    c2r2_put_u32_le(rh + 8, (uint32_t)(36 + mlen));
    c2r2_out_append(o, rh, 12); c2r2_out_append(o, fh, 36);
    if (mlen > 0) c2r2_out_append(o, msg, mlen);
    o->terminal = 1;
}
static void c2r2_reply_host_error(C2R2Out *o, uint32_t idx, const char *msg) {
    c2r2_emit_raw(o, idx, C2R2_TAG_HOST_ERROR, msg, msg ? strlen(msg) : 0);
}
typedef void (*C2R2Handler)(C2R2Out *out, uint32_t idx, uint32_t op, uint32_t arg,
                            const uint8_t *data, uint32_t dlen, void *ud);
static int c2r2_run(C2R2Handler handler, void *ud, int init_ok, const char *init_err) {
    uint8_t sh[8];
    if (!c2r2_read_exact(sh, 8) || memcmp(sh, "C2R2", 4) != 0) return 2;
    uint32_t count = c2r2_get_u32_le(sh + 4);
    C2R2Out out = {NULL, 0, 0, !init_ok};
    c2r2_out_append(&out, "C2R2", 4);
    uint8_t cnt[4]; c2r2_put_u32_le(cnt, count); c2r2_out_append(&out, cnt, 4);
    uint8_t *buf = NULL; size_t buf_cap = 0;
    for (uint32_t i = 0; i < count; i++) {
        uint8_t rh[12], rq[12];
        if (!c2r2_read_exact(rh, 12)) { free(buf); free(out.buf); return 2; }
        uint32_t idx = c2r2_get_u32_le(rh), plen = c2r2_get_u32_le(rh + 8);
        if (idx != i || rh[4] || rh[5] || rh[6] || rh[7] || plen < 12 || plen > C2R2_MAX_PAYLOAD ||
            !c2r2_read_exact(rq, 12)) { free(buf); free(out.buf); return 2; }
        uint32_t op = c2r2_get_u32_le(rq), arg = c2r2_get_u32_le(rq + 4), dlen = c2r2_get_u32_le(rq + 8);
        if ((uint64_t)dlen + 12u != (uint64_t)plen) { free(buf); free(out.buf); return 2; }
        if (dlen > buf_cap) {
            uint8_t *nb = (uint8_t *)realloc(buf, (size_t)dlen + 1);
            if (!nb) { free(buf); free(out.buf); return 11; }
            buf = nb; buf_cap = dlen;
        }
        if (dlen > 0 && !c2r2_read_exact(buf, dlen)) { free(buf); free(out.buf); return 2; }
        if (out.terminal) {
            c2r2_reply_host_error(&out, i, (!init_ok && i == 0 && init_err) ? init_err : "state_terminal");
        } else {
            handler(&out, i, op, arg, dlen > 0 ? buf : C2R2_EMPTY, dlen, ud);
        }
        if (!c2r2_out_flush(&out, 0)) { free(buf); free(out.buf); return 5; }
    }
    if (fgetc(stdin) != EOF) { free(buf); free(out.buf); return 2; }
    if (!c2r2_out_flush(&out, 1)) { free(buf); free(out.buf); return 5; }
    free(buf); free(out.buf);
    return 0;
}
#endif
'''


def _classify_native_failure(name: str, outcome: ProbeOutcome) -> NativeReferenceFailure:
    stderr_text = outcome.stderr.decode("utf-8", "replace").strip()
    if is_sanitizer_failure(outcome):
        reason = "sanitizer trap"
    elif outcome.timed_out:
        reason = "timeout"
    elif outcome.signal_num is not None:
        reason = f"signal {outcome.signal_num}"
    elif outcome.exit_code not in (None, 0):
        reason = f"exit {outcome.exit_code}"
    else:
        reason = f"incomplete stream ({outcome.committed_record_count} committed)"
    return NativeReferenceFailure(
        f"native_reference_failure ({name}): {reason}" + (f"\n{stderr_text[:2000]}" if stderr_text else ""),
        outcome=outcome,
    )


class NativeC2R2Driver:
    """Isolated native C reference probe executable speaking C2R2 with optional ASan+UBSan."""

    def __init__(
        self, name: str, probe_c: str, files: Sequence[Path | str] = (), flags: Sequence[str] = (),
        *, ubsan: bool = False, timeout: float = C2R2_DEFAULT_TIMEOUT, link_math: bool = False,
    ) -> None:
        self.name = name
        self.timeout = timeout
        self.use_san = ubsan_enabled(ubsan)
        self._tmpdir = Path(tempfile.mkdtemp(dir=BUILD, prefix=f"native-c2r2-{name}-"))
        self._finalizer = weakref.finalize(self, shutil.rmtree, self._tmpdir, True)
        (self._tmpdir / "c2r2_native.h").write_text(C2R2_NATIVE_C_HEADER, encoding="utf-8")
        probe_path = self._tmpdir / f"{name}_probe.c"
        probe_path.write_text(probe_c, encoding="utf-8")
        self.binary = self._tmpdir / f"{name}_native_probe"
        cc_flags, self.sanitizer_mode = probe_sanitizer_flags() if self.use_san else (["-O3"], "none")
        cflags = [str(f) for f in flags if not str(f).startswith("-l")]
        lflags = [str(f) for f in flags if str(f).startswith("-l")]
        if (link_math or sys.platform.startswith("linux")) and "-lm" not in lflags:
            lflags.append("-lm")
        run([
            "clang", "-std=c11", *cc_flags, f"-I{self._tmpdir}", *cflags,
            str(probe_path), *[str(f) for f in files], *lflags, "-o", str(self.binary),
        ], cwd=BUILD)
        self.last_outcome: ProbeOutcome | None = None

    def close(self) -> None:
        self._finalizer()

    def __enter__(self) -> NativeC2R2Driver:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def run_batch(self, records: Iterable[tuple[int, int, bytes]], *, timeout: float | None = None) -> ProbeOutcome:
        items = list(records)
        outcome = run_c2r2_probe(
            [str(self.binary)], encode_c2r2_requests(items), cwd=BUILD,
            env=sanitizer_env(self.use_san),
            timeout=self.timeout if timeout is None else timeout,
            expected_count=len(items),
        )
        self.last_outcome = outcome
        if not outcome.complete:
            raise _classify_native_failure(self.name, outcome)
        for rec in outcome.responses:
            if rec["tag"] not in (TAG_OK, TAG_REJECTED):
                detail = rec.get("message") or str(rec.get("header", ""))
                raise NativeReferenceFailure(
                    f"native_reference_failure ({self.name}): record {rec['index']} returned {rec['kind']} ({detail})",
                    outcome=outcome,
                )
        return outcome

    def __call__(self, records: Iterable[tuple[int, int, bytes]]) -> list[bytes | None]:
        return [rec["payload"] if rec["tag"] == TAG_OK else None for rec in self.run_batch(records).responses]


def native(name, files, flags=(), *, ubsan=False):
    """Legacy shared-library loader retained for backwards compatibility (e.g. frame_oracle.py)."""
    use_ubsan = ubsan_enabled(ubsan)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix=f"native-{name}-") as temp:
        if sys.platform == "darwin":
            path, link_flags = Path(temp) / f"{name}.dylib", ["-dynamiclib"]
        elif sys.platform.startswith("linux"):
            path, link_flags = Path(temp) / f"lib{name}.so", ["-shared", "-lm"]
        else:
            raise Problem(f"native oracle build unsupported on {sys.platform}")
        compile_flags = (
            ["-O1", "-g", "-fno-omit-frame-pointer", "-fsanitize=undefined,float-cast-overflow",
             "-fsanitize-trap=undefined,float-cast-overflow", "-fno-sanitize-recover=all"]
            if use_ubsan else ["-O3"]
        )
        run(["clang", "-std=c11", *compile_flags, "-fPIC", *flags, *files, *link_flags, "-o", path], cwd=BUILD)
        return ct.CDLL(str(path))


def signature(lib, symbol, result, *args):
    f = getattr(lib, symbol)
    f.argtypes, f.restype = args, result
    return f


def check_version(header, prefix, native_text, driver):
    """Require the upstream header, loaded C and translated functions to agree."""
    source = header.read_text()

    def component(key):
        macro = f"{prefix}_VERSION_{key}"
        m = re.search(rf"(?m)^#\s*define\s+{macro}\s+([0-9]+)\b", source)
        if not m:
            raise Problem(f"version macro missing: {macro}")
        return m[1]

    release = "RELEASE" if prefix == "LZ4" else "PATCH"
    expected = ".".join(map(component, ("MAJOR", "MINOR", release)))
    guest = driver([(9, 0, b"")])[0]
    if guest != expected.encode() or native_text != guest:
        raise Problem(f"{prefix} version mismatch: header {expected}, native {native_text!r}, Blood {guest!r}")
    return expected


# ============================================================================
# Blood C2R2 Probe Driver
# ============================================================================

def _resolve_harness_main(harness_dir=None, harness_main=None):
    for raw in (harness_main, os.getenv("C2BLOOD_HARNESS_MAIN", "").strip() or None):
        if raw is not None:
            cand = Path(raw)
            if not cand.is_file():
                raise Problem(f"missing Blood harness entry {cand}")
            return cand
    cands = []
    if harness_dir is not None:
        hdir = Path(harness_dir)
        cands.extend([hdir / "main.blood", hdir / "harness_main.blood"])
    cands.extend([Path(__file__).resolve().parent / "harness_main.blood", ROOT / "tests/harness/main.blood"])
    for cand in cands:
        if cand.is_file():
            return cand
    raise Problem(f"missing Blood harness main.blood (checked {', '.join(str(c) for c in cands)})")


def _resolve_harness_dir(name, harness_dir=None):
    if harness_dir is not None:
        d = Path(harness_dir)
        if not (d / f"{name}.blood").is_file():
            raise Problem(f"missing Blood harness driver {d / (name + '.blood')}")
        return d
    cands = []
    recipe_dir = os.getenv("C2BLOOD_RECIPE_DIR", "").strip()
    if recipe_dir:
        cands.append(Path(recipe_dir) / "tests" / "harness")
    cands.append(ROOT / "tests" / "harness")
    for d in cands:
        if (d / f"{name}.blood").is_file():
            return d
    raise Problem(f"missing Blood harness driver {name}.blood (checked {', '.join(str(d / (name + '.blood')) for d in cands)})")


class Driver:
    """Isolated Blood-only C2R2 consumer probe builder and executor."""

    def __init__(
        self, name, package=None, opt=3, harness_dir=None, harness_main=None,
        caps=None, dep_caps=None, *, timeout=C2R2_DEFAULT_TIMEOUT, work_dir=None,
    ):
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise Problem(f"invalid harness driver name {name!r}")
        main_src = _resolve_harness_main(harness_dir=harness_dir, harness_main=harness_main)
        hdir = _resolve_harness_dir(name, harness_dir=harness_dir)
        driver_caps = [".Stdio"] if caps is None else list(caps)
        library_caps = [] if dep_caps is None else list(dep_caps)
        pkg_path = Path(package) if package is not None else PACKAGES / name

        work = Path(work_dir) if work_dir is not None else (BUILD / f"verify {name} opt{opt}")
        if work.exists():
            shutil.rmtree(work)
        driver_dir = work / "verify"
        driver_dir.mkdir(parents=True)
        (work / "workspace.blood").write_text('Workspace { members: ["verify", "library"] }\n', encoding="utf-8")
        shutil.copytree(pkg_path, work / "library")
        driver_code = (hdir / f"{name}.blood").read_text(encoding="utf-8")
        entry_sym = "verify.c2r2.main" if "namespace verify.c2r2" in driver_code else "verify.main"
        (driver_dir / "package.blood").write_text(
            f'Package {{ name: "verify", entry: "{entry_sym}", caps: [{", ".join(driver_caps)}], '
            f'deps: [Dep {{ name: "{name}", source: .Path {{ path: "../library" }}, '
            f'caps: [{", ".join(library_caps)}] }}] }}\n',
            encoding="utf-8",
        )
        shutil.copyfile(main_src, driver_dir / "main.blood")
        shutil.copyfile(hdir / f"{name}.blood", driver_dir / f"{name}.blood")
        version = hdir / (name + "_version.blood")
        if version.is_file():
            shutil.copyfile(version, work / "library" / (name + "_version.blood"))
        self.binary = work / "probe"
        run(["blood", "build", entry_sym, "--opt", str(opt), "-o", self.binary], cwd=work)
        linked_libraries(self.binary)
        self.name, self.package, self.opt = name, str(pkg_path), int(opt)
        self.harness_dir, self.harness_main = str(hdir), str(main_src)
        self.caps, self.dep_caps, self.timeout = driver_caps, library_caps, float(timeout)
        self.last_outcome: ProbeOutcome | None = None

    def repro_metadata(self) -> dict[str, Any]:
        return {
            "mode": "blood_driver", "driver_name": self.name, "package": self.package,
            "opt": self.opt, "harness_dir": self.harness_dir, "harness_main": self.harness_main,
            "caps": self.caps, "dep_caps": self.dep_caps,
        }

    def run_batch(self, records: Iterable[tuple[int, int, bytes]], *, timeout: float | None = None) -> ProbeOutcome:
        items = list(records)
        outcome = run_c2r2_probe(
            [str(self.binary)], encode_c2r2_requests(items), cwd=BUILD,
            timeout=self.timeout if timeout is None else timeout, expected_count=len(items),
        )
        self.last_outcome = outcome
        return outcome

    def __call__(self, records: Iterable[tuple[int, int, bytes]]) -> list[bytes | None]:
        items = list(records)
        outcome = self.run_batch(items)
        if not outcome.complete:
            why = (
                f"timed out after {self.timeout}s" if outcome.timed_out
                else f"signal {outcome.signal_num}" if outcome.signal_num is not None
                else f"exit {outcome.exit_code}" if outcome.exit_code not in (None, 0)
                else "truncated or malformed C2R2 response stream"
            )
            err_tail = outcome.stderr.decode("utf-8", "replace").strip()[:1000]
            raise C2R2Failure(
                f"{self.name} probe stream failure ({why}; committed_record_count="
                f"{outcome.committed_record_count}/{len(items)}, unknown_failing_index=True)"
                + (f"\n{err_tail}" if err_tail else ""),
                outcome=outcome, fail_index=None, unknown_failing_index=True,
                committed_record_count=outcome.committed_record_count,
            )
        results: list[bytes | None] = []
        for rec in outcome.responses:
            tag = rec["tag"]
            if tag == TAG_OK:
                results.append(rec["payload"])
            elif tag == TAG_REJECTED:
                results.append(None)
            else:
                detail = rec.get("message") or str(rec.get("header", ""))
                raise C2R2Failure(
                    f"{self.name} probe returned {rec['kind']} (tag={tag}) at record {rec['index']}: {detail}",
                    outcome=outcome, fail_index=rec["index"], unknown_failing_index=False,
                    committed_record_count=outcome.committed_record_count,
                )
        return results


# ============================================================================
# Honest Classification, k-Consistent Bisection, Bounded ddmin & Bundles (§5.2)
# ============================================================================

@dataclass
class EvalResult:
    failed: bool
    signature: dict[str, Any] | None
    fail_index: int | None
    unknown_failing_index: bool
    actual_outcome: ProbeOutcome
    expected_responses: list[dict[str, Any]] | None


@dataclass
class BisectionResult:
    bundle_dir: Path
    manifest: dict[str, Any]
    k: int | None
    final_items: list[tuple[int, int, bytes]]


def classify_batch_comparison(
    items: Sequence[tuple[int, int, bytes]],
    actual_outcome: ProbeOutcome,
    expected_responses: Sequence[dict[str, Any]] | None = None,
) -> EvalResult:
    """Classify a Blood probe outcome against optional expected C2R2 responses."""
    exp_list = list(expected_responses) if expected_responses is not None else None
    if not actual_outcome.complete:
        act_kind = (
            "timeout" if actual_outcome.timed_out
            else "signal" if actual_outcome.signal_num is not None
            else "exit_nonzero" if actual_outcome.exit_code not in (None, 0)
            else "truncated_stream"
        )
        sig = make_signature(
            phase="stream", original_op=None,
            expected={"kind": "ok", "tag": TAG_OK, "payload_sha256": None, "exit_code": 0, "signal": None},
            actual={
                "kind": act_kind, "tag": None,
                "payload_sha256": sha256_bytes(actual_outcome.raw_stdout),
                "stderr_sha256": sha256_bytes(actual_outcome.stderr),
                "exit_code": actual_outcome.exit_code, "signal": actual_outcome.signal_num,
            },
        )
        return EvalResult(True, sig, None, True, actual_outcome, exp_list)

    if exp_list is not None:
        if len(exp_list) != len(actual_outcome.responses):
            raise Problem(f"expected/actual C2R2 count mismatch: {len(exp_list)} vs {len(actual_outcome.responses)}")
        for i, (exp_rec, act_rec) in enumerate(zip(exp_list, actual_outcome.responses)):
            if act_rec["tag"] != exp_rec["tag"] or act_rec["payload"] != exp_rec["payload"]:
                op, arg, _ = items[i]
                phase = "classify" if act_rec["tag"] in (TAG_GUEST_FAULT, TAG_GUEST_EXCEPTION, TAG_HOST_ERROR) else "compare"
                sig = make_signature(
                    phase=phase, original_op={"op": op, "arg": arg},
                    expected=build_expected_from_response(exp_rec),
                    actual=build_actual_from_response(
                        act_rec, stderr=actual_outcome.stderr,
                        exit_code=actual_outcome.exit_code or 0, sig_num=actual_outcome.signal_num,
                    ),
                )
                return EvalResult(True, sig, i, False, actual_outcome, exp_list)
        return EvalResult(False, None, None, False, actual_outcome, exp_list)

    for i, act_rec in enumerate(actual_outcome.responses):
        if act_rec["tag"] in (TAG_GUEST_FAULT, TAG_GUEST_EXCEPTION, TAG_HOST_ERROR):
            op, arg, _ = items[i]
            sig = make_signature(
                phase="classify", original_op={"op": op, "arg": arg},
                expected={"kind": "ok", "tag": TAG_OK, "payload_sha256": None, "exit_code": 0, "signal": None},
                actual=build_actual_from_response(
                    act_rec, stderr=actual_outcome.stderr,
                    exit_code=actual_outcome.exit_code or 0, sig_num=actual_outcome.signal_num,
                ),
            )
            return EvalResult(True, sig, i, False, actual_outcome, None)
    return EvalResult(False, None, None, False, actual_outcome, None)


def _validate_rel_bundle_file(name: str) -> PurePosixPath:
    if not isinstance(name, str) or not name or "\0" in name or "\\" in name or name.startswith("/") or name.endswith("/"):
        raise Problem(f"unsafe bundle filename {name!r}")
    rel = PurePosixPath(name)
    if rel.is_absolute() or not rel.parts or any(p in ("", ".", "..") for p in rel.parts) or rel.as_posix() != name:
        raise Problem(f"unsafe bundle filename {name!r}")
    return rel


def write_failure_bundle(bundle_dir: Path, *, manifest_fields: Mapping[str, Any], files: Mapping[str, bytes]) -> Path:
    """Create an owner-only (0700 dirs, 0600 files) c2blood-failure-bundle-v1 without overwriting."""
    if bundle_dir.exists() or bundle_dir.is_symlink():
        raise Problem(f"refusing to overwrite existing failure bundle {bundle_dir}")
    bundle_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(bundle_dir.parent, 0o700)
    bundle_dir.mkdir(mode=0o700, exist_ok=False)
    os.chmod(bundle_dir, 0o700)

    digests: dict[str, str] = {}
    for rel_name, content in sorted(files.items()):
        rel = _validate_rel_bundle_file(rel_name)
        if rel.as_posix() == "manifest.json":
            raise Problem("files must not include manifest.json")
        dest = bundle_dir.joinpath(*rel.parts)
        if dest.parent != bundle_dir:
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(dest.parent, 0o700)
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(content)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        os.chmod(dest, 0o600)
        digests[rel.as_posix()] = sha256_bytes(content)

    manifest = dict(manifest_fields, schema=BUNDLE_SCHEMA, files=digests)
    mbytes = (json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    mpath = bundle_dir / "manifest.json"
    fd = os.open(mpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(mbytes)
    os.chmod(mpath, 0o600)
    return bundle_dir


def _allocate_bundle_dir(failures_root: Path, group: str, seed_tag: str) -> tuple[Path, str]:
    safe_group, base_id = _sanitize_id(group, "failure"), _sanitize_id(seed_tag, "case")
    group_dir = failures_root / safe_group
    group_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(group_dir, 0o700)
    for n in range(10000):
        cand_id = base_id if n == 0 else f"{base_id}-{n}"
        cand = group_dir / cand_id
        if not cand.exists() and not cand.is_symlink():
            return cand, cand_id
    raise Problem(f"exhausted unique failure bundle IDs under {group_dir}")


def _records_jsonl(items: Sequence[tuple[int, int, bytes]]) -> bytes:
    lines = [
        canonical_json({"index": i, "op": op, "arg": arg, "dlen": len(d), "data_sha256": sha256_bytes(d)})
        for i, (op, arg, d) in enumerate(items)
    ]
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def _default_recipe_hashes() -> tuple[str, str | None]:
    rfile = os.getenv("C2BLOOD_RECIPE_FILE", "").strip()
    rsha, osha = sha256_bytes(b"unknown"), None
    if rfile and Path(rfile).is_file():
        rsha = sha(Path(rfile))
        oj = Path(rfile).parent / "oracle.json"
        if oj.is_file() and not oj.is_symlink():
            osha = sha(oj)
    return rsha, osha


def _split_chunks(seq: Sequence[int], n: int) -> list[list[int]]:
    n = max(1, min(n, len(seq)))
    base, rem = divmod(len(seq), n)
    out, pos = [], 0
    for i in range(n):
        sz = base + (1 if i < rem else 0)
        out.append(list(seq[pos : pos + sz]))
        pos += sz
    return out


def bisect_failure(
    group: str,
    items: Sequence[tuple[int, int, bytes]],
    initial: EvalResult,
    evaluate: Callable[[Sequence[tuple[int, int, bytes]]], EvalResult],
    *,
    package: str | None = None,
    opt: int = 3,
    recipe_sha256: str | None = None,
    oracle_json_sha256: str | None = None,
    repro_meta: Mapping[str, Any] | None = None,
    extra_files: Mapping[str, bytes] | None = None,
    failures_root: Path | None = None,
    bundle_id_hint: str | None = None,
    c2blood_version: str = "0.2.0",
    blood_version: str = "0.0.28",
) -> BisectionResult:
    """Execute §5.2 5-step bisection protocol (determinism, prefix k, single-record, ddmin, bundle)."""
    if not initial.failed or initial.signature is None:
        raise Problem("bisect_failure called on a non-failing EvalResult")
    full_items = list(items)
    if not full_items:
        raise Problem("bisect_failure requires a nonempty request batch")

    target_sig = initial.signature
    n_prefix = initial.fail_index + 1 if (not initial.unknown_failing_index and initial.fail_index is not None) else len(full_items)
    failing_prefix = full_items[:n_prefix]

    def matches(res: EvalResult) -> bool:
        return res.failed and signatures_equal(res.signature, target_sig)

    # Step 1: Determinism check (3 fresh replays of items[0..N]).
    det_trials, deterministic, best_eval = 3, True, initial
    for _ in range(det_trials):
        probe_res = evaluate(failing_prefix)
        if not matches(probe_res):
            deterministic = False
            break
        best_eval = probe_res

    trials, k_val = 0, None
    single_record = minimized = minimal = verified = False
    final_items, artifact_name = list(full_items), "batch.bin"

    if deterministic:
        # Step 2: Prefix binary search for smallest k (1 <= k <= N).
        lo, hi = 1, n_prefix
        while lo < hi:
            mid = (lo + hi) // 2
            trials += 1
            cand_res = evaluate(full_items[:mid])
            if matches(cand_res):
                hi, best_eval = mid, cand_res
            else:
                lo = mid + 1
        k_val = hi
        trigger = full_items[k_val - 1]

        # Step 3: Single-record check [items[k - 1]].
        if k_val == 1:
            single_record = minimized = minimal = True
            final_items, artifact_name = [trigger], "case.bin"
        else:
            trials += 1
            single_res = evaluate([trigger])
            if matches(single_res):
                best_eval = single_res
                single_record = minimized = minimal = True
                final_items, artifact_name = [trigger], "case.bin"
            else:
                # Step 4: Bounded stateful ddmin (<= 200 trials) over items[0..k - 1], fixing items[k - 1].
                cur_indices = list(range(k_val - 1))
                tested: set[tuple[int, ...]] = {tuple(cur_indices), ()}
                ddmin_trials, gran = 0, 2
                while cur_indices and ddmin_trials < MAX_DDMIN_TRIALS:
                    chunks, reduced = _split_chunks(cur_indices, gran), False
                    for chunk in chunks:
                        if ddmin_trials >= MAX_DDMIN_TRIALS:
                            break
                        key = tuple(chunk)
                        if key in tested:
                            continue
                        tested.add(key)
                        ddmin_trials += 1
                        trials += 1
                        cand_res = evaluate([full_items[idx] for idx in chunk] + [trigger])
                        if matches(cand_res):
                            cur_indices, best_eval, gran, reduced = list(chunk), cand_res, 2, True
                            break
                    if reduced:
                        continue
                    for ci in range(len(chunks)):
                        if ddmin_trials >= MAX_DDMIN_TRIALS:
                            break
                        comp = [idx for j, ch in enumerate(chunks) if j != ci for idx in ch]
                        key = tuple(comp)
                        if not comp or key in tested:
                            continue
                        tested.add(key)
                        ddmin_trials += 1
                        trials += 1
                        cand_res = evaluate([full_items[idx] for idx in comp] + [trigger])
                        if matches(cand_res):
                            cur_indices, best_eval, gran, reduced = comp, cand_res, max(gran - 1, 2), True
                            break
                    if not reduced:
                        if gran < len(cur_indices):
                            gran = min(len(cur_indices), gran * 2)
                        else:
                            break
                final_items = [full_items[idx] for idx in cur_indices] + [trigger]
                single_record, minimized, minimal, artifact_name = False, (len(final_items) < k_val), False, "prefix.bin"

        # Step 5: Fresh-process verification of final artifact.
        trials += 1
        verify_res = evaluate(final_items)
        if matches(verify_res):
            verified, best_eval = True, verify_res

    batch_bin, prefix_bin = encode_c2r2_requests(full_items), encode_c2r2_requests(final_items)
    files: dict[str, bytes] = {
        "batch.bin": batch_bin, "prefix.bin": prefix_bin,
        "records.jsonl": _records_jsonl(full_items),
        "stdout.partial.bin": initial.actual_outcome.raw_stdout,
        "stderr.txt": best_eval.actual_outcome.stderr,
    }
    if single_record:
        files["case.bin"] = prefix_bin
    if best_eval.expected_responses is not None and len(best_eval.expected_responses) == len(final_items):
        files["native_expected.bin"] = encode_c2r2_responses(best_eval.expected_responses)
    elif not deterministic and initial.expected_responses is not None and len(initial.expected_responses) == len(full_items):
        files["native_expected.bin"] = encode_c2r2_responses(initial.expected_responses)
    if repro_meta is not None:
        meta_obj = dict(repro_meta)
        if k_val is not None:
            meta_obj.setdefault("bisected_k", k_val)
        files["repro.json"] = (json.dumps(meta_obj, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    if extra_files:
        files.update(extra_files)

    default_rsha, default_osha = _default_recipe_hashes()
    pkg_name = _sanitize_id(package or os.getenv("C2BLOOD_ORACLE_PACKAGE", "") or group, "pkg")
    safe_group = _sanitize_id(group, "failure")
    root_dir = failures_root if failures_root is not None else (BUILD / "failures")
    sig_short = sha256_bytes(canonical_json(target_sig).encode("utf-8"))[:12]
    bundle_dir, bid = _allocate_bundle_dir(root_dir, safe_group, bundle_id_hint or f"{pkg_name}-{sig_short}")

    manifest_fields: dict[str, Any] = {
        "id": bid, "group": safe_group,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool": {"c2blood_version": c2blood_version, "blood_version": blood_version,
                 "host": f"{sys.platform}-{platform.machine()}", "opt": int(opt)},
        "target": {"package": pkg_name, "recipe_sha256": recipe_sha256 or default_rsha,
                   "oracle_json_sha256": oracle_json_sha256 if oracle_json_sha256 is not None else default_osha},
        "batch": {
            "record_count": len(full_items),
            "committed_record_count": min(max(0, initial.actual_outcome.committed_record_count), len(full_items)),
            "sha256": sha256_bytes(batch_bin),
        },
        "failure": {
            "index": None if initial.unknown_failing_index else initial.fail_index,
            "unknown_failing_index": bool(initial.unknown_failing_index),
            "signature": target_sig,
        },
        "bisection": {
            "deterministic": deterministic, "determinism_trials": det_trials,
            "prefix_len": len(final_items), "single_record": single_record,
            "minimized": minimized, "minimal": minimal, "trials": trials,
            "verified": verified, "artifact": artifact_name,
        },
    }
    write_failure_bundle(bundle_dir, manifest_fields=manifest_fields, files=files)
    return BisectionResult(
        bundle_dir=bundle_dir,
        manifest=json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8")),
        k=k_val, final_items=final_items,
    )


def _require_native_ok(group: str, out: ProbeOutcome) -> ProbeOutcome:
    if not out.complete:
        raise _classify_native_failure(group, out)
    for rec in out.responses:
        if rec["tag"] not in (TAG_OK, TAG_REJECTED):
            raise NativeReferenceFailure(
                f"native_reference_failure ({group}): record {rec['index']} returned {rec['kind']}", outcome=out,
            )
    return out


def compare_c2r2_batches(
    group: str, records: Iterable[tuple[int, int, bytes]], *,
    native_runner: Callable[[Sequence[tuple[int, int, bytes]]], ProbeOutcome],
    blood_runner: Callable[[Sequence[tuple[int, int, bytes]]], ProbeOutcome],
    package: str | None = None, opt: int = 3,
    recipe_sha256: str | None = None, oracle_json_sha256: str | None = None,
    repro_meta: Mapping[str, Any] | None = None, extra_files: Mapping[str, bytes] | None = None,
    failures_root: Path | None = None,
) -> tuple[ProbeOutcome, ProbeOutcome]:
    """Compare native vs Blood C2R2 probes; bisect and bundle on divergence."""
    items = list(records)

    def evaluate(cand: Sequence[tuple[int, int, bytes]]) -> EvalResult:
        nat_out = _require_native_ok(group, native_runner(cand))
        return classify_batch_comparison(cand, blood_runner(cand), nat_out.responses)

    nat_initial = _require_native_ok(group, native_runner(items))
    blood_initial = blood_runner(items)
    ev = classify_batch_comparison(items, blood_initial, nat_initial.responses)
    if not ev.failed:
        return nat_initial, blood_initial
    bis = bisect_failure(
        group, items, ev, evaluate, package=package, opt=opt,
        recipe_sha256=recipe_sha256, oracle_json_sha256=oracle_json_sha256,
        repro_meta=repro_meta, extra_files=extra_files, failures_root=failures_root,
    )
    raise C2R2Failure(
        f"{group} C2R2 divergence (phase={ev.signature['phase']}, "
        f"index={'unknown' if ev.unknown_failing_index else ev.fail_index}), bundle saved in {bis.bundle_dir}",
        outcome=blood_initial, signature=ev.signature, fail_index=ev.fail_index,
        unknown_failing_index=ev.unknown_failing_index,
        committed_record_count=blood_initial.committed_record_count, bundle_dir=bis.bundle_dir,
    )


def compare(group, seed, given, expected, actual):
    """Compare two values and save an owner-only non-overwriting failure snapshot on mismatch."""
    if expected == actual:
        return
    dest, _ = _allocate_bundle_dir(BUILD / "failures", str(group), f"{group}-{seed}")
    dest.mkdir(mode=0o700, exist_ok=False)
    os.chmod(dest, 0o700)
    for k, v in (("input", given), ("expected", expected), ("actual", actual)):
        fpath = dest / k
        fd = os.open(fpath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(v if isinstance(v, bytes) else repr(v).encode("utf-8"))
        os.chmod(fpath, 0o600)
    raise Problem(f"{group} mismatch at seed {seed}, saved in {dest}")


# ============================================================================
# Live Replay Hook for tools/repro.py (§5.2)
# ============================================================================

def replay_c2r2_bundle(
    bundle_dir: Path, manifest: Mapping[str, Any], repro_meta: Mapping[str, Any],
    artifact_bytes: bytes, workdir: Path,
) -> ProbeOutcome | None:
    """Rebuild/execute a C2R2 probe in a fresh workdir for tools/repro.py --replay."""
    mode = repro_meta.get("mode") or ("blood_driver" if "driver_name" in repro_meta else None)
    expected_count = len(decode_c2r2_requests(artifact_bytes))
    if mode == "blood_driver":
        driver_name = repro_meta.get("driver_name")
        if not isinstance(driver_name, str) or not driver_name:
            return None
        drv = Driver(
            driver_name, package=repro_meta.get("package"),
            opt=int(repro_meta.get("opt", manifest.get("tool", {}).get("opt", 3))),
            harness_dir=repro_meta.get("harness_dir"), harness_main=repro_meta.get("harness_main"),
            caps=repro_meta.get("caps"), dep_caps=repro_meta.get("dep_caps"),
            work_dir=workdir / "verify_rebuild",
        )
        return run_c2r2_probe([str(drv.binary)], artifact_bytes, cwd=workdir, expected_count=expected_count)
    if mode == "native_c_source":
        src_rel = _validate_rel_bundle_file(str(repro_meta.get("source_file", "")))
        src_path = bundle_dir.joinpath(*src_rel.parts)
        if src_path.is_symlink() or not src_path.is_file():
            raise Problem(f"missing or unsafe native_c_source {src_rel.as_posix()}")
        (workdir / "c2r2_native.h").write_text(C2R2_NATIVE_C_HEADER, encoding="utf-8")
        exe = workdir / "replayed_native_probe"
        use_san = bool(repro_meta.get("ubsan", False))
        cc_flags = probe_sanitizer_flags()[0] if use_san else ["-O2"]
        extra_flags = [str(f) for f in repro_meta.get("flags", [])]
        run(["clang", "-std=c11", *cc_flags, f"-I{workdir}", *extra_flags, str(src_path), "-o", str(exe)], cwd=workdir)
        return run_c2r2_probe([str(exe)], artifact_bytes, cwd=workdir,
                              env=sanitizer_env(use_san), expected_count=expected_count)
    if mode == "native_probe":
        cmd = repro_meta.get("probe_cmd")
        if isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd):
            return run_c2r2_probe(cmd, artifact_bytes, cwd=workdir, expected_count=expected_count)
    return None


# ============================================================================
# Standalone Self-Test Suite (python3 -B tools/harness.py --self-test)
# ============================================================================

_SELFTEST_PROBE_C = r'''#include "c2r2_native.h"
#include <unistd.h>
typedef struct { int armed; uint32_t key; int corrupt_mode; } DemoState;
static void handle(C2R2Out *out, uint32_t idx, uint32_t op, uint32_t arg,
                   const uint8_t *data, uint32_t dlen, void *ud) {
    DemoState *st = (DemoState *)ud;
    if (op == 0) { c2r2_reply_ok(out, idx, data, dlen); }
    else if (op == 1) { c2r2_reply_rejected(out, idx, data, dlen); }
    else if (op == 2) {
        C2R2FaultHeader h = {9, arg ? arg : 0x00810004u, 0x00010200u, 0x00820000ULL, 0, 0, 0, 0};
        c2r2_reply_guest_fault(out, idx, &h);
    } else if (op == 3) {
        C2R2FaultHeader h = {0, 0, 0x00010000u, 0x00810000ULL, C2R2_EXIT_GROUP, arg, 0, 0};
        c2r2_reply_guest_exception(out, idx, &h, "guest_exit");
    } else if (op == 4) { c2r2_reply_host_error(out, idx, "custom_host_error"); }
    else if (op == 5) {
        uint8_t *buf = (uint8_t *)malloc(arg ? arg : 1);
        for (uint32_t i = 0; i < arg; i++) buf[i] = (uint8_t)((i * 31u + idx) & 0xffu);
        c2r2_reply_ok(out, idx, buf, arg); free(buf);
    } else if (op == 6) {
        uint8_t chunk[4096]; memset(chunk, 'E', sizeof(chunk)); uint32_t rem = arg;
        while (rem > 0) { uint32_t n = rem > 4096 ? 4096 : rem; (void)fwrite(chunk, 1, n, stderr); rem -= n; }
        fflush(stderr); c2r2_reply_ok(out, idx, "stderr_ok", 9);
    } else if (op == 7) { fputs("intentional_abort\n", stderr); fflush(stderr); abort(); }
    else if (op == 8) { sleep(60); c2r2_reply_ok(out, idx, NULL, 0); }
    else if (op == 10) { st->armed = 1; c2r2_reply_ok(out, idx, "armed", 5); }
    else if (op == 11) { st->key = arg; c2r2_reply_ok(out, idx, "keyed", 5); }
    else if (op == 12) {
        if (st->corrupt_mode && st->armed && st->key == 77u) c2r2_reply_ok(out, idx, "WRONG_STATEFUL", 14);
        else c2r2_reply_ok(out, idx, "GOOD_STATEFUL", 13);
    } else { c2r2_reply_ok(out, idx, "noop", 4); }
}
int main(void) {
    DemoState st = {0, 0,
#ifdef DEMO_CORRUPT
        1
#else
        0
#endif
    };
    return c2r2_run(handle, &st, 1, NULL);
}
'''

_SELFTEST_UBSAN_C = r'''#include "c2r2_native.h"
#include <limits.h>
static void handle(C2R2Out *out, uint32_t idx, uint32_t op, uint32_t arg,
                   const uint8_t *data, uint32_t dlen, void *ud) {
    (void)data; (void)dlen; (void)ud;
    if (op == 1) {
        volatile int x = INT_MAX, y = (int)arg + 1;
        int z = x + y;
        uint8_t b[4]; c2r2_put_u32_le(b, (uint32_t)z); c2r2_reply_ok(out, idx, b, 4);
        return;
    }
    c2r2_reply_ok(out, idx, "ok", 2);
}
int main(void) { return c2r2_run(handle, NULL, 1, NULL); }
'''


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _check_bundle_permissions(bundle_dir: Path) -> None:
    _assert(stat.S_IMODE(bundle_dir.stat().st_mode) == 0o700, f"dir mode not 0700: {bundle_dir}")
    for entry in bundle_dir.rglob("*"):
        want = 0o700 if entry.is_dir() else 0o600
        _assert(stat.S_IMODE(entry.stat().st_mode) == want, f"bad mode on {entry}")


def _run_repro_cli(args: Sequence[str], cwd: Path) -> str:
    repro_script = Path(__file__).resolve().parent / "repro.py"
    _assert(repro_script.is_file(), f"missing {repro_script}")
    p = subprocess.run([sys.executable, "-B", str(repro_script), *args],
                       cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    out, err = p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    _assert(p.returncode == 0, f"repro.py {' '.join(args)} failed (rc={p.returncode}): {out}\n{err}")
    return out.strip()


def self_test() -> int:
    """Standalone self-test exercising C2R2, sanitizers, bisection, ddmin, and repro.py."""
    checks = 0
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="c2r2-selftest-") as tmp:
        root, failures_root = Path(tmp), Path(tmp) / "failures"
        (root / "c2r2_native.h").write_text(C2R2_NATIVE_C_HEADER, encoding="utf-8")
        probe_src = root / "demo_probe.c"
        probe_src.write_text(_SELFTEST_PROBE_C, encoding="utf-8")
        ref_exe, bug_exe = root / "demo_ref", root / "demo_bug"
        run(["clang", "-std=c11", "-O2", f"-I{root}", str(probe_src), "-o", str(ref_exe)], cwd=root)
        run(["clang", "-std=c11", "-O2", "-DDEMO_CORRUPT=1", f"-I{root}", str(probe_src), "-o", str(bug_exe)], cwd=root)

        # 1. All 5 C2R2 tags + 36B header + guest_exit + state_terminal + malformed exit
        out1 = run_c2r2_probe(
            [str(ref_exe)],
            encode_c2r2_requests([(0, 0, b"hello"), (1, 0, b"nope"), (4, 0, b""), (2, 0x00810004, b""), (0, 0, b"dead")]),
            cwd=root, expected_count=5,
        )
        _assert(out1.complete and out1.exit_code == 0 and out1.committed_record_count == 5, f"tag framing failed: {out1}")
        _assert(out1.responses[0]["tag"] == TAG_OK and out1.responses[0]["payload"] == b"hello", "Ok mismatch")
        _assert(out1.responses[1]["tag"] == TAG_REJECTED and out1.responses[1]["payload"] == b"nope", "Rejected mismatch")
        _assert(out1.responses[2]["tag"] == TAG_HOST_ERROR and out1.responses[2]["message"] == "custom_host_error", "HostError")
        _assert(out1.responses[3]["tag"] == TAG_GUEST_FAULT and len(out1.responses[3]["payload"]) == 36
                and out1.responses[3]["header"]["fault_code"] == 9
                and out1.responses[3]["header"]["fault_addr"] == 0x00810004, "GuestFault")
        _assert(out1.responses[4]["tag"] == TAG_HOST_ERROR and out1.responses[4]["message"] == "state_terminal", "terminal")
        checks += 1

        out_exit = run_c2r2_probe([str(ref_exe)], encode_c2r2_requests([(3, 42, b""), (0, 0, b"dead")]), cwd=root, expected_count=2)
        _assert(out_exit.complete and out_exit.responses[0]["tag"] == TAG_GUEST_EXCEPTION
                and out_exit.responses[0]["header"]["fault_code"] == 0
                and out_exit.responses[0]["header"]["exc_group"] == EXIT_GROUP
                and out_exit.responses[0]["header"]["exc_code"] == 42
                and out_exit.responses[0]["message"] == "guest_exit"
                and out_exit.responses[1]["tag"] == TAG_HOST_ERROR
                and out_exit.responses[1]["message"] == "state_terminal", "GuestException")
        checks += 1

        out_bad = run_c2r2_probe([str(ref_exe)], b"BAD!\x00\x00\x00\x00", cwd=root)
        _assert(not out_bad.complete and out_bad.exit_code == 2, "malformed request not rejected")
        checks += 1

        # 2. 64 KiB flush, large concurrent streaming, and 1 MiB stderr cap
        big_in = bytes(i % 251 for i in range(150_000))
        out_big = run_c2r2_probe(
            [str(ref_exe)],
            encode_c2r2_requests([(0, 0, big_in), (5, 80_000, b""), (5, 80_000, b""), (6, C2R2_STDERR_CAP + 32768, b"")]),
            cwd=root, expected_count=4,
        )
        _assert(out_big.complete and out_big.responses[0]["payload"] == big_in
                and len(out_big.responses[1]["payload"]) == 80_000
                and len(out_big.responses[2]["payload"]) == 80_000
                and out_big.responses[3]["payload"] == b"stderr_ok"
                and len(out_big.stderr) == C2R2_STDERR_CAP and out_big.stderr_truncated, "large stream / stderr cap")
        checks += 1

        # 3. Honest buffered-stream crash & timeout (unknown_failing_index = True + committed_record_count)
        crash_batch = [(5, 70_000, b""), (0, 0, b"buffered"), (7, 0, b""), (0, 0, b"never")]
        out_crash = run_c2r2_probe([str(ref_exe)], encode_c2r2_requests(crash_batch), cwd=root, expected_count=4)
        _assert(not out_crash.complete and out_crash.signal_num == signal.SIGABRT and out_crash.committed_record_count == 1, "crash")
        ev_crash = classify_batch_comparison(crash_batch, out_crash)
        _assert(ev_crash.failed and ev_crash.unknown_failing_index and ev_crash.fail_index is None, "unknown_failing_index")
        bis_crash = bisect_failure(
            "selftest_crash", crash_batch, ev_crash,
            lambda c: classify_batch_comparison(c, run_c2r2_probe([str(ref_exe)], encode_c2r2_requests(c), cwd=root, expected_count=len(c))),
            package="demo_crash", repro_meta={"mode": "native_c_source", "source_file": "demo_probe.c"},
            extra_files={"demo_probe.c": _SELFTEST_PROBE_C.encode("utf-8")}, failures_root=failures_root,
        )
        _assert(bis_crash.manifest["failure"]["unknown_failing_index"] is True
                and bis_crash.manifest["failure"]["index"] is None
                and bis_crash.manifest["batch"]["record_count"] == 4
                and bis_crash.manifest["batch"]["committed_record_count"] == 1, "crash manifest")
        _check_bundle_permissions(bis_crash.bundle_dir)
        _assert("REPRO PASS" in _run_repro_cli(["--verify-only", str(bis_crash.bundle_dir)], root), "crash verify")
        checks += 1

        t0 = time.monotonic()
        out_to = run_c2r2_probe([str(ref_exe)], encode_c2r2_requests([(8, 0, b"")]), cwd=root, timeout=0.4, expected_count=1)
        _assert(not out_to.complete and out_to.timed_out and (time.monotonic() - t0) < 5.0, "timeout")
        _assert(classify_batch_comparison([(8, 0, b"")], out_to).unknown_failing_index, "timeout unknown_failing_index")
        checks += 1

        # 4. Isolated native UBSan/ASan trap -> native_reference_failure
        _, san_mode = probe_sanitizer_flags()
        _assert(san_mode != "none", "host clang sanitizer probe returned none")
        with NativeC2R2Driver("selftest_ubsan", _SELFTEST_UBSAN_C, ubsan=True) as ub_drv:
            _assert(ub_drv([(0, 0, b"")]) == [b"ok"], "safe op failed")
            caught = False
            try:
                ub_drv([(1, 1, b"")])
            except NativeReferenceFailure as exc:
                caught = exc.classification == "native_reference_failure"
            _assert(caught, "UBSan trap not classified as native_reference_failure")
        checks += 1

        # 5a. Single-record GuestFault bisection -> k=7, case.bin, verified via repro.py --verify-only & --replay
        single_batch = [(0, 0, f"r{i}".encode()) for i in range(6)] + [(2, 0x00810004, b"trig")] + [(0, 0, f"r{i}".encode()) for i in range(7, 10)]

        def eval_single(cand: Sequence[tuple[int, int, bytes]]) -> EvalResult:
            exp = [{"tag": TAG_OK, "payload": d} for _, _, d in cand]
            return classify_batch_comparison(cand, run_c2r2_probe([str(ref_exe)], encode_c2r2_requests(cand), cwd=root, expected_count=len(cand)), exp)

        bis_single = bisect_failure(
            "selftest_single", single_batch, eval_single(single_batch), eval_single, package="demo_single",
            repro_meta={"mode": "native_c_source", "source_file": "demo_probe.c"},
            extra_files={"demo_probe.c": _SELFTEST_PROBE_C.encode("utf-8")}, failures_root=failures_root,
        )
        bm = bis_single.manifest["bisection"]
        _assert(bis_single.k == 7 and bm["deterministic"] and bm["single_record"] and bm["minimized"]
                and bm["minimal"] and bm["verified"] and bm["artifact"] == "case.bin" and bm["prefix_len"] == 1, f"single: {bm}")
        _check_bundle_permissions(bis_single.bundle_dir)
        _assert("FAULT_RO_WRITE" in _run_repro_cli(["--verify-only", str(bis_single.bundle_dir)], root), "single verify")
        _assert("status=reproduced" in _run_repro_cli(["--replay", str(bis_single.bundle_dir)], root), "single replay")
        checks += 2

        # 5b. Stateful ddmin with k-consistency -> k=9, reduces to exact 3 records [arm, key77, trig]
        stateful_batch = [
            (99, 0, b"n0"), (99, 1, b"n1"), (10, 0, b"arm"), (99, 2, b"n3"), (99, 3, b"n4"),
            (11, 77, b"key77"), (99, 4, b"n6"), (99, 5, b"n7"), (12, 0, b"trig"),
            (99, 6, b"tail9"), (99, 7, b"tail10"), (99, 8, b"tail11"),
        ]
        try:
            compare_c2r2_batches(
                "selftest_stateful", stateful_batch,
                native_runner=lambda c: run_c2r2_probe([str(ref_exe)], encode_c2r2_requests(c), cwd=root, expected_count=len(c)),
                blood_runner=lambda c: run_c2r2_probe([str(bug_exe)], encode_c2r2_requests(c), cwd=root, expected_count=len(c)),
                package="demo_stateful",
                repro_meta={"mode": "native_c_source", "source_file": "demo_probe.c", "flags": ["-DDEMO_CORRUPT=1"]},
                extra_files={"demo_probe.c": _SELFTEST_PROBE_C.encode("utf-8")}, failures_root=failures_root,
            )
            raise AssertionError("stateful divergence missed")
        except C2R2Failure as exc:
            bdir = exc.bundle_dir
            _assert(bdir is not None, "missing bundle_dir")
            m_st = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
            bm_st = m_st["bisection"]
            _assert(m_st["batch"]["record_count"] == 12 and m_st["failure"]["index"] == 8
                    and bm_st["deterministic"] and not bm_st["single_record"] and bm_st["minimized"]
                    and not bm_st["minimal"] and bm_st["verified"] and bm_st["artifact"] == "prefix.bin"
                    and bm_st["prefix_len"] == 3 and bm_st["trials"] <= MAX_DDMIN_TRIALS + 20, f"stateful: {bm_st}")
            _assert(decode_c2r2_requests((bdir / "prefix.bin").read_bytes())
                    == [(10, 0, b"arm"), (11, 77, b"key77"), (12, 0, b"trig")], "wrong ddmin subset")
            _check_bundle_permissions(bdir)
            _assert("REPRO PASS" in _run_repro_cli(["--verify-only", str(bdir)], root), "stateful verify")
            _assert("status=reproduced" in _run_repro_cli(["--replay", str(bdir)], root), "stateful replay")
        checks += 2

        # 5c. Non-deterministic failure stops cleanly + 5d. no-overwrite guard
        flaky_calls = {"n": 0}
        flaky_batch = [(0, 0, b"a"), (0, 0, b"b")]
        exp_flaky = [{"tag": TAG_OK, "payload": b"a"}, {"tag": TAG_OK, "payload": b"DIFF"}]
        ev_flaky = classify_batch_comparison(
            flaky_batch, run_c2r2_probe([str(ref_exe)], encode_c2r2_requests(flaky_batch), cwd=root, expected_count=2), exp_flaky
        )

        def eval_flaky(cand: Sequence[tuple[int, int, bytes]]) -> EvalResult:
            flaky_calls["n"] += 1
            act = run_c2r2_probe([str(ref_exe)], encode_c2r2_requests(cand), cwd=root, expected_count=len(cand))
            exp = [{"tag": TAG_OK, "payload": d} for _, _, d in cand] if flaky_calls["n"] >= 2 else exp_flaky[: len(cand)]
            return classify_batch_comparison(cand, act, exp)

        bis_flaky = bisect_failure("selftest_flaky", flaky_batch, ev_flaky, eval_flaky, package="demo_flaky", failures_root=failures_root)
        bm_fl = bis_flaky.manifest["bisection"]
        _assert(not bm_fl["deterministic"] and not bm_fl["minimized"] and not bm_fl["minimal"]
                and not bm_fl["verified"] and flaky_calls["n"] == 2, f"flaky: {bm_fl}")
        _check_bundle_permissions(bis_flaky.bundle_dir)
        _assert("REPRO PASS" in _run_repro_cli(["--verify-only", str(bis_flaky.bundle_dir)], root), "flaky verify")
        checks += 1

        overwrote = False
        try:
            write_failure_bundle(bis_flaky.bundle_dir, manifest_fields={}, files={})
            overwrote = True
        except Problem:
            pass
        _assert(not overwrote, "write_failure_bundle allowed overwrite")
        checks += 1

        # 6. §2.4 host long double probe check
        ld_flags = probe_host_long_double_flags()
        _assert(ld_flags is not None and "-ffp-contract=off" in ld_flags, f"long double probe failed: {ld_flags}")
        checks += 1

    return checks


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="C2R2 verification harness and self-test suite.")
    ap.add_argument("--self-test", action="store_true", help="Run standalone C2R2, ASan/UBSan, bisection/ddmin, and repro.py self-tests")
    args = ap.parse_args(argv)
    if args.self_test:
        print(f"PASS harness self-test ({self_test()} checks)")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

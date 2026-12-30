"""Native SQLite differential, disk-VFS, and official sqllogictest oracle for catalog/packages/sqlite{,_fs}."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import random
import re
import selectors
import shutil
import sqlite3
import statistics
import struct
import subprocess
import sys
import tarfile
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import BUILD, ENV, PACKAGES, ROOT, NativeReferenceFailure, Problem, run
from harness import (
    C2R2_CHUNK_BYTES,
    C2R2_MAGIC,
    C2R2_STDERR_CAP,
    TAG_OK,
    decode_c2r2_responses,
    encode_c2r2_requests,
    probe_sanitizer_flags,
    sanitizer_env as _harness_sanitizer_env,
    terminate_process_group,
    ubsan_enabled,
)
from inputs import Recipe, require

DEFAULT_SLT_PIN = "sqllogictest-742def296e9f18091a675bff78ee3b18b6e831df"


def sanitizer_env(ubsan: bool) -> dict[str, str] | None:
    return _harness_sanitizer_env(ubsan) if ubsan else None


def sqlite_defines(*, disk_native: bool = False) -> list[str]:
    defs = dict(Recipe("sqlite").data.get("defines", {}))
    if disk_native:
        # Use SQLite's built-in POSIX OS VFS for the native on-disk reference oracle.
        defs.pop("SQLITE_OS_OTHER", None)
        defs.pop("SQLITE_DISABLE_LFS", None)
    return [f"-D{k}={v}" for k, v in sorted(defs.items())]


SQLITE_DEFINES = sqlite_defines()

HASH_RE = re.compile(r"^(\d+)\s+values\s+hashing\s+to\s+([0-9a-fA-F]{32})$")

BLOOD_DRIVER = r'''namespace sqldiff

struct Rx {
    buf: std.bytes.Bytes,
    pos: u64,
}

priv fn Rx.read_exact(mut rx: Rx, n: u64) -> Option<Vec<u8>> needs { std.sys.Stdio } {
    while rx.buf.len() - rx.pos < n {
        if rx.pos > 0u64 && rx.pos == rx.buf.len() {
            rx.buf = std.bytes.Bytes.new()
            rx.pos = 0u64
        }
        let got = std.sys.Stdio.read_in(mut rx.buf) catch { std.sys.IoError { .. } => { return .None } }
        if got == 0u64 { return .None }
    }
    let out: Vec<u8> = []
    let v = rx.buf.view_of()
    for i in 0u64..n { out.push(v[rx.pos + i]) }
    rx.pos += n
    if rx.pos == rx.buf.len() && rx.pos > 65536u64 {
        rx.buf = std.bytes.Bytes.new()
        rx.pos = 0u64
    }
    .Some(out)
}

priv fn write_reply(idx: u32, rc: i32, payload: [u8]) needs { std.sys.Stdio } {
    let plen = 4u64 + payload.len()
    let frame = std.bytes.Bytes.with_capacity(20u64 + plen)
    frame.push_str("C2R2")
    frame.push_u32_le(1u32)
    frame.push_u32_le(idx)
    frame.push_byte(0u8)
    frame.push_byte(0u8)
    frame.push_byte(0u8)
    frame.push_byte(0u8)
    frame.push_u32_le(plen.to_u32())
    frame.push_u32_le(rc.to_u32())
    frame.push_bytes(payload)
    let _ = try std.sys.Stdio.write_out(frame.view_of())
}

priv fn encode_error(e: sqlite.Error) -> (i32, Vec<u8>) {
    match e {
        .Sql { code, message } => (code, std.bytes.of_str(message))
        .NoMemory => (7i32, b"out of memory".to_vec())
        .Closed => (-97i32, b"closed".to_vec())
        .TooLarge => (-96i32, b"too large".to_vec())
        .Runtime => (-98i32, b"runtime fault".to_vec())
    }
}

pub fn main() -> u8 needs { std.sys.Stdio } {
    let rx = Rx { buf: std.bytes.Bytes.new(), pos: 0u64 }
    let cur: Option<sqlite.Database> = .None
    let malformed = false
    while true {
        let .Some(sh) = rx.read_exact(8u64) else { break }
        if sh[0u64] != 0x43u8 || sh[1u64] != 0x32u8 || sh[2u64] != 0x52u8 || sh[3u64] != 0x32u8 {
            malformed = true
            break
        }
        let count = std.bytes.load_u32_le(sh.view_of(), 4u64)
        if count != 1u32 { malformed = true; break }
        let .Some(rh) = rx.read_exact(12u64) else { malformed = true; break }
        let idx = std.bytes.load_u32_le(rh.view_of(), 0u64)
        let plen = std.bytes.load_u32_le(rh.view_of(), 8u64)
        if idx != 0u32 || rh[4u64] != 0u8 || rh[5u64] != 0u8 || rh[6u64] != 0u8 || rh[7u64] != 0u8 || plen < 12u32 {
            malformed = true
            break
        }
        let .Some(rq) = rx.read_exact(12u64) else { malformed = true; break }
        let op = std.bytes.load_u32_le(rq.view_of(), 0u64)
        let len = std.bytes.load_u32_le(rq.view_of(), 8u64).to_u64()
        if 12u64 + len != plen.to_u64() { malformed = true; break }
        let body = if len > 0u64 {
            let .Some(b) = rx.read_exact(len) else { malformed = true; break }
            move b
        } else { [] }
        if op == 0u32 {
            match move cur {
                .Some(d) => { let _ = try d.close() }
                .None => {}
            }
            cur = .None
            let opened = if len == 8u64 {
                let cap = std.bytes.load_u64_le(body.view_of(), 0u64)
                try sqlite.Database.open_with_memory_limit(cap)
            } else {
                try sqlite.Database.open()
            }
            match opened {
                .Ok(d) => {
                    cur = .Some(move d)
                    write_reply(idx, 0i32, b"")
                }
                .Err(e) => {
                    let (code, msg) = encode_error(e)
                    write_reply(idx, code, msg.view_of())
                }
            }
        } else if op == 1u32 {
            let sql = std.text.from_utf8_lossy(body.view_of())
            match move cur {
                .Some(d) => {
                    let r = try d.exec(sql)
                    cur = .Some(move d)
                    match r {
                        .Ok(_) => write_reply(idx, 0i32, b"")
                        .Err(e) => {
                            let (code, msg) = encode_error(e)
                            write_reply(idx, code, msg.view_of())
                        }
                    }
                }
                .None => {
                    cur = .None
                    write_reply(idx, -97i32, b"no database")
                }
            }
        } else if op == 2u32 {
            let sql = std.text.from_utf8_lossy(body.view_of())
            match move cur {
                .Some(d) => {
                    let r = try d.query(sql)
                    cur = .Some(move d)
                    match r {
                        .Ok(res) => {
                            let out = std.bytes.Bytes.new()
                            out.push_u32_le(res.columns.len().to_u32())
                            for row in res.rows {
                                for val in row.values {
                                    match val {
                                        .Integer(v) => {
                                            out.push_byte(1u8)
                                            out.push_u64_le(v.to_u64())
                                        }
                                        .Real(v) => {
                                            out.push_byte(2u8)
                                            out.push_u64_le(std.f64.to_bits(v))
                                        }
                                        .Text(s) => {
                                            let bs = std.bytes.of_str(s)
                                            out.push_byte(3u8)
                                            out.push_u32_le(bs.len().to_u32())
                                            out.push_bytes(bs)
                                        }
                                        .Blob(bs) => {
                                            out.push_byte(4u8)
                                            out.push_u32_le(bs.len().to_u32())
                                            out.push_bytes(bs.view_of())
                                        }
                                        .Null => out.push_byte(5u8)
                                    }
                                }
                            }
                            write_reply(idx, 0i32, out.view_of())
                        }
                        .Err(e) => {
                            let (code, msg) = encode_error(e)
                            write_reply(idx, code, msg.view_of())
                        }
                    }
                }
                .None => {
                    cur = .None
                    write_reply(idx, -97i32, b"no database")
                }
            }
        } else if op == 3u32 {
            match move cur {
                .Some(d) => {
                    let r = try d.serialize()
                    cur = .Some(move d)
                    match r {
                        .Ok(bs) => write_reply(idx, 0i32, bs.view_of())
                        .Err(e) => {
                            let (code, msg) = encode_error(e)
                            write_reply(idx, code, msg.view_of())
                        }
                    }
                }
                .None => {
                    cur = .None
                    write_reply(idx, -97i32, b"no database")
                }
            }
        } else if op == 4u32 {
            match move cur {
                .Some(d) => { let _ = try d.close() }
                .None => {}
            }
            cur = .None
            let opened = try sqlite.Database.from_bytes(body.view_of())
            match opened {
                .Ok(d) => {
                    cur = .Some(move d)
                    write_reply(idx, 0i32, b"")
                }
                .Err(e) => {
                    let (code, msg) = encode_error(e)
                    write_reply(idx, code, msg.view_of())
                }
            }
        }
    }
    match move cur {
        .Some(d) => { let _ = try d.close() }
        .None => {}
    }
    if malformed { 2u8 } else { 0u8 }
}
'''

NATIVE_DRIVER_C = r'''#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "sqlite3.h"

static int read_exact(void *buf, size_t n) {
    uint8_t *p = (uint8_t *)buf;
    size_t got = 0;
    while (got < n) {
        size_t r = fread(p + got, 1, n - got, stdin);
        if (r == 0) return 0;
        got += r;
    }
    return 1;
}

static void write_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xff);
    p[1] = (uint8_t)((v >> 8) & 0xff);
    p[2] = (uint8_t)((v >> 16) & 0xff);
    p[3] = (uint8_t)((v >> 24) & 0xff);
}

static uint32_t read_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

typedef struct { uint8_t *data; size_t len; size_t cap; } Buf;

static void buf_push(Buf *b, const void *src, size_t n) {
    if (n == 0) return;
    if (b->len + n > b->cap) {
        size_t nc = b->cap ? b->cap * 2 : 4096;
        while (nc < b->len + n) nc *= 2;
        b->data = (uint8_t *)realloc(b->data, nc);
        b->cap = nc;
    }
    memcpy(b->data + b->len, src, n);
    b->len += n;
}

static void buf_u8(Buf *b, uint8_t v) { buf_push(b, &v, 1); }
static void buf_u32(Buf *b, uint32_t v) { uint8_t t[4]; write_u32_le(t, v); buf_push(b, t, 4); }
static void buf_u64(Buf *b, uint64_t v) {
    uint8_t t[8];
    for (int i = 0; i < 8; i++) t[i] = (uint8_t)((v >> (8 * i)) & 0xff);
    buf_push(b, t, 8);
}

static void write_reply(int32_t rc, const uint8_t *payload, size_t len) {
    uint8_t hdr[24];
    memcpy(hdr, "C2R2", 4);
    write_u32_le(hdr + 4, 1u);
    write_u32_le(hdr + 8, 0u);
    hdr[12] = 0u; hdr[13] = 0u; hdr[14] = 0u; hdr[15] = 0u;
    write_u32_le(hdr + 16, (uint32_t)(4u + len));
    write_u32_le(hdr + 20, (uint32_t)rc);
    fwrite(hdr, 1, 24, stdout);
    if (len > 0) fwrite(payload, 1, len, stdout);
    fflush(stdout);
}

int main(void) {
    sqlite3 *db = NULL;
    Buf out = {NULL, 0, 0};
    uint8_t sh[8], rh[12], rq[12];
    int rc_exit = 0;
    while (read_exact(sh, 8)) {
        if (memcmp(sh, "C2R2", 4) != 0 || read_u32_le(sh + 4) != 1u) { rc_exit = 2; break; }
        if (!read_exact(rh, 12)) { rc_exit = 2; break; }
        uint32_t idx = read_u32_le(rh);
        uint32_t plen = read_u32_le(rh + 8);
        if (idx != 0u || rh[4] || rh[5] || rh[6] || rh[7] || plen < 12u || !read_exact(rq, 12)) {
            rc_exit = 2; break;
        }
        uint32_t op = read_u32_le(rq);
        uint32_t len = read_u32_le(rq + 8);
        if ((uint64_t)len + 12u != (uint64_t)plen) { rc_exit = 2; break; }
        char *body = (char *)malloc((size_t)len + 1);
        if (len > 0 && !read_exact(body, len)) { free(body); rc_exit = 2; break; }
        body[len] = '\0';
        out.len = 0;
        if (op == 0) {
            if (db) { sqlite3_close(db); db = NULL; }
            int rc = sqlite3_open(":memory:", &db);
            write_reply(rc, NULL, 0);
        } else if (op == 1) {
            int rc = sqlite3_exec(db, body, NULL, NULL, NULL);
            if (rc != 0 && db) {
                const char *err = sqlite3_errmsg(db);
                if (err) buf_push(&out, err, strlen(err));
            }
            write_reply(rc, out.data, out.len);
        } else if (op == 2) {
            sqlite3_stmt *stmt = NULL;
            int rc = sqlite3_prepare_v2(db, body, (int)len, &stmt, NULL);
            if (rc != 0) {
                const char *err = db ? sqlite3_errmsg(db) : "";
                if (err) buf_push(&out, err, strlen(err));
                write_reply(rc, out.data, out.len);
                free(body);
                continue;
            }
            if (!stmt) {
                buf_u32(&out, 0);
                write_reply(0, out.data, out.len);
                free(body);
                continue;
            }
            int ncols = sqlite3_column_count(stmt);
            buf_u32(&out, (uint32_t)ncols);
            int step_rc = 0;
            while ((step_rc = sqlite3_step(stmt)) == SQLITE_ROW) {
                for (int col = 0; col < ncols; col++) {
                    int ctype = sqlite3_column_type(stmt, col);
                    buf_u8(&out, (uint8_t)ctype);
                    if (ctype == SQLITE_INTEGER) {
                        buf_u64(&out, (uint64_t)sqlite3_column_int64(stmt, col));
                    } else if (ctype == SQLITE_FLOAT) {
                        double v = sqlite3_column_double(stmt, col);
                        uint64_t bits = 0;
                        memcpy(&bits, &v, 8);
                        buf_u64(&out, bits);
                    } else if (ctype == SQLITE_TEXT) {
                        const unsigned char *tp = sqlite3_column_text(stmt, col);
                        int nb = sqlite3_column_bytes(stmt, col);
                        uint32_t n = nb < 0 ? 0 : (uint32_t)nb;
                        buf_u32(&out, n);
                        if (n > 0 && tp) buf_push(&out, tp, n);
                    } else if (ctype == SQLITE_BLOB) {
                        const void *tp = sqlite3_column_blob(stmt, col);
                        int nb = sqlite3_column_bytes(stmt, col);
                        uint32_t n = nb < 0 ? 0 : (uint32_t)nb;
                        buf_u32(&out, n);
                        if (n > 0 && tp) buf_push(&out, tp, n);
                    }
                }
            }
            int fin_rc = sqlite3_finalize(stmt);
            int final_rc = (step_rc != SQLITE_DONE) ? step_rc : fin_rc;
            if (final_rc != 0 && db) {
                out.len = 0;
                const char *err = sqlite3_errmsg(db);
                if (err) buf_push(&out, err, strlen(err));
            }
            write_reply(final_rc, out.data, out.len);
        } else if (op == 3) {
            sqlite3_int64 sz = 0;
            unsigned char *raw = sqlite3_serialize(db, "main", &sz, 0);
            if (!raw && sz != 0) {
                const char *err = db ? sqlite3_errmsg(db) : "serialize failed";
                if (err) buf_push(&out, err, strlen(err));
                write_reply(1, out.data, out.len);
            } else {
                write_reply(0, raw, (size_t)(sz > 0 ? sz : 0));
                if (raw) sqlite3_free(raw);
            }
        } else if (op == 4) {
            if (db) { sqlite3_close(db); db = NULL; }
            int rc = sqlite3_open(":memory:", &db);
            if (rc == 0 && len > 0) {
                unsigned char *buf = (unsigned char *)sqlite3_malloc64((sqlite3_uint64)len);
                if (!buf) {
                    rc = SQLITE_NOMEM;
                } else {
                    memcpy(buf, body, len);
                    rc = sqlite3_deserialize(
                        db, "main", buf, (sqlite3_int64)len, (sqlite3_int64)len,
                        SQLITE_DESERIALIZE_FREEONCLOSE | SQLITE_DESERIALIZE_RESIZEABLE
                    );
                }
            }
            if (rc != 0 && db) {
                const char *err = sqlite3_errmsg(db);
                if (err) buf_push(&out, err, strlen(err));
            }
            write_reply(rc, out.data, out.len);
        }
        free(body);
    }
    if (db) sqlite3_close(db);
    free(out.data);
    return rc_exit;
}
'''


class SqlProcess:
    def __init__(
        self,
        exe: Path,
        env: dict[str, str] | None = None,
        *,
        role: str = "blood",
        timeout: float = 120.0,
    ) -> None:
        self.exe = str(exe)
        self.role = role
        self.timeout = timeout
        child_env = dict(os.environ)
        child_env["TZ"] = "UTC"
        if env:
            child_env.update(env)
        self.proc = subprocess.Popen(
            [str(exe)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
            start_new_session=True,
        )
        assert self.proc.stdout is not None and self.proc.stderr is not None
        os.set_blocking(self.proc.stdout.fileno(), False)
        os.set_blocking(self.proc.stderr.fileno(), False)
        self._rx = bytearray()
        self._stderr = bytearray()
        self.elapsed = 0.0

    def _raise_failure(self, detail: str) -> None:
        self._drain_stderr_nowait()
        err = self._stderr.decode("utf-8", "replace").strip()
        msg = f"{self.exe} ({self.role}) {detail}" + (f": {err[:1200]}" if err else "")
        if self.role == "native":
            raise NativeReferenceFailure(f"native_reference_failure (sqlite): {msg}")
        raise Problem(msg)

    def _drain_stderr_nowait(self) -> None:
        if self.proc.stderr is None or self.proc.stderr.closed:
            return
        fd = self.proc.stderr.fileno()
        while True:
            try:
                chunk = os.read(fd, C2R2_CHUNK_BYTES)
            except BlockingIOError:
                break
            except OSError:
                break
            if not chunk:
                break
            avail = C2R2_STDERR_CAP - len(self._stderr)
            if avail > 0:
                self._stderr.extend(chunk[:avail])

    def _read_exact(self, n: int) -> bytes:
        assert self.proc.stdout is not None and self.proc.stderr is not None
        if len(self._rx) >= n:
            out = bytes(self._rx[:n])
            del self._rx[:n]
            return out
        sel = selectors.DefaultSelector()
        sel.register(self.proc.stdout, selectors.EVENT_READ, "stdout")
        if not self.proc.stderr.closed:
            sel.register(self.proc.stderr, selectors.EVENT_READ, "stderr")
        deadline = time.monotonic() + self.timeout
        try:
            while len(self._rx) < n:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    terminate_process_group(self.proc)
                    self._raise_failure(f"timed out after {self.timeout}s waiting for {n} bytes")
                for key, _ in sel.select(timeout=min(0.1, rem)):
                    fd = key.fileobj.fileno()
                    try:
                        chunk = os.read(fd, C2R2_CHUNK_BYTES)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        sel.unregister(key.fileobj)
                        if key.data == "stdout":
                            rc = self.proc.poll()
                            self._raise_failure(f"closed early ({len(self._rx)}/{n}, rc={rc})")
                    elif key.data == "stdout":
                        self._rx.extend(chunk)
                    else:
                        avail = C2R2_STDERR_CAP - len(self._stderr)
                        if avail > 0:
                            self._stderr.extend(chunk[:avail])
                if not sel.get_map() and len(self._rx) < n:
                    self._raise_failure(f"closed early ({len(self._rx)}/{n}, rc={self.proc.poll()})")
        finally:
            sel.close()
        out = bytes(self._rx[:n])
        del self._rx[:n]
        return out

    def rpc(self, op: int, payload: bytes = b"") -> tuple[int, bytes]:
        assert self.proc.stdin is not None
        t0 = time.perf_counter()
        req = encode_c2r2_requests([(op, 0, payload)])
        try:
            self.proc.stdin.write(req)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            self._raise_failure(f"stdin write failed ({exc})")
        sh = self._read_exact(8)
        if sh[:4] != C2R2_MAGIC:
            self._raise_failure(f"bad C2R2 magic {sh[:4]!r}")
        count = struct.unpack_from("<I", sh, 4)[0]
        if count != 1:
            self._raise_failure(f"expected C2R2 count=1, got {count}")
        rh = self._read_exact(12)
        plen = struct.unpack_from("<I", rh, 8)[0]
        raw_payload = self._read_exact(plen) if plen else b""
        responses, complete = decode_c2r2_responses(sh + rh + raw_payload, expected_count=1, allow_partial=False)
        if not complete or not responses:
            self._raise_failure("incomplete C2R2 RPC response")
        rec = responses[0]
        if rec["tag"] != TAG_OK or len(rec["payload"]) < 4:
            self._raise_failure(f"unexpected C2R2 tag={rec['tag']} ({rec.get('message', '')})")
        rc = struct.unpack_from("<i", rec["payload"], 0)[0]
        body = rec["payload"][4:]
        self.elapsed += time.perf_counter() - t0
        return rc, body

    def open_db(self, mem_limit: int | None = None) -> int:
        payload = struct.pack("<Q", mem_limit) if mem_limit is not None else b""
        rc, _ = self.rpc(0, payload)
        return rc

    def exec_sql(self, sql: str) -> tuple[int, bytes]:
        return self.rpc(1, sql.encode("utf-8"))

    def query_sql(self, sql: str) -> tuple[int, bytes]:
        return self.rpc(2, sql.encode("utf-8"))

    def serialize_db(self) -> tuple[int, bytes]:
        return self.rpc(3)

    def deserialize_db(self, data: bytes) -> tuple[int, bytes]:
        return self.rpc(4, data)

    def open_file(self, path: str) -> tuple[int, bytes]:
        return self.rpc(0, path.encode("utf-8"))

    def open_readonly(self, path: str) -> tuple[int, bytes]:
        return self.rpc(5, path.encode("utf-8"))

    def close_db(self) -> tuple[int, bytes]:
        return self.rpc(6)

    def close(self) -> None:
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            terminate_process_group(self.proc)
        self._drain_stderr_nowait()
        for st in (self.proc.stdout, self.proc.stderr):
            try:
                if st and not st.closed:
                    st.close()
            except Exception:
                pass
        if self.role == "native" and self.proc.returncode not in (0, None):
            self._raise_failure(f"exited with status {self.proc.returncode} on shutdown")


def decode_rows(payload: bytes) -> tuple[int, list[list[tuple[int, object]]]]:
    if not payload:
        return 0, []
    ncols = struct.unpack_from("<I", payload, 0)[0]
    pos = 4
    rows: list[list[tuple[int, object]]] = []
    if ncols == 0:
        return 0, []
    n = len(payload)
    while pos < n:
        row: list[tuple[int, object]] = []
        for _ in range(ncols):
            tag = payload[pos]
            pos += 1
            if tag == 1:
                row.append((1, struct.unpack_from("<q", payload, pos)[0]))
                pos += 8
            elif tag == 2:
                row.append((2, struct.unpack_from("<Q", payload, pos)[0]))
                pos += 8
            elif tag in (3, 4):
                blen = struct.unpack_from("<I", payload, pos)[0]
                pos += 4
                row.append((tag, payload[pos : pos + blen]))
                pos += blen
            elif tag == 5:
                row.append((5, None))
            else:
                raise Problem(f"invalid cell tag {tag}")
        rows.append(row)
    return ncols, rows


def build_runners(src: Path, package: Path, work: Path, *, opt: int = 3, ubsan: bool = False) -> tuple[Path, Path]:
    ws = work / "ws"
    app = ws / "app"
    app.mkdir(parents=True)
    shutil.copytree(package, ws / "sqlite")
    (ws / "workspace.blood").write_text('Workspace { members: ["app", "sqlite"] }\n')
    (app / "package.blood").write_text(
        'Package { name: "sqldiff", entry: "sqldiff.main", caps: [.Stdio], '
        'deps: [Dep { name: "sqlite", caps: [] }] }\n'
    )
    (app / "main.blood").write_text(BLOOD_DRIVER)
    blood_exe = work / "blood_sql"
    run(["blood", "--db", work / "db", "build", "sqldiff.main", "--opt", str(opt), "-o", blood_exe],
        cwd=ws, timeout=240)

    native_src = work / "native_sql.c"
    native_src.write_text(NATIVE_DRIVER_C)
    native_exe = work / "native_sql"
    vfs = ROOT / "recipes/sqlite/src/vfs.c"
    libm = ["-lm"] if sys.platform.startswith("linux") else []
    if ubsan:
        cc_flags, _ = probe_sanitizer_flags()
    else:
        cc_flags = ["-O3"]
    run(["clang", *cc_flags, *sqlite_defines(), f"-I{src}", native_src, src / "sqlite3.c", vfs,
         *libm, "-o", native_exe], timeout=180)
    return native_exe, blood_exe


BLOOD_DISK_DRIVER = r'''namespace sqldiskdiff

struct Rx {
    buf: std.bytes.Bytes,
    pos: u64,
}

priv fn Rx.read_exact(mut rx: Rx, n: u64) -> Option<Vec<u8>> needs { std.sys.Stdio } {
    while rx.buf.len() - rx.pos < n {
        if rx.pos > 0u64 && rx.pos == rx.buf.len() {
            rx.buf = std.bytes.Bytes.new()
            rx.pos = 0u64
        }
        let got = std.sys.Stdio.read_in(mut rx.buf) catch { std.sys.IoError { .. } => { return .None } }
        if got == 0u64 { return .None }
    }
    let out: Vec<u8> = []
    let v = rx.buf.view_of()
    for i in 0u64..n { out.push(v[rx.pos + i]) }
    rx.pos += n
    if rx.pos == rx.buf.len() && rx.pos > 65536u64 {
        rx.buf = std.bytes.Bytes.new()
        rx.pos = 0u64
    }
    .Some(out)
}

priv fn write_reply(idx: u32, rc: i32, payload: [u8]) needs { std.sys.Stdio } {
    let plen = 4u64 + payload.len()
    let frame = std.bytes.Bytes.with_capacity(20u64 + plen)
    frame.push_str("C2R2")
    frame.push_u32_le(1u32)
    frame.push_u32_le(idx)
    frame.push_byte(0u8)
    frame.push_byte(0u8)
    frame.push_byte(0u8)
    frame.push_byte(0u8)
    frame.push_u32_le(plen.to_u32())
    frame.push_u32_le(rc.to_u32())
    frame.push_bytes(payload)
    let _ = try std.sys.Stdio.write_out(frame.view_of())
}

priv fn encode_error(e: sqlite_fs.Error) -> (i32, Vec<u8>) {
    match e {
        .Sql { code, message } => (code, std.bytes.of_str(message))
        .NoMemory => (7i32, b"out of memory".to_vec())
        .Closed => (-97i32, b"closed".to_vec())
        .TooLarge => (-96i32, b"too large".to_vec())
        .Runtime => (-98i32, b"runtime fault".to_vec())
    }
}

pub fn main() -> u8 needs { std.sys.Clock, std.sys.Fs, std.sys.Random, std.sys.Stdio } {
    let rx = Rx { buf: std.bytes.Bytes.new(), pos: 0u64 }
    let cur: Option<sqlite_fs.Database> = .None
    let malformed = false
    while true {
        let .Some(sh) = rx.read_exact(8u64) else { break }
        if sh[0u64] != 0x43u8 || sh[1u64] != 0x32u8 || sh[2u64] != 0x52u8 || sh[3u64] != 0x32u8 {
            malformed = true
            break
        }
        let count = std.bytes.load_u32_le(sh.view_of(), 4u64)
        if count != 1u32 { malformed = true; break }
        let .Some(rh) = rx.read_exact(12u64) else { malformed = true; break }
        let idx = std.bytes.load_u32_le(rh.view_of(), 0u64)
        let plen = std.bytes.load_u32_le(rh.view_of(), 8u64)
        if idx != 0u32 || rh[4u64] != 0u8 || rh[5u64] != 0u8 || rh[6u64] != 0u8 || rh[7u64] != 0u8 || plen < 12u32 {
            malformed = true
            break
        }
        let .Some(rq) = rx.read_exact(12u64) else { malformed = true; break }
        let op = std.bytes.load_u32_le(rq.view_of(), 0u64)
        let len = std.bytes.load_u32_le(rq.view_of(), 8u64).to_u64()
        if 12u64 + len != plen.to_u64() { malformed = true; break }
        let body = if len > 0u64 {
            let .Some(b) = rx.read_exact(len) else { malformed = true; break }
            move b
        } else { [] }
        if op == 0u32 || op == 5u32 {
            match move cur {
                .Some(d) => { let _ = try d.close() }
                .None => {}
            }
            cur = .None
            let path = std.text.from_utf8_lossy(body.view_of())
            let opened = if op == 5u32 {
                try sqlite_fs.Database.open_readonly(path)
            } else {
                try sqlite_fs.Database.open_file(path)
            }
            match opened {
                .Ok(d) => {
                    cur = .Some(move d)
                    write_reply(idx, 0i32, b"")
                }
                .Err(e) => {
                    let (code, msg) = encode_error(e)
                    write_reply(idx, code, msg.view_of())
                }
            }
        } else if op == 6u32 {
            match move cur {
                .Some(d) => {
                    let r = try d.close()
                    cur = .None
                    match r {
                        .Ok(_) => write_reply(idx, 0i32, b"")
                        .Err(e) => {
                            let (code, msg) = encode_error(e)
                            write_reply(idx, code, msg.view_of())
                        }
                    }
                }
                .None => {
                    cur = .None
                    write_reply(idx, 0i32, b"")
                }
            }
        } else if op == 1u32 {
            let sql = std.text.from_utf8_lossy(body.view_of())
            match move cur {
                .Some(d) => {
                    let r = try d.exec(sql)
                    cur = .Some(move d)
                    match r {
                        .Ok(_) => write_reply(idx, 0i32, b"")
                        .Err(e) => {
                            let (code, msg) = encode_error(e)
                            write_reply(idx, code, msg.view_of())
                        }
                    }
                }
                .None => {
                    cur = .None
                    write_reply(idx, -97i32, b"no database")
                }
            }
        } else if op == 2u32 {
            let sql = std.text.from_utf8_lossy(body.view_of())
            match move cur {
                .Some(d) => {
                    let r = try d.query(sql)
                    cur = .Some(move d)
                    match r {
                        .Ok(res) => {
                            let out = std.bytes.Bytes.new()
                            out.push_u32_le(res.columns.len().to_u32())
                            for row in res.rows {
                                for val in row.values {
                                    match val {
                                        .Integer(v) => {
                                            out.push_byte(1u8)
                                            out.push_u64_le(v.to_u64())
                                        }
                                        .Real(v) => {
                                            out.push_byte(2u8)
                                            out.push_u64_le(std.f64.to_bits(v))
                                        }
                                        .Text(s) => {
                                            let bs = std.bytes.of_str(s)
                                            out.push_byte(3u8)
                                            out.push_u32_le(bs.len().to_u32())
                                            out.push_bytes(bs)
                                        }
                                        .Blob(bs) => {
                                            out.push_byte(4u8)
                                            out.push_u32_le(bs.len().to_u32())
                                            out.push_bytes(bs.view_of())
                                        }
                                        .Null => out.push_byte(5u8)
                                    }
                                }
                            }
                            write_reply(idx, 0i32, out.view_of())
                        }
                        .Err(e) => {
                            let (code, msg) = encode_error(e)
                            write_reply(idx, code, msg.view_of())
                        }
                    }
                }
                .None => {
                    cur = .None
                    write_reply(idx, -97i32, b"no database")
                }
            }
        } else if op == 3u32 {
            match move cur {
                .Some(d) => {
                    let r = try d.serialize()
                    cur = .Some(move d)
                    match r {
                        .Ok(bs) => write_reply(idx, 0i32, bs.view_of())
                        .Err(e) => {
                            let (code, msg) = encode_error(e)
                            write_reply(idx, code, msg.view_of())
                        }
                    }
                }
                .None => {
                    cur = .None
                    write_reply(idx, -97i32, b"no database")
                }
            }
        }
    }
    match move cur {
        .Some(d) => { let _ = try d.close() }
        .None => {}
    }
    if malformed { 2u8 } else { 0u8 }
}
'''

NATIVE_DISK_DRIVER_C = r'''#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "sqlite3.h"

static int read_exact(void *buf, size_t n) {
    uint8_t *p = (uint8_t *)buf;
    size_t got = 0;
    while (got < n) {
        size_t r = fread(p + got, 1, n - got, stdin);
        if (r == 0) return 0;
        got += r;
    }
    return 1;
}

static void write_u32_le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xff);
    p[1] = (uint8_t)((v >> 8) & 0xff);
    p[2] = (uint8_t)((v >> 16) & 0xff);
    p[3] = (uint8_t)((v >> 24) & 0xff);
}

static uint32_t read_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

typedef struct { uint8_t *data; size_t len; size_t cap; } Buf;

static void buf_push(Buf *b, const void *src, size_t n) {
    if (n == 0) return;
    if (b->len + n > b->cap) {
        size_t nc = b->cap ? b->cap * 2 : 4096;
        while (nc < b->len + n) nc *= 2;
        b->data = (uint8_t *)realloc(b->data, nc);
        b->cap = nc;
    }
    memcpy(b->data + b->len, src, n);
    b->len += n;
}

static void buf_u8(Buf *b, uint8_t v) { buf_push(b, &v, 1); }
static void buf_u32(Buf *b, uint32_t v) { uint8_t t[4]; write_u32_le(t, v); buf_push(b, t, 4); }
static void buf_u64(Buf *b, uint64_t v) {
    uint8_t t[8];
    for (int i = 0; i < 8; i++) t[i] = (uint8_t)((v >> (8 * i)) & 0xff);
    buf_push(b, t, 8);
}

static void write_reply(int32_t rc, const uint8_t *payload, size_t len) {
    uint8_t hdr[24];
    memcpy(hdr, "C2R2", 4);
    write_u32_le(hdr + 4, 1u);
    write_u32_le(hdr + 8, 0u);
    hdr[12] = 0u; hdr[13] = 0u; hdr[14] = 0u; hdr[15] = 0u;
    write_u32_le(hdr + 16, (uint32_t)(4u + len));
    write_u32_le(hdr + 20, (uint32_t)rc);
    fwrite(hdr, 1, 24, stdout);
    if (len > 0) fwrite(payload, 1, len, stdout);
    fflush(stdout);
}

int main(void) {
    sqlite3 *db = NULL;
    Buf out = {NULL, 0, 0};
    uint8_t sh[8], rh[12], rq[12];
    int rc_exit = 0;
    while (read_exact(sh, 8)) {
        if (memcmp(sh, "C2R2", 4) != 0 || read_u32_le(sh + 4) != 1u) { rc_exit = 2; break; }
        if (!read_exact(rh, 12)) { rc_exit = 2; break; }
        uint32_t idx = read_u32_le(rh);
        uint32_t plen = read_u32_le(rh + 8);
        if (idx != 0u || rh[4] || rh[5] || rh[6] || rh[7] || plen < 12u || !read_exact(rq, 12)) {
            rc_exit = 2; break;
        }
        uint32_t op = read_u32_le(rq);
        uint32_t len = read_u32_le(rq + 8);
        if ((uint64_t)len + 12u != (uint64_t)plen) { rc_exit = 2; break; }
        char *body = (char *)malloc((size_t)len + 1);
        if (len > 0 && !read_exact(body, len)) { free(body); rc_exit = 2; break; }
        body[len] = '\0';
        out.len = 0;
        if (op == 0 || op == 5) {
            if (db) { sqlite3_close(db); db = NULL; }
            int flags = (op == 5) ? SQLITE_OPEN_READONLY : (SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE);
            int rc = sqlite3_open_v2(body, &db, flags, NULL);
            if (rc != 0 && db) {
                const char *err = sqlite3_errmsg(db);
                if (err) buf_push(&out, err, strlen(err));
                sqlite3_close(db);
                db = NULL;
            }
            write_reply(rc, out.data, out.len);
        } else if (op == 6) {
            int rc = 0;
            if (db) {
                rc = sqlite3_close(db);
                db = NULL;
            }
            write_reply(rc, NULL, 0);
        } else if (op == 1) {
            int rc = sqlite3_exec(db, body, NULL, NULL, NULL);
            if (rc != 0 && db) {
                const char *err = sqlite3_errmsg(db);
                if (err) buf_push(&out, err, strlen(err));
            }
            write_reply(rc, out.data, out.len);
        } else if (op == 2) {
            sqlite3_stmt *stmt = NULL;
            int rc = sqlite3_prepare_v2(db, body, (int)len, &stmt, NULL);
            if (rc != 0) {
                const char *err = db ? sqlite3_errmsg(db) : "";
                if (err) buf_push(&out, err, strlen(err));
                write_reply(rc, out.data, out.len);
                free(body);
                continue;
            }
            if (!stmt) {
                buf_u32(&out, 0);
                write_reply(0, out.data, out.len);
                free(body);
                continue;
            }
            int ncols = sqlite3_column_count(stmt);
            buf_u32(&out, (uint32_t)ncols);
            int step_rc = 0;
            while ((step_rc = sqlite3_step(stmt)) == SQLITE_ROW) {
                for (int col = 0; col < ncols; col++) {
                    int ctype = sqlite3_column_type(stmt, col);
                    buf_u8(&out, (uint8_t)ctype);
                    if (ctype == SQLITE_INTEGER) {
                        buf_u64(&out, (uint64_t)sqlite3_column_int64(stmt, col));
                    } else if (ctype == SQLITE_FLOAT) {
                        double v = sqlite3_column_double(stmt, col);
                        uint64_t bits = 0;
                        memcpy(&bits, &v, 8);
                        buf_u64(&out, bits);
                    } else if (ctype == SQLITE_TEXT) {
                        const unsigned char *tp = sqlite3_column_text(stmt, col);
                        int nb = sqlite3_column_bytes(stmt, col);
                        uint32_t n = nb < 0 ? 0 : (uint32_t)nb;
                        buf_u32(&out, n);
                        if (n > 0 && tp) buf_push(&out, tp, n);
                    } else if (ctype == SQLITE_BLOB) {
                        const void *tp = sqlite3_column_blob(stmt, col);
                        int nb = sqlite3_column_bytes(stmt, col);
                        uint32_t n = nb < 0 ? 0 : (uint32_t)nb;
                        buf_u32(&out, n);
                        if (n > 0 && tp) buf_push(&out, tp, n);
                    }
                }
            }
            int fin_rc = sqlite3_finalize(stmt);
            int final_rc = (step_rc != SQLITE_DONE) ? step_rc : fin_rc;
            if (final_rc != 0 && db) {
                out.len = 0;
                const char *err = sqlite3_errmsg(db);
                if (err) buf_push(&out, err, strlen(err));
            }
            write_reply(final_rc, out.data, out.len);
        } else if (op == 3) {
            sqlite3_int64 sz = 0;
            unsigned char *raw = sqlite3_serialize(db, "main", &sz, 0);
            if (!raw && sz != 0) {
                const char *err = db ? sqlite3_errmsg(db) : "serialize failed";
                if (err) buf_push(&out, err, strlen(err));
                write_reply(1, out.data, out.len);
            } else {
                write_reply(0, raw, (size_t)(sz > 0 ? sz : 0));
                if (raw) sqlite3_free(raw);
            }
        }
        free(body);
    }
    if (db) sqlite3_close(db);
    free(out.data);
    return rc_exit;
}
'''


def build_disk_runners(src: Path, package: Path, work: Path, *, opt: int = 3, ubsan: bool = False) -> tuple[Path, Path]:
    ws = work / "ws-disk"
    app = ws / "app"
    app.mkdir(parents=True)
    shutil.copytree(package, ws / "sqlite_fs")
    (ws / "workspace.blood").write_text('Workspace { members: ["app", "sqlite_fs"] }\n')
    (app / "package.blood").write_text(
        'Package { name: "sqldiskdiff", entry: "sqldiskdiff.main", '
        'caps: [.Clock, .Fs, .Random, .Stdio], '
        'deps: [Dep { name: "sqlite_fs", caps: [.Clock, .Fs, .Random] }] }\n'
    )
    (app / "main.blood").write_text(BLOOD_DISK_DRIVER)
    blood_exe = work / "blood_sql_disk"
    run(["blood", "--db", work / "db-disk", "build", "sqldiskdiff.main", "--opt", str(opt), "-o", blood_exe],
        cwd=ws, timeout=240)

    native_src = work / "native_sql_disk.c"
    native_src.write_text(NATIVE_DISK_DRIVER_C)
    native_exe = work / "native_sql_disk"
    libm = ["-lm"] if sys.platform.startswith("linux") else []
    if ubsan:
        cc_flags, _ = probe_sanitizer_flags()
    else:
        cc_flags = ["-O3"]
    run(["clang", *cc_flags, *sqlite_defines(disk_native=True), f"-I{src}",
         native_src, src / "sqlite3.c", *libm, "-o", native_exe], timeout=180)
    return native_exe, blood_exe


MODERN_CASES: list[tuple[str, str]] = [
    ("Q", "SELECT sqlite_version()"),
    ("Q", """WITH RECURSIVE fib(n, a, b) AS (
               SELECT 0, 0, 1 UNION ALL SELECT n + 1, b, a + b FROM fib WHERE n < 40
             ) SELECT n, a FROM fib WHERE n IN (0, 1, 10, 20, 30, 40)"""),
    ("S", "CREATE TABLE edges(src TEXT, dst TEXT, w INT)"),
    ("S", "INSERT INTO edges VALUES ('A','B',4),('A','C',2),('C','B',1),('B','D',5),('C','D',8),('C','E',10),('D','E',2),('D','Z',6),('E','Z',3)"),
    ("Q", """WITH RECURSIVE paths(node, cost, path) AS (
               SELECT 'A', 0, 'A'
               UNION ALL
               SELECT e.dst, p.cost + e.w, p.path || '->' || e.dst
               FROM paths p JOIN edges e ON p.node = e.src
               WHERE instr(p.path, e.dst) = 0 AND p.cost + e.w < 30
             ) SELECT node, MIN(cost) FROM paths GROUP BY node ORDER BY node"""),
    ("S", "CREATE TABLE sales(dept TEXT, emp TEXT, amt REAL, day INT)"),
    ("S", "INSERT INTO sales VALUES ('eng','a',100.5,1),('eng','b',200.25,2),('eng','c',200.25,3),('eng','d',50.0,4),('ops','e',300.0,1),('ops','f',150.75,2),('ops','g',150.75,3),('ops','h',NULL,4)"),
    ("Q", """SELECT dept, emp, amt,
               ROW_NUMBER() OVER w, RANK() OVER w, DENSE_RANK() OVER w, NTILE(2) OVER w,
               ROUND(PERCENT_RANK() OVER w, 6), ROUND(CUME_DIST() OVER w, 6),
               LAG(emp, 1, '-') OVER w, LEAD(emp, 1, '-') OVER w, FIRST_VALUE(emp) OVER w,
               SUM(amt) OVER (PARTITION BY dept ORDER BY day ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING)
             FROM sales WINDOW w AS (PARTITION BY dept ORDER BY amt DESC, emp ASC) ORDER BY dept, 4"""),
    ("Q", """SELECT json(' { "b" : 2, "a" : [1, true, null, "hi\\u0021"] } '),
               json_type('{"x":3.14}', '$.x'), json_extract('{"a":[10,20,30]}', '$.a[1]'),
               '{"k":{"v":42}}' -> '$.k' ->> '$.v',
               json_patch('{"a":1,"b":2}', '{"b":null,"c":3}'),
               json_extract(jsonb('{"x":[1,2,{"y":"ok"}]}'), '$.x[2].y')"""),
    ("Q", "SELECT key, value, type, fullkey, path FROM json_tree('{\"user\":{\"name\":\"Ada\",\"scores\":[98,100,95]}}') ORDER BY id"),
    ("Q", "SELECT dept, json_group_array(emp ORDER BY emp), json_group_object(emp, amt) FROM sales WHERE amt IS NOT NULL GROUP BY dept ORDER BY dept"),
    ("Q", """SELECT date('2024-02-28', '+1 day'), date('2025-02-28', '+1 day'),
               datetime('2026-06-15 14:30:45', '+2 hours', '-15 minutes'),
               unixepoch('2026-01-01 00:00:00'), datetime(1767225600, 'unixepoch', 'localtime'),
               strftime('%Y-%m-%d %H:%M:%S %w %j', '2024-12-31 23:59:59'),
               round(julianday('2026-01-01') - julianday('2000-01-01'), 6)"""),
    ("Q", """SELECT printf('%d|%lld|%u|%x|%X|%o|%.6f|%e|%g|%s|%%',
                      -42, 9223372036854775807, 4294967295, 3735928559, 3735928559, 511,
                      3.141592653589793, 12345.6789, 0.0000123456, 'hello'),
               round(3.14159265, 4), round(-2.5), abs(-9223372036854775807),
               1.0 / 0.0, -1.0 / 0.0, typeof(1e308 * 10),
               hex(X'DEADBEEF000102FF'), length(zeroblob(1024)),
               unhex('48656C6C6F'), unicode('A'), char(66, 108, 111, 111, 100)"""),
    ("E", "SELECT abs(-9223372036854775807 - 1)"),
    ("S", "CREATE TABLE kv (k TEXT PRIMARY KEY, v INT NOT NULL, v2 INT GENERATED ALWAYS AS (v * v) STORED, tag TEXT GENERATED ALWAYS AS (k || ':' || v) VIRTUAL) STRICT, WITHOUT ROWID"),
    ("E", "INSERT INTO kv(k, v) VALUES ('bad', 'not-an-int')"),
    ("Q", "INSERT INTO kv(k, v) VALUES ('a', 3), ('b', 5) RETURNING k, v, v2, tag"),
    ("Q", "INSERT INTO kv(k, v) VALUES ('a', 10), ('c', 7) ON CONFLICT(k) DO UPDATE SET v = kv.v + excluded.v RETURNING k, v, v2, tag"),
    ("S", "BEGIN; INSERT INTO kv(k, v) VALUES ('tx1', 1); SAVEPOINT sp1; INSERT INTO kv(k, v) VALUES ('tx2', 2); ROLLBACK TO sp1; RELEASE sp1; COMMIT;"),
    ("Q", "SELECT k, v, v2, tag FROM kv ORDER BY k"),
    ("S", "CREATE TABLE j1(id INT, l TEXT); CREATE TABLE j2(id INT, r TEXT); INSERT INTO j1 VALUES (1,'a'),(2,'b'),(3,'c'); INSERT INTO j2 VALUES (2,'x'),(3,'y'),(4,'z');"),
    ("Q", "SELECT j1.id, j1.l, j2.id, j2.r FROM j1 FULL OUTER JOIN j2 ON j1.id = j2.id ORDER BY COALESCE(j1.id, j2.id)"),
    ("Q", "SELECT COUNT(*) FILTER (WHERE v > 4), SUM(v2) FILTER (WHERE k != 'tx1') FROM kv"),
    ("S", "CREATE TABLE t1(id INTEGER PRIMARY KEY, a INT, b INT, c REAL, d TEXT)"),
    ("S", """WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 1000)
             INSERT INTO t1 SELECT x, (x * 37) % 50, (x * 13) % 25, ((x * 997) % 10000) / 100.0, printf('r%04d', x) FROM cnt"""),
    ("S", "CREATE INDEX idx_t1_ab ON t1(a, b)"),
    ("S", "CREATE INDEX idx_t1_c ON t1(c)"),
    ("S", "ANALYZE"),
    ("Q", "SELECT a, COUNT(*), ROUND(AVG(c), 4), MIN(b), MAX(b), MIN(d), MAX(d) FROM t1 WHERE c BETWEEN 15.0 AND 85.0 GROUP BY a HAVING COUNT(*) >= 5 ORDER BY a"),
    ("S", "DELETE FROM t1 WHERE id % 7 = 0"),
    ("S", "UPDATE t1 SET c = c * 1.25 WHERE a % 4 = 0"),
    ("S", "VACUUM"),
    ("S", "CREATE VIRTUAL TABLE fts_docs USING fts5(title, body)"),
    ("S", """INSERT INTO fts_docs(title, body) VALUES
             ('Blood Compiler', 'Zero-copy capability-safe systems language and runtime'),
             ('SQLite Engine', 'Embedded relational SQL database with FTS5 full-text search'),
             ('Search Guide', 'Full-text search ranking using BM25 inside SQLite')"""),
    ("Q", """SELECT title, ROUND(bm25(fts_docs), 6), snippet(fts_docs, 1, '[', ']', '...', 8)
             FROM fts_docs WHERE fts_docs MATCH 'SQLite OR search' ORDER BY rank, title"""),
    ("S", "CREATE VIRTUAL TABLE geo_boxes USING rtree(id, minX, maxX, minY, maxY)"),
    ("S", "INSERT INTO geo_boxes VALUES (1, 0.0, 10.0, 0.0, 10.0), (2, 5.0, 15.0, 5.0, 15.0), (3, 20.0, 30.0, 20.0, 30.0), (4, -5.0, 2.0, -5.0, 2.0)"),
    ("Q", "SELECT id, minX, maxX, minY, maxY FROM geo_boxes WHERE maxX >= 4.0 AND minX <= 12.0 AND maxY >= 4.0 AND minY <= 12.0 ORDER BY id"),
    ("Q", """SELECT ceil(2.1), ceiling(-2.1), floor(2.9), trunc(-2.9),
                    sqrt(81.0), pow(2.0, 10.0), power(3.0, 4.0), mod(17.5, 4.0),
                    log10(1000.0), log2(256.0), ROUND(ln(exp(2.5)), 12), ROUND(log(2, 64), 12),
                    ROUND(pi(), 12), ROUND(sin(pi() / 6.0), 12), ROUND(cos(pi() / 3.0), 12),
                    ROUND(tan(pi() / 4.0), 12), ROUND(atan2(1.0, 1.0), 12),
                    ROUND(radians(180.0), 12), ROUND(degrees(pi()), 12),
                    ROUND(asinh(1.5), 10), ROUND(acosh(2.5), 10), ROUND(atanh(0.5), 10)"""),
    ("S", "CREATE TABLE scores(grp TEXT, v REAL)"),
    ("S", "INSERT INTO scores VALUES ('a', 10), ('a', 20), ('a', 30), ('a', 40), ('a', 50), ('b', 5), ('b', 15), ('b', 25), ('b', NULL)"),
    ("Q", "SELECT grp, median(v), percentile(v, 25), percentile_cont(v, 0.75), percentile_disc(v, 0.5) FROM scores GROUP BY grp ORDER BY grp"),
    ("Q", "SELECT name, COUNT(*), SUM(pgsize) FROM dbstat WHERE name IN ('t1', 'kv', 'scores') GROUP BY name ORDER BY name"),
    ("Q", "PRAGMA integrity_check"),
]


def generate_queries(count: int, seed: int = 20260355) -> list[str]:
    rng = random.Random(seed)
    ops = ["+", "-", "*", "/"]
    cmps = ["=", "!=", "<", "<=", ">", ">="]
    cols = ["a", "b", "c", "id"]
    queries: list[str] = []
    for i in range(count):
        kind = i % 6
        if kind == 0:
            x, y = rng.randint(-500, 500), rng.randint(1, 50)
            op = rng.choice(ops)
            c1, c2 = rng.choice(cols), rng.choice(cols)
            lo, hi = rng.randint(0, 20), rng.randint(21, 50)
            queries.append(
                f"SELECT id, ({c1} {op} {y}) + {x}, CASE WHEN a > {lo} THEN b ELSE -b END "
                f"FROM t1 WHERE a BETWEEN {lo} AND {hi} ORDER BY id LIMIT 15"
            )
        elif kind == 1:
            lim = rng.randint(5, 25)
            queries.append(
                f"SELECT a, COUNT(*), SUM(b), ROUND(TOTAL(c), 3), MIN(d), MAX(d) "
                f"FROM t1 WHERE b {rng.choice(cmps)} {rng.randint(0, 24)} "
                f"GROUP BY a HAVING COUNT(*) >= {rng.randint(1, 5)} ORDER BY a LIMIT {lim}"
            )
        elif kind == 2:
            vals = ",".join(str(rng.randint(0, 49)) for _ in range(rng.randint(1, 6)))
            queries.append(
                f"SELECT id, a, b, d FROM t1 WHERE a IN ({vals}) AND c {rng.choice(cmps)} {rng.uniform(0, 100):.2f} "
                f"ORDER BY a, b, id LIMIT 20"
            )
        elif kind == 3:
            off = rng.randint(1, 20)
            queries.append(
                f"SELECT x.id, x.a, y.b, ROUND(x.c - y.c, 3) FROM t1 x "
                f"LEFT JOIN t1 y ON x.a = y.a AND y.id = x.id + {off} "
                f"WHERE x.a < {rng.randint(3, 12)} ORDER BY x.id, y.id LIMIT 20"
            )
        elif kind == 4:
            k = rng.randint(1, 15)
            queries.append(
                f"SELECT id, a, ROW_NUMBER() OVER (PARTITION BY a ORDER BY c DESC, id ASC), "
                f"ROUND(SUM(c) OVER (PARTITION BY a), 3) FROM t1 WHERE a < {k} ORDER BY a, 3 LIMIT 25"
            )
        else:
            p = rng.randint(1, 40)
            queries.append(
                f"SELECT id FROM t1 WHERE a = {p} UNION SELECT id FROM t1 WHERE b = {p % 25} "
                f"EXCEPT SELECT id FROM t1 WHERE id % 5 = 0 ORDER BY 1 LIMIT 20"
            )
    return queries


def check_oom(blood: SqlProcess) -> None:
    require(blood.open_db(mem_limit=2 * 1024 * 1024) == 0, "open_with_memory_limit failed")
    rc, err = blood.exec_sql("CREATE TABLE t(id INTEGER PRIMARY KEY, pad TEXT); INSERT INTO t VALUES (1, 'seed')")
    require(rc == 0, f"oom seed failed: {rc} {err!r}")
    rc, err = blood.exec_sql(
        "WITH RECURSIVE c(n) AS (SELECT 2 UNION ALL SELECT n + 1 FROM c WHERE n < 50000) "
        "INSERT INTO t SELECT n, printf('%01000d', n) FROM c"
    )
    require(rc == 7, f"expected SQLITE_NOMEM (7), got {rc} {err!r}")
    rc, pay = blood.query_sql("SELECT id, pad FROM t")
    require(rc == 0 and decode_rows(pay)[1] == [[(1, 1), (3, b"seed")]], "post-OOM state corrupted")
    rc, pay = blood.query_sql("PRAGMA integrity_check")
    require(rc == 0 and decode_rows(pay)[1] == [[(3, b"ok")]], "post-OOM integrity_check failed")


def check_binary_compat(native: SqlProcess, blood: SqlProcess, work: Path) -> None:
    setup_sql = """
        CREATE TABLE accounts(id INTEGER PRIMARY KEY, owner TEXT NOT NULL, balance REAL, raw BLOB);
        CREATE INDEX idx_accounts_owner ON accounts(owner);
        INSERT INTO accounts VALUES
            (1, 'alice', 100.5, X'DEADBEEF'),
            (2, 'bob', -42.25, X''),
            (3, 'carol', 0.0, NULL);
        CREATE VIRTUAL TABLE docs USING fts5(title, body);
        INSERT INTO docs VALUES ('Alpha', 'SQLite binary serialization test'), ('Beta', 'Full-text search index');
        CREATE VIRTUAL TABLE boxes USING rtree(id, minX, maxX, minY, maxY);
        INSERT INTO boxes VALUES (1, 0, 10, 0, 10), (2, 8, 20, 8, 20);
        ANALYZE;
    """
    verify_queries = [
        "PRAGMA integrity_check",
        "SELECT id, owner, balance, raw FROM accounts ORDER BY id",
        "SELECT title FROM docs WHERE docs MATCH 'SQLite' ORDER BY rank, title",
        "SELECT id FROM boxes WHERE maxX >= 9 AND minX <= 12 ORDER BY id",
    ]

    # Direction 1: Blood serialize -> temp file + native sqlite3_deserialize + host python sqlite3
    require(blood.open_db() == 0, "binary_compat blood open failed")
    rc, err = blood.exec_sql(setup_sql)
    require(rc == 0, f"binary_compat blood setup failed: {rc} {err!r}")
    rc, blood_bytes = blood.serialize_db()
    require(rc == 0 and len(blood_bytes) >= 100 and blood_bytes[:16] == b"SQLite format 3\x00",
            f"binary_compat blood serialize invalid: rc={rc} len={len(blood_bytes)}")

    db_file = work / "from_blood.db"
    db_file.write_bytes(blood_bytes)
    conn = sqlite3.connect(str(db_file))
    try:
        require(conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                "host sqlite3 integrity_check failed on Blood .db file")
        host_rows = conn.execute("SELECT id, owner, balance, raw FROM accounts ORDER BY id").fetchall()
        require(host_rows == [(1, "alice", 100.5, b"\xde\xad\xbe\xef"), (2, "bob", -42.25, b""), (3, "carol", 0.0, None)],
                f"host sqlite3 rows mismatch: {host_rows!r}")
    finally:
        conn.close()

    rc, err = native.deserialize_db(blood_bytes)
    require(rc == 0, f"binary_compat native deserialize failed: {rc} {err!r}")
    for q in verify_queries:
        rb, pb = blood.query_sql(q)
        rn, pn = native.query_sql(q)
        require(rb == 0 and rn == 0 and pb == pn,
                f"binary_compat Blood->Native query mismatch on {q!r}: rb={rb} rn={rn}")

    # Direction 2: Native C sqlite3_serialize -> Blood Database.from_bytes -> query & mutate -> Native
    require(native.open_db() == 0, "binary_compat native open failed")
    rc, err = native.exec_sql(setup_sql)
    require(rc == 0, f"binary_compat native setup failed: {rc} {err!r}")
    rc, native_bytes = native.serialize_db()
    require(rc == 0 and len(native_bytes) >= 100 and native_bytes[:16] == b"SQLite format 3\x00",
            f"binary_compat native serialize invalid: rc={rc} len={len(native_bytes)}")

    rc, err = blood.deserialize_db(native_bytes)
    require(rc == 0, f"binary_compat blood deserialize failed: {rc} {err!r}")
    for q in verify_queries:
        rn, pn = native.query_sql(q)
        rb, pb = blood.query_sql(q)
        require(rn == 0 and rb == 0 and pn == pb,
                f"binary_compat Native->Blood query mismatch on {q!r}: rn={rn} rb={rb}")

    rc, err = blood.exec_sql("INSERT INTO accounts VALUES (4, 'dave', 512.75, X'CAFE'); UPDATE accounts SET balance = balance + 1.0 WHERE id = 1; VACUUM;")
    require(rc == 0, f"binary_compat blood post-deserialize mutate failed: {rc} {err!r}")
    rc, mutated_bytes = blood.serialize_db()
    require(rc == 0 and mutated_bytes[:16] == b"SQLite format 3\x00", "binary_compat mutated serialize failed")
    rc, err = native.deserialize_db(mutated_bytes)
    require(rc == 0, f"binary_compat native deserialize of mutated DB failed: {rc} {err!r}")
    rn, pn = native.query_sql("SELECT id, owner, balance, raw FROM accounts ORDER BY id")
    rb, pb = blood.query_sql("SELECT id, owner, balance, raw FROM accounts ORDER BY id")
    require(rn == 0 and rb == 0 and pn == pb, "binary_compat mutated round-trip rows mismatch")


def suite(src: Path, package: Path, full: bool = False, *, ubsan: bool = False) -> dict:
    use_ubsan = ubsan_enabled(ubsan)
    n_gen = 1200 if full else 200
    detected_version = ""
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="sqlite-oracle-") as tmp:
        native_exe, blood_exe = build_runners(src, package, Path(tmp), ubsan=use_ubsan)
        native = SqlProcess(native_exe, env=sanitizer_env(use_ubsan), role="native")
        blood = SqlProcess(blood_exe, role="blood")
        try:
            require(native.open_db() == 0 and blood.open_db() == 0, "sqlite open failed")
            stmts = 0
            queries = 0
            rows_checked = 0
            cells_checked = 0
            for idx, (kind, sql) in enumerate(MODERN_CASES, 1):
                if kind in ("S", "E"):
                    rn, en = native.exec_sql(sql)
                    rb, eb = blood.exec_sql(sql)
                    stmts += 1
                    require(rn == rb and en == eb,
                            f"modern stmt #{idx} diff: native=({rn},{en!r}) blood=({rb},{eb!r})")
                    if kind == "S":
                        require(rn == 0, f"modern stmt #{idx} failed: {en!r}")
                    else:
                        require(rn != 0, f"modern stmt #{idx} unexpectedly succeeded")
                else:
                    rn, pn = native.query_sql(sql)
                    rb, pb = blood.query_sql(sql)
                    queries += 1
                    require(rn == 0 and rb == 0 and pn == pb,
                            f"modern query #{idx} diff: rc native={rn} blood={rb}")
                    ncols, rows = decode_rows(pb)
                    if idx == 1 and rows and rows[0] and rows[0][0][0] == 3:
                        detected_version = rows[0][0][1].decode("utf-8")
                    rows_checked += len(rows)
                    cells_checked += len(rows) * ncols

            for idx, sql in enumerate(generate_queries(n_gen), 1):
                rn, pn = native.query_sql(sql)
                rb, pb = blood.query_sql(sql)
                queries += 1
                require(rn == rb and pn == pb,
                        f"generated query #{idx} diff: rc native={rn} blood={rb} sql={sql!r}")
                if rb == 0:
                    ncols, rows = decode_rows(pb)
                    rows_checked += len(rows)
                    cells_checked += len(rows) * ncols

            native_s = native.elapsed
            blood_s = blood.elapsed
            check_oom(blood)
            check_binary_compat(native, blood, Path(tmp))
        finally:
            native.close()
            blood.close()

    require(bool(detected_version), "failed to detect sqlite_version()")
    result = {
        "sqlite_version": detected_version,
        "statements": stmts,
        "queries": queries,
        "rows_verified": rows_checked,
        "cells_verified": cells_checked,
        "mismatches": 0,
        "oom_recovery": "verified",
        "binary_compat": "verified",
        "native_seconds": round(native_s, 4),
        "blood_seconds": round(blood_s, 4),
    }
    if use_ubsan:
        result["native_sanitizer"] = "asan+ubsan"
    return result


def suite_disk(src: Path, package: Path | None = None, full: bool = False, *, ubsan: bool = False) -> dict:
    """Differential on-disk SQLite oracle: native POSIX SQLite vs catalog/packages/sqlite_fs."""
    use_ubsan = ubsan_enabled(ubsan)
    pkg = package or (PACKAGES / "sqlite_fs")
    n_gen = 600 if full else 150
    detected_version = ""
    cross_setup_sql = """
        CREATE TABLE ledger(id INTEGER PRIMARY KEY, acct TEXT NOT NULL, delta REAL, payload BLOB) STRICT;
        CREATE INDEX idx_ledger_acct ON ledger(acct);
        BEGIN;
        INSERT INTO ledger VALUES (1, 'alice', 125.5, X'DEADBEEF'), (2, 'bob', -19.25, X''), (3, 'carol', 0.0, NULL);
        SAVEPOINT sp_drop;
        INSERT INTO ledger VALUES (99, 'rolled_back', 999.0, X'00');
        ROLLBACK TO sp_drop;
        RELEASE sp_drop;
        COMMIT;
        CREATE VIRTUAL TABLE docs USING fts5(title, body);
        INSERT INTO docs VALUES
            ('Blood Disk', 'Pure Blood sqlite_fs persists real SQLite files'),
            ('Cross Read', 'Native SQLite and Blood sqlite_fs share identical pages');
        CREATE VIRTUAL TABLE boxes USING rtree(id, minX, maxX, minY, maxY);
        INSERT INTO boxes VALUES (1, 0.0, 10.0, 0.0, 10.0), (2, 8.0, 20.0, 8.0, 20.0);
        ANALYZE;
    """
    cross_queries = [
        "PRAGMA integrity_check",
        "SELECT id, acct, delta, payload FROM ledger ORDER BY id",
        "SELECT title FROM docs WHERE docs MATCH 'Blood OR pages' ORDER BY rank, title",
        "SELECT id FROM boxes WHERE maxX >= 9.0 AND minX <= 12.0 ORDER BY id",
    ]
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="sqlite-disk-oracle-") as tmp:
        work = Path(tmp)
        native_exe, blood_exe = build_disk_runners(src, pkg, work, ubsan=use_ubsan)
        native = SqlProcess(native_exe, env=sanitizer_env(use_ubsan), role="native")
        blood = SqlProcess(blood_exe, role="blood")
        try:
            native_db = work / "native_modern.db"
            blood_db = work / "blood_modern.db"
            rn, en = native.open_file(str(native_db))
            rb, eb = blood.open_file(str(blood_db))
            require(rn == 0 and rb == 0, f"disk open failed: native=({rn},{en!r}) blood=({rb},{eb!r})")

            stmts = 0
            queries = 0
            rows_checked = 0
            cells_checked = 0
            for idx, (kind, sql) in enumerate(MODERN_CASES, 1):
                if kind in ("S", "E"):
                    rn, en = native.exec_sql(sql)
                    rb, eb = blood.exec_sql(sql)
                    stmts += 1
                    require(rn == rb and en == eb,
                            f"disk modern stmt #{idx} diff: native=({rn},{en!r}) blood=({rb},{eb!r})")
                    if kind == "S":
                        require(rn == 0, f"disk modern stmt #{idx} failed: {en!r}")
                    else:
                        require(rn != 0, f"disk modern stmt #{idx} unexpectedly succeeded")
                else:
                    rn, pn = native.query_sql(sql)
                    rb, pb = blood.query_sql(sql)
                    queries += 1
                    require(rn == 0 and rb == 0 and pn == pb,
                            f"disk modern query #{idx} diff: rc native={rn} blood={rb}")
                    ncols, rows = decode_rows(pb)
                    if idx == 1 and rows and rows[0] and rows[0][0][0] == 3:
                        detected_version = rows[0][0][1].decode("utf-8")
                    rows_checked += len(rows)
                    cells_checked += len(rows) * ncols

            for idx, sql in enumerate(generate_queries(n_gen), 1):
                rn, pn = native.query_sql(sql)
                rb, pb = blood.query_sql(sql)
                queries += 1
                require(rn == rb and pn == pb,
                        f"disk generated query #{idx} diff: rc native={rn} blood={rb} sql={sql!r}")
                if rb == 0:
                    ncols, rows = decode_rows(pb)
                    rows_checked += len(rows)
                    cells_checked += len(rows) * ncols

            # Close and reopen both DBs to verify persistence on disk.
            require(native.close_db()[0] == 0 and blood.close_db()[0] == 0, "disk close failed")
            require(native_db.read_bytes()[:16] == b"SQLite format 3\x00", "native.db invalid header")
            require(blood_db.read_bytes()[:16] == b"SQLite format 3\x00", "blood.db invalid header")
            require(native.open_readonly(str(native_db))[0] == 0 and blood.open_readonly(str(blood_db))[0] == 0,
                    "disk reopen readonly failed")
            rn, pn = native.query_sql("SELECT COUNT(*), ROUND(SUM(c), 4) FROM t1")
            rb, pb = blood.query_sql("SELECT COUNT(*), ROUND(SUM(c), 4) FROM t1")
            require(rn == 0 and rb == 0 and pn == pb, "disk reopen query mismatch")
            rn_ro, _ = native.exec_sql("INSERT INTO kv(k, v) VALUES ('ro', 1)")
            rb_ro, _ = blood.exec_sql("INSERT INTO kv(k, v) VALUES ('ro', 1)")
            require(rn_ro == 8 and rb_ro == 8, f"readonly write rc mismatch: native={rn_ro} blood={rb_ro}")
            require(native.close_db()[0] == 0 and blood.close_db()[0] == 0, "disk close after ro failed")

            # Cross-readability Direction 1: Blood sqlite_fs creates file -> Native & host sqlite3 read & mutate -> Blood reads back.
            blood_created = work / "blood_created.db"
            require(blood.open_file(str(blood_created))[0] == 0, "blood_created open failed")
            rc, err = blood.exec_sql(cross_setup_sql)
            require(rc == 0, f"blood_created setup failed: {rc} {err!r}")
            blood_baseline = {}
            for q in cross_queries:
                rb, pb = blood.query_sql(q)
                require(rb == 0, f"blood_created query failed: {q!r}")
                blood_baseline[q] = pb
            rc, blood_ser = blood.serialize_db()
            require(rc == 0, "blood_created serialize failed")
            require(blood.close_db()[0] == 0, "blood_created close failed")
            blood_disk_bytes = blood_created.read_bytes()
            require(blood_disk_bytes == blood_ser, "blood_created disk bytes differ from sqlite3_serialize")

            conn = sqlite3.connect(str(blood_created))
            try:
                require(conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                        "host sqlite3 integrity_check failed on sqlite_fs .db file")
                host_rows = conn.execute("SELECT id, acct, delta, payload FROM ledger ORDER BY id").fetchall()
                require(host_rows == [(1, "alice", 125.5, b"\xde\xad\xbe\xef"), (2, "bob", -19.25, b""), (3, "carol", 0.0, None)],
                        f"host sqlite3 rows mismatch on sqlite_fs .db: {host_rows!r}")
            finally:
                conn.close()

            require(native.open_readonly(str(blood_created))[0] == 0, "native ro open of blood_created.db failed")
            for q in cross_queries:
                rn, pn = native.query_sql(q)
                require(rn == 0 and pn == blood_baseline[q], f"Blood->Native cross-read diff on {q!r}")
            rc, native_ser_of_blood = native.serialize_db()
            require(rc == 0 and native_ser_of_blood == blood_disk_bytes,
                    "native serialize of blood_created.db differs byte-for-byte from file on disk")
            require(native.close_db()[0] == 0, "native close blood_created.db failed")

            require(native.open_file(str(blood_created))[0] == 0, "native rw open of blood_created.db failed")
            rc, err = native.exec_sql("INSERT INTO ledger VALUES (4, 'dave', 512.75, X'CAFE'); UPDATE ledger SET delta = delta + 1.0 WHERE id = 1; VACUUM;")
            require(rc == 0, f"native mutation of blood_created.db failed: {rc} {err!r}")
            rn, native_mut_rows = native.query_sql("SELECT id, acct, delta, payload FROM ledger ORDER BY id")
            require(rn == 0, "native query after mutation failed")
            require(native.close_db()[0] == 0, "native close after mutation failed")

            require(blood.open_readonly(str(blood_created))[0] == 0, "blood ro reopen of native-mutated blood_created.db failed")
            rb, pb_ic = blood.query_sql("PRAGMA integrity_check")
            require(rb == 0 and decode_rows(pb_ic)[1] == [[(3, b"ok")]], "blood integrity_check after native mutation failed")
            rb, blood_mut_rows = blood.query_sql("SELECT id, acct, delta, payload FROM ledger ORDER BY id")
            require(rb == 0 and blood_mut_rows == native_mut_rows, "blood rows mismatch after native mutation")
            require(blood.close_db()[0] == 0, "blood close after native mutation failed")

            # Cross-readability Direction 2: Native creates file -> Blood sqlite_fs reads & mutates -> Native & host sqlite3 read back.
            native_created = work / "native_created.db"
            require(native.open_file(str(native_created))[0] == 0, "native_created open failed")
            rc, err = native.exec_sql(cross_setup_sql)
            require(rc == 0, f"native_created setup failed: {rc} {err!r}")
            native_baseline = {}
            for q in cross_queries:
                rn, pn = native.query_sql(q)
                require(rn == 0, f"native_created query failed: {q!r}")
                native_baseline[q] = pn
            require(native.close_db()[0] == 0, "native_created close failed")
            native_disk_bytes = native_created.read_bytes()

            require(blood.open_readonly(str(native_created))[0] == 0, "blood ro open of native_created.db failed")
            for q in cross_queries:
                rb, pb = blood.query_sql(q)
                require(rb == 0 and pb == native_baseline[q], f"Native->Blood cross-read diff on {q!r}")
            rc, blood_ser_of_native = blood.serialize_db()
            require(rc == 0 and blood_ser_of_native == native_disk_bytes,
                    "blood serialize of native_created.db differs byte-for-byte from file on disk")
            require(blood.close_db()[0] == 0, "blood close native_created.db failed")

            require(blood.open_file(str(native_created))[0] == 0, "blood rw open of native_created.db failed")
            rc, err = blood.exec_sql("INSERT INTO ledger VALUES (4, 'eve', 256.25, X'BEEF'); DELETE FROM ledger WHERE id = 2; VACUUM;")
            require(rc == 0, f"blood mutation of native_created.db failed: {rc} {err!r}")
            rb, blood_post_rows = blood.query_sql("SELECT id, acct, delta, payload FROM ledger ORDER BY id")
            require(rb == 0, "blood query after mutation failed")
            rc, blood_post_ser = blood.serialize_db()
            require(rc == 0, "blood serialize after mutation failed")
            require(blood.close_db()[0] == 0, "blood close after mutation failed")
            require(native_created.read_bytes() == blood_post_ser,
                    "blood-mutated native_created.db bytes differ from serialize")

            require(native.open_readonly(str(native_created))[0] == 0, "native reopen of blood-mutated native_created.db failed")
            rn, pn_ic = native.query_sql("PRAGMA integrity_check")
            require(rn == 0 and decode_rows(pn_ic)[1] == [[(3, b"ok")]], "native integrity_check after blood mutation failed")
            rn, native_post_rows = native.query_sql("SELECT id, acct, delta, payload FROM ledger ORDER BY id")
            require(rn == 0 and native_post_rows == blood_post_rows, "native rows mismatch after blood mutation")
            require(native.close_db()[0] == 0, "native final close failed")

            native_s = native.elapsed
            blood_s = blood.elapsed
        finally:
            native.close()
            blood.close()

    require(bool(detected_version), "failed to detect sqlite_version() on disk")
    result = {
        "package": "sqlite_fs",
        "sqlite_version": detected_version,
        "statements": stmts,
        "queries": queries,
        "rows_verified": rows_checked,
        "cells_verified": cells_checked,
        "mismatches": 0,
        "disk_persistence": "verified",
        "cross_readability": "verified_bidirectional_byte_exact",
        "native_seconds": round(native_s, 4),
        "blood_seconds": round(blood_s, 4),
    }
    if use_ubsan:
        result["native_sanitizer"] = "asan+ubsan"
    return result


def _format_cell_slt(tag: int, val: object, col_spec: str) -> str:
    if tag == 5:
        return "NULL"
    if col_spec == "I":
        if tag == 1:
            return str(val)
        if tag == 2:
            d = struct.unpack("<d", struct.pack("<Q", val))[0]
            return "0" if not math.isfinite(d) else str(int(d))
        s = val.decode("utf-8", "replace").strip()
        m = re.match(r"^[+-]?\d+", s)
        return m.group(0).lstrip("+") if m else "0"
    if col_spec == "R":
        if tag == 1:
            d = float(val)
        elif tag == 2:
            d = struct.unpack("<d", struct.pack("<Q", val))[0]
        else:
            try:
                d = float(val.decode("utf-8", "replace").strip())
            except ValueError:
                d = 0.0
        if d == 0.0:
            d = 0.0
        return f"{d:.3f}"
    if tag == 1:
        s = str(val)
    elif tag == 2:
        s = f"{struct.unpack('<d', struct.pack('<Q', val))[0]:g}"
    else:
        s = val.decode("utf-8", "replace")
    if s == "":
        return "(empty)"
    return "".join(ch if 32 <= ord(ch) <= 126 else "@" for ch in s)


def _parse_slt(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    n, i = len(lines), 0
    recs: list[dict] = []
    onlyif: list[str] = []
    skipif: list[str] = []
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if not s or s.startswith("#"):
            i += 1
            continue
        parts = raw.split("#", 1)[0].strip().split()
        if not parts:
            i += 1
            continue
        cmd = parts[0]
        if cmd == "onlyif":
            onlyif.append(parts[1]); i += 1; continue
        if cmd == "skipif":
            skipif.append(parts[1]); i += 1; continue
        if cmd in ("halt", "hash-threshold"):
            recs.append(dict(kind=cmd, line=i + 1, args=parts[1:], onlyif=onlyif, skipif=skipif))
            onlyif, skipif = [], []; i += 1; continue
        if cmd in ("statement", "query"):
            start = i + 1; i += 1
            sql_lines, exp_lines, in_exp = [], [], False
            while i < n:
                ln = lines[i]
                if ln.strip() == "":
                    i += 1; break
                if cmd == "query" and not in_exp and ln.strip() == "----":
                    in_exp = True; i += 1; continue
                (exp_lines if in_exp else sql_lines).append(ln)
                i += 1
            recs.append(dict(kind=cmd, line=start, args=parts[1:], sql="\n".join(sql_lines),
                             expected=exp_lines, onlyif=onlyif, skipif=skipif))
            onlyif, skipif = [], []; continue
        i += 1
    return recs


def extract_slt_pin(pin_name: str, dest: Path) -> list[Path]:
    """Verify and safely extract .test files from a pinned sqllogictest tarball in .local/inputs/."""
    lock_path = ROOT / "sources.lock.json"
    locks = json.loads(lock_path.read_text(encoding="utf-8"))
    entry = locks.get(pin_name)
    require(isinstance(entry, dict), f"unknown sqllogictest pin {pin_name!r} in sources.lock.json")
    root = entry.get("root")
    expected_sha = entry.get("sha256")
    require(isinstance(root, str) and root and isinstance(expected_sha, str) and len(expected_sha) == 64,
            f"invalid lock entry for {pin_name!r}")
    archive = ROOT / ".local/inputs" / f"{pin_name}.tar.gz"
    require(archive.is_file() and not archive.is_symlink(),
            f"input missing: {archive.name}. Run ./c2blood fetch --all")
    h = hashlib.sha256()
    with archive.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    require(h.hexdigest() == expected_sha, f"SHA-256 mismatch for {archive.name}")

    dest.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    total_bytes = 0
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            p = PurePosixPath(member.name)
            require(not p.is_absolute() and ".." not in p.parts and p.parts and p.parts[0] == root,
                    f"unsafe archive path {member.name!r}")
            if member.isdir():
                continue
            rel_parts = p.parts[1:]
            if not rel_parts or not rel_parts[-1].endswith(".test"):
                continue
            require(member.isfile(), f"unsafe non-regular test entry {member.name!r}")
            total_bytes += member.size
            require(total_bytes <= 64 * 1024 * 1024, f"sqllogictest archive exceeds extraction cap")
            out_path = dest.joinpath(*rel_parts)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with tf.extractfile(member) as inp, out_path.open("wb") as out:
                shutil.copyfileobj(inp, out)
            extracted.append(out_path)
    extracted.sort()
    require(bool(extracted), f"no .test files found in pinned archive {pin_name!r}")
    return extracted


def run_slt_files(src: Path, package: Path, files: list[Path], *, ubsan: bool = False) -> dict:
    use_ubsan = ubsan_enabled(ubsan)
    files = [f for f in files if f.is_file() and f.stat().st_size > 0]
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="sqlite-slt-") as tmp:
        native_exe, blood_exe = build_runners(src, package, Path(tmp), ubsan=use_ubsan)
        native = SqlProcess(native_exe, env=sanitizer_env(use_ubsan), role="native")
        blood = SqlProcess(blood_exe, role="blood")
        totals = dict(files=0, stmts_ok=0, stmts_err=0, queries=0, rows=0, cells=0,
                      bit_exact_diffs=0, slt_hash_checks=0, slt_notes=0, native_s=0.0, blood_s=0.0)
        per_file = []
        try:
            for path in files:
                recs = _parse_slt(path)
                require(native.open_db() == 0 and blood.open_db() == 0, "open failed")
                tn0, tb0 = native.elapsed, blood.elapsed
                fstats = dict(file=str(path), stmts=0, queries=0, rows=0, cells=0, diffs=0, notes=0)
                labels: dict[str, list[str]] = {}
                for rec in recs:
                    if rec["onlyif"] and "sqlite" not in rec["onlyif"]:
                        continue
                    if "sqlite" in rec["skipif"]:
                        continue
                    if rec["kind"] == "halt":
                        break
                    if rec["kind"] == "hash-threshold":
                        continue
                    if rec["kind"] == "statement":
                        rn, en = native.exec_sql(rec["sql"])
                        rb, eb = blood.exec_sql(rec["sql"])
                        fstats["stmts"] += 1
                        if rec["args"][0] == "ok":
                            totals["stmts_ok"] += 1
                        else:
                            totals["stmts_err"] += 1
                        if rn != rb or (rn != 0 and en != eb):
                            fstats["diffs"] += 1
                            raise Problem(f"{path}:{rec['line']} STMT diff native=({rn},{en!r}) blood=({rb},{eb!r})")
                    elif rec["kind"] == "query":
                        types = rec["args"][0]
                        sort_mode = rec["args"][1] if len(rec["args"]) > 1 else "nosort"
                        label = rec["args"][2] if len(rec["args"]) > 2 else None
                        rn, pn = native.query_sql(rec["sql"])
                        rb, pb = blood.query_sql(rec["sql"])
                        fstats["queries"] += 1
                        totals["queries"] += 1
                        if rn != rb or pn != pb:
                            fstats["diffs"] += 1
                            raise Problem(f"{path}:{rec['line']} QUERY diff native={rn} blood={rb} sql={rec['sql'][:160]!r}")
                        if rb == 0:
                            ncols, rows = decode_rows(pb)
                            fstats["rows"] += len(rows)
                            fstats["cells"] += len(rows) * ncols
                            frows = [
                                [_format_cell_slt(t, v, types[c] if c < len(types) else "T")
                                 for c, (t, v) in enumerate(r)]
                                for r in rows
                            ]
                            if sort_mode == "rowsort":
                                frows.sort()
                            vals = [c for r in frows for c in r]
                            if sort_mode == "valuesort":
                                vals.sort()
                            if label is not None:
                                if label in labels:
                                    require(labels[label] == vals, f"{path}:{rec['line']} label mismatch")
                                else:
                                    labels[label] = vals
                            if rec["expected"]:
                                totals["slt_hash_checks"] += 1
                                m = HASH_RE.match(rec["expected"][0].strip()) if len(rec["expected"]) == 1 else None
                                if m:
                                    h = hashlib.md5("".join(v + "\n" for v in vals).encode("utf-8")).hexdigest()
                                    if len(vals) != int(m.group(1)) or h != m.group(2).lower():
                                        fstats["notes"] += 1
                                else:
                                    if vals != [x.strip() for x in rec["expected"]]:
                                        fstats["notes"] += 1
                        elif rec["expected"]:
                            fstats["notes"] += 1
                ns = native.elapsed - tn0
                bs = blood.elapsed - tb0
                totals["files"] += 1
                totals["rows"] += fstats["rows"]
                totals["cells"] += fstats["cells"]
                totals["slt_notes"] += fstats["notes"]
                totals["native_s"] += ns
                totals["blood_s"] += bs
                fstats["native_s"] = round(ns, 4)
                fstats["blood_s"] = round(bs, 4)
                fstats["ratio"] = round(bs / ns, 2) if ns > 0 else 0.0
                per_file.append(fstats)
                print(
                    f"[PASS] {path.name:28s} stmts={fstats['stmts']:5d} q={fstats['queries']:5d} "
                    f"rows={fstats['rows']:7d} diffs=0 notes={fstats['notes']} "
                    f"native={ns:.3f}s blood={bs:.3f}s ({fstats['ratio']:.2f}x)",
                    flush=True,
                )
        finally:
            native.close()
            blood.close()
    totals["native_s"] = round(totals["native_s"], 4)
    totals["blood_s"] = round(totals["blood_s"], 4)
    totals["ratio"] = round(totals["blood_s"] / totals["native_s"], 2) if totals["native_s"] > 0 else 0.0
    if use_ubsan:
        totals["native_sanitizer"] = "asan+ubsan"
    totals["per_file"] = per_file
    return totals


def suite_slt(src: Path, package: Path | None = None, pin: str = DEFAULT_SLT_PIN, *, ubsan: bool = False) -> dict:
    pkg = package or (PACKAGES / "sqlite")
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="sqlite-slt-pin-") as tmp:
        files = extract_slt_pin(pin, Path(tmp) / "corpus")
        res = run_slt_files(src, pkg, files, ubsan=ubsan)
    res["pin"] = pin
    return res


def run_benchmark(src: Path, package: Path, trials: int = 9) -> dict:
    """Paired compute-heavy SQLite benchmark (minimal IPC): Blood --opt 3 vs native clang -O3."""
    setup_sql = """
        CREATE TABLE orders(id INTEGER PRIMARY KEY, acct INT, region INT, amt REAL, tag TEXT);
        WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 20000)
        INSERT INTO orders SELECT n, (n * 73) % 500, (n * 19) % 16, ((n * 997) % 100000) / 100.0, printf('ord-%05d', n) FROM c;
        CREATE INDEX idx_orders_acct_amt ON orders(acct, amt);
        CREATE INDEX idx_orders_region ON orders(region, amt);
        ANALYZE;
    """
    workloads = {
        "bulk_insert_20k_and_index": ("S", setup_sql),
        "indexed_group_agg": ("Q", """
            SELECT region, acct % 10 AS bucket, COUNT(*), ROUND(SUM(amt), 2), ROUND(AVG(amt), 4), MIN(tag), MAX(tag)
            FROM orders WHERE amt BETWEEN 100.0 AND 900.0
            GROUP BY region, bucket HAVING COUNT(*) > 50 ORDER BY region, bucket
        """),
        "self_join_and_window": ("Q", """
            SELECT a.acct, a.id, ROUND(a.amt, 2),
                   ROW_NUMBER() OVER (PARTITION BY a.acct ORDER BY a.amt DESC, a.id ASC) AS rn,
                   ROUND(SUM(a.amt) OVER (PARTITION BY a.acct), 2) AS acct_tot
            FROM orders a JOIN orders b ON a.acct = b.acct AND b.id = a.id + 500
            WHERE a.acct < 100 ORDER BY a.acct, rn
        """),
        "recursive_cte_10k": ("Q", """
            WITH RECURSIVE r(n, s) AS (SELECT 1, 1 UNION ALL SELECT n + 1, (s * 1103515245 + 12345) & 2147483647 FROM r WHERE n < 10000)
            SELECT COUNT(*), SUM(s), MIN(s), MAX(s) FROM r
        """),
        "json_agg_and_parse": ("Q", """
            WITH j AS (
                SELECT region, json_group_array(json_object('id', id, 'amt', amt)) AS doc
                FROM orders WHERE id <= 2000 GROUP BY region
            )
            SELECT region, json_array_length(doc), json_extract(doc, '$[0].id'), json_extract(doc, '$[50].amt')
            FROM j ORDER BY region
        """),
        "update_delete_vacuum": ("S", """
            UPDATE orders SET amt = amt * 1.05 WHERE region % 3 = 0;
            DELETE FROM orders WHERE id % 4 = 0;
            VACUUM;
        """),
    }
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="sqlite-bench-") as tmp:
        native_exe, blood_exe = build_runners(src, package, Path(tmp), opt=3)
        blood_size = blood_exe.stat().st_size
        native_size = native_exe.stat().st_size
        results: dict[str, dict[str, list[float]]] = {k: {"native": [], "blood": []} for k in workloads}
        results["total_e2e"] = {"native": [], "blood": []}
        native = SqlProcess(native_exe, role="native")
        blood = SqlProcess(blood_exe, role="blood")
        try:
            for t in range(trials):
                order = ("native", "blood") if t % 2 == 0 else ("blood", "native")
                procs = {"native": native, "blood": blood}
                outputs: dict[str, dict[str, bytes]] = {"native": {}, "blood": {}}
                for side in order:
                    p = procs[side]
                    require(p.open_db() == 0, f"{side} open failed")
                    tot = 0.0
                    for wname, (kind, sql) in workloads.items():
                        t0 = time.perf_counter()
                        rc, pay = p.exec_sql(sql) if kind == "S" else p.query_sql(sql)
                        dt = time.perf_counter() - t0
                        require(rc == 0, f"{side} {wname} failed rc={rc}")
                        results[wname][side].append(dt * 1000.0)
                        outputs[side][wname] = pay
                        tot += dt * 1000.0
                    results["total_e2e"][side].append(tot)
                for wname in workloads:
                    require(outputs["native"][wname] == outputs["blood"][wname],
                            f"benchmark mismatch in {wname}")
        finally:
            native.close()
            blood.close()

    summary = {}
    for wname, data in results.items():
        nm = statistics.median(data["native"])
        bm = statistics.median(data["blood"])
        summary[wname] = {
            "native_ms": round(nm, 3),
            "blood_ms": round(bm, 3),
            "ratio": round(bm / nm, 2) if nm > 0 else 0.0,
        }
    return {
        "trials": trials,
        "native_binary_bytes": native_size,
        "blood_binary_bytes": blood_size,
        "workloads": summary,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--package", default=None, help="Path to translated sqlite or sqlite_fs package")
    ap.add_argument("--source", default=None, help="Override SQLite source pin from sources.lock.json")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--ubsan", action="store_true", help="Build native SQLite oracle with ASan+UBSan")
    ap.add_argument("--disk", action="store_true", help="Run native POSIX disk SQLite vs catalog/packages/sqlite_fs")
    ap.add_argument("--slt-pin", nargs="?", const=DEFAULT_SLT_PIN, default=None,
                    help=f"Run locked sqllogictest pin from sources.lock.json (default: {DEFAULT_SLT_PIN})")
    ap.add_argument("--slt-dir", help="Run all .test files recursively under this sqllogictest directory")
    ap.add_argument("--slt", nargs="*", help="Explicit .test files to run")
    ap.add_argument("--bench", action="store_true", help="Run paired compute-heavy SQLite benchmark")
    ap.add_argument("--trials", type=int, default=9)
    ns = ap.parse_args()
    use_ubsan = ubsan_enabled(ns.ubsan)
    recipe = Recipe("sqlite_fs" if ns.disk else "sqlite", ns.source)
    pkg = Path(ns.package) if ns.package else (PACKAGES / ("sqlite_fs" if ns.disk else "sqlite"))
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="sqlite-src-") as tmp:
        src = recipe.stage(Path(tmp) / "ref", translated=False)
        if ns.disk:
            res = suite_disk(src, pkg, full=ns.full, ubsan=use_ubsan)
            print(json.dumps(res, indent=2, sort_keys=True))
        elif ns.slt_pin:
            res = suite_slt(src, pkg, pin=ns.slt_pin, ubsan=use_ubsan)
            print(json.dumps({k: v for k, v in res.items() if k != "per_file"}, indent=2, sort_keys=True))
        elif ns.slt_dir or ns.slt:
            files = []
            if ns.slt_dir:
                files.extend(sorted(Path(ns.slt_dir).rglob("*.test")))
            if ns.slt:
                files.extend(Path(p) for p in ns.slt)
            res = run_slt_files(src, pkg, files, ubsan=use_ubsan)
            print(json.dumps({k: v for k, v in res.items() if k != "per_file"}, indent=2, sort_keys=True))
        elif ns.bench:
            print(json.dumps(run_benchmark(src, pkg, trials=ns.trials), indent=2, sort_keys=True))
        else:
            print(json.dumps(suite(src, pkg, full=ns.full, ubsan=use_ubsan), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

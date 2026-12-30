"""Compare metadata, pixels and compressed bytes in both directions via isolated C2R2 probes."""
import random
import struct
from harness import (
    Driver,
    NativeC2R2Driver,
    TAG_OK,
    compare,
    compare_c2r2_batches,
    ubsan_enabled,
)

SEED = 0x901C0DE
META = struct.Struct("<IIBB")

_QOI_NATIVE_C = r'''#include "c2r2_native.h"
#define QOI_NO_STDIO
#define QOI_IMPLEMENTATION
#include "qoi.h"

static uint32_t get_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static void handle(C2R2Out *out, uint32_t idx, uint32_t op, uint32_t arg,
                   const uint8_t *data, uint32_t dlen, void *ud) {
    (void)arg; (void)ud;
    if (op == 0) {
        if (dlen < 10) { c2r2_reply_host_error(out, idx, "short qoi pixel header"); return; }
        qoi_desc desc;
        desc.width = c2r2_get_u32_le(data);
        desc.height = c2r2_get_u32_le(data + 4);
        desc.channels = data[8];
        desc.colorspace = data[9];
        int n = 0;
        void *blob = qoi_encode(data + 10, &desc, &n);
        if (!blob || n <= 0) {
            c2r2_reply_host_error(out, idx, "native QOI encode failed");
        } else {
            c2r2_reply_ok(out, idx, blob, (size_t)n);
        }
        free(blob);
        return;
    }
    if (op == 1) {
        if (dlen >= 14) {
            uint64_t w = get_be32(data + 4), h = get_be32(data + 8);
            if (w * h > 4194304ULL) {
                c2r2_reply_host_error(out, idx, "invalid differential input exceeds bound");
                return;
            }
        }
        qoi_desc desc;
        memset(&desc, 0, sizeof(desc));
        void *pixels = qoi_decode(data, (int)dlen, &desc, 0);
        if (!pixels) {
            c2r2_reply_rejected(out, idx, NULL, 0);
            return;
        }
        size_t px_len = (size_t)desc.width * (size_t)desc.height * (size_t)desc.channels;
        uint8_t *res = (uint8_t *)malloc(10 + px_len);
        if (!res) { free(pixels); c2r2_reply_host_error(out, idx, "oom"); return; }
        c2r2_put_u32_le(res, desc.width);
        c2r2_put_u32_le(res + 4, desc.height);
        res[8] = desc.channels;
        res[9] = desc.colorspace;
        if (px_len > 0) memcpy(res + 10, pixels, px_len);
        c2r2_reply_ok(out, idx, res, 10 + px_len);
        free(res);
        free(pixels);
        return;
    }
    c2r2_reply_host_error(out, idx, "unknown qoi op");
}

int main(void) { return c2r2_run(handle, NULL, 1, NULL); }
'''


def pixels(i):
    rng = random.Random(SEED + i)
    w, h = [(1, 1), (62, 1), (63, 2), (127, 7), (257, 197)][i] if i < 5 else (
        rng.randrange(1, 61), rng.randrange(1, 46))
    c = 3 + (i & 1)
    if i % 5 == 0:
        data = rng.randbytes(c) * (w * h)
    elif i % 5 == 1:
        data = bytes(t % 256 for j in range(w * h) for t in [j, j + 1, j - 1, 255][:c])
    elif i % 5 == 2:
        colors = [rng.randbytes(c) for _ in range(8)]
        data = b"".join(rng.choice(colors) for _ in range(w * h))
    elif i % 5 == 3:
        data = bytes((j * 5 + k) % 256 for j in range(w * h) for k in range(c))
    else:
        data = rng.randbytes(w * h * c)
    return META.pack(w, h, c, (i >> 1) & 1) + data


def check(src, count=64, package=None):
    use_san = ubsan_enabled()
    with NativeC2R2Driver("qoi", _QOI_NATIVE_C, (), [f"-I{src}"], ubsan=use_san) as oracle:
        driver = Driver("qoi", package)
        identical = rejected = accepted = 0
        for start in range(0, count, 128):
            ids = list(range(start, min(start + 128, count)))
            raw = [pixels(i) for i in ids]
            native_blobs = oracle((0, 0, x) for x in raw)
            blood_blobs = driver((0, 0, x) for x in raw)
            cross = oracle((1, 0, b) for b in blood_blobs)
            reqs = []
            bad_positions = []
            for i, image, a, b, decoded in zip(ids, raw, native_blobs, blood_blobs, cross):
                compare("qoi-native", SEED + i, b, image, decoded)
                identical += a == b
                if i % 4 == 0:
                    bad = a[:i % 22]
                elif i % 4 == 1:
                    bad = b"!" + a[1:]
                elif i % 4 == 2:
                    bad = a[:12] + b"\x02" + a[13:]
                else:
                    bad = a[:-1]
                bad_positions.append(len(reqs))
                reqs.extend([(1, 0, bad), (1, 0, a), (1, 0, b)])
            nat_out, _ = compare_c2r2_batches(
                "qoi-blood", reqs,
                native_runner=oracle.run_batch, blood_runner=driver.run_batch,
                package="qoi", opt=driver.opt, repro_meta=driver.repro_metadata(),
            )
            for pos in bad_positions:
                if nat_out.responses[pos]["tag"] == TAG_OK:
                    accepted += 1
                else:
                    rejected += 1
        result = dict(seed=SEED, valid=count, malformed_rejected=rejected,
                      truncated_accepted=accepted, same_encoding=identical,
                      decode_checks=count * 4, mismatches=0)
        if use_san:
            result["native_sanitizer"] = oracle.sanitizer_mode
        return result


def suite(src, package, full):
    return dict(images=check(src, 2200 if full else 64, package))

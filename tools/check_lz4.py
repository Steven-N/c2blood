"""Native block interoperability via isolated C2R2 probes. No changes to the reference C unit."""
import hashlib
import random
from harness import (
    Driver,
    NativeC2R2Driver,
    TAG_OK,
    check_version,
    compare,
    compare_c2r2_batches,
    ubsan_enabled,
)

SEED = 0x1A4B10
SIZES = [0, 1, 2, 4, 5, 7, 11, 12, 13, 15, 16, 19, 32, 63, 256, 1024,
         4096, 32768, 65534, 65535, 65536, 65537, 65546, 65547, 65548, 131072,
         262144, 524288, 1048576]

_LZ4_NATIVE_C = r'''#include "c2r2_native.h"
#include "lz4.h"

static void handle(C2R2Out *out, uint32_t idx, uint32_t op, uint32_t arg,
                   const uint8_t *data, uint32_t dlen, void *ud) {
    (void)ud;
    if (op == 9) {
        const char *v = LZ4_versionString();
        c2r2_reply_ok(out, idx, v, strlen(v));
        return;
    }
    if (op == 0) {
        int bound = LZ4_compressBound((int)dlen);
        if (bound <= 0) { c2r2_reply_host_error(out, idx, "LZ4_compressBound failed"); return; }
        char *dst = (char *)malloc((size_t)bound);
        if (!dst) { c2r2_reply_host_error(out, idx, "oom"); return; }
        int n = LZ4_compress_default((const char *)data, dst, (int)dlen, bound);
        if (n <= 0) c2r2_reply_host_error(out, idx, "native compression failed");
        else c2r2_reply_ok(out, idx, dst, (size_t)n);
        free(dst);
        return;
    }
    if (op == 1 || op == 2) {
        size_t alloc = arg > 0 ? (size_t)arg : 1u;
        char *dst = (char *)malloc(alloc);
        if (!dst) { c2r2_reply_host_error(out, idx, "oom"); return; }
        int n = LZ4_decompress_safe((const char *)data, dst, (int)dlen, (int)arg);
        if (n < 0 || (op == 2 && (uint32_t)n != arg)) {
            c2r2_reply_rejected(out, idx, NULL, 0);
        } else {
            c2r2_reply_ok(out, idx, dst, (size_t)n);
        }
        free(dst);
        return;
    }
    c2r2_reply_host_error(out, idx, "unknown lz4 op");
}

int main(void) { return c2r2_run(handle, NULL, 1, NULL); }
'''


def raw_case(i):
    rng = random.Random(SEED + i)
    n = SIZES[i // 4] if i < len(SIZES) * 4 else rng.randrange(8193)
    if i % 4 == 0:
        return b"\x00" * n
    if i % 4 == 1:
        return rng.randbytes(n)
    if i % 4 == 2:
        motif = rng.randbytes(rng.randrange(1, 99))
        return (motif * (n // len(motif) + 1))[:n]
    return bytes(rng.randrange(8) for _ in range(n))


def check(src, count=128, package=None):
    use_san = ubsan_enabled()
    with NativeC2R2Driver("lz4", _LZ4_NATIVE_C, [src / "lib/lz4.c"],
                          [f"-I{src / 'lib'}"], ubsan=use_san) as ref:
        driver = Driver("lz4", package)
        native_ver = ref([(9, 0, b"")])[0]
        version = check_version(src / "lib/lz4.h", "LZ4", native_ver, driver)
        identical = invalid = extra = 0
        truncated = undersized = 0
        distinct = set()
        differences = []
        for start in range(0, count, 64):
            ids = list(range(start, min(start + 64, count)))
            inputs = [raw_case(i) for i in ids]
            c = ref((0, 0, x) for x in inputs)
            b = driver((0, 0, x) for x in inputs)
            # Cross-decode every Blood-compressed block via the isolated native C probe.
            cross = ref((1, len(x), bblock) for x, bblock in zip(inputs, b))
            tests = []
            for i, x, cblock, bblock, decoded in zip(ids, inputs, c, b, cross):
                distinct.add(hashlib.sha256(x).digest())
                identical += bblock == cblock
                if bblock != cblock:
                    differences.append(SEED + i)
                compare("block-native", SEED + i, bblock, x, decoded)
                tests.extend([(i, 2, len(x), cblock), (i, 2, len(x), bblock),
                              (i, 2, len(x) + 1, cblock)])
                if x:
                    undersized += 1
                    tests.append((i, 1, len(x) - 1, cblock))
                tests.append((i, 1, len(x), cblock[:-1]))
                tests.append((i, 2, len(x), cblock))
            reqs = [(op, cap, block) for _, op, cap, block in tests]
            nat_out, _ = compare_c2r2_batches(
                "lz4-blocks", reqs,
                native_runner=ref.run_batch, blood_runner=driver.run_batch,
                package="lz4", opt=driver.opt, repro_meta=driver.repro_metadata(),
            )
            for (i, op, cap, block), rec in zip(tests, nat_out.responses):
                if op == 1 and cap == len(raw_case(i)) and len(block) < len(c[i - start]):
                    truncated += rec["tag"] != TAG_OK
                extra += 1
        bad = [b"", b"\xff", b"\x00\x00", b"\xf0\xff", b"\x70a", b"\x10", b"\x01\x11"]
        bad_reqs = [(1, 256, x) for x in bad]
        nat_bad, _ = compare_c2r2_batches(
            "lz4-malformed", bad_reqs,
            native_runner=ref.run_batch, blood_runner=driver.run_batch,
            package="lz4", opt=driver.opt, repro_meta=driver.repro_metadata(),
        )
        invalid = sum(1 for rec in nat_bad.responses if rec["tag"] != TAG_OK)
        result = dict(
            verified_version=version, seed=SEED, valid=count, same_encoding=identical,
            different_encoding=count - identical, different_seeds=differences,
            distinct_payloads=len(distinct), malformed=invalid, wrong_size_rejected=count,
            undersized_rejected=undersized, truncated_rejected=truncated,
            truncated_accepted=count - truncated, other_malformed_accepted=len(bad) - invalid,
            expected_rejections=count + undersized + truncated + invalid,
            decode_checks=count + extra + len(bad), mismatches=0,
        )
        if use_san:
            result["native_sanitizer"] = ref.sanitizer_mode
        return result


def suite(src, package, full):
    from frame_oracle import check as frames
    return dict(blocks=check(src, 2400 if full else 128, package),
                frames=frames(src, 512 if full else 120, package))

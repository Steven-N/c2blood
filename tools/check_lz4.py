"""Native block interoperability. No changes to the reference C translation unit."""
import ctypes as ct
import hashlib
import random
from harness import Driver, check_version, compare, native, signature

SEED = 0x1A4B10
SIZES = [0, 1, 2, 4, 5, 7, 11, 12, 13, 15, 16, 19, 32, 63, 256, 1024,
         4096, 32768, 65534, 65535, 65536, 65537, 65546, 65547, 65548, 131072,
         262144, 524288, 1048576]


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


class Blocks:
    def __init__(self, lib):
        p, i = ct.c_void_p, ct.c_int
        self.bound = signature(lib, "LZ4_compressBound", i, i)
        self.encode = signature(lib, "LZ4_compress_default", i, p, p, i, i)
        self.decode = signature(lib, "LZ4_decompress_safe", i, p, p, i, i)

    def pack(self, data):
        out = ct.create_string_buffer(self.bound(len(data)))
        n = self.encode(data, out, len(data), len(out))
        if n <= 0:
            raise ValueError("native compression failed")
        return out.raw[:n]

    def unpack(self, block, cap):
        out = ct.create_string_buffer(max(1, cap))
        n = self.decode(block, out, len(block), cap)
        return None if n < 0 else out.raw[:n]


def check(src, count=128, package=None):
    lib = native("lz4", [src / "lib/lz4.c"])
    ref = Blocks(lib)
    driver = Driver("lz4", package)
    version = check_version(src / "lib/lz4.h", "LZ4",
                            signature(lib, "LZ4_versionString", ct.c_char_p)(), driver)
    identical = invalid = extra = 0
    truncated = undersized = 0
    distinct = set()
    differences = []
    for start in range(0, count, 64):
        ids = list(range(start, min(start + 64, count)))
        inputs = [raw_case(i) for i in ids]
        c = [ref.pack(x) for x in inputs]
        b = driver((0, 0, x) for x in inputs)
        tests = []
        for i, x, cblock, bblock in zip(ids, inputs, c, b):
            distinct.add(hashlib.sha256(x).digest())
            identical += bblock == cblock
            if bblock != cblock:
                differences.append(SEED+i)
            compare("block-native", SEED+i, bblock, x, ref.unpack(bblock, len(x)))
            tests.extend([(i, 2, len(x), cblock, x), (i, 2, len(x), bblock, x),
                          (i, 2, len(x)+1, cblock, None)])
            if x:
                short = ref.unpack(cblock, len(x)-1)
                compare("block-small-buffer", SEED+i, cblock, None, short)
                undersized += 1
                tests.append((i, 1, len(x)-1, cblock, short))
            partial = ref.unpack(cblock[:-1], len(x))
            truncated += partial is None
            tests.append((i, 1, len(x), cblock[:-1], partial))
            tests.append((i, 2, len(x), cblock, x))
        actual = driver((op, cap, block) for i, op, cap, block, expected in tests)
        for (i, op, cap, block, expected), got in zip(tests, actual):
            compare(f"block-{op}-{cap}", SEED+i, block, expected, got)
            extra += 1
    bad = [b"", b"\xff", b"\x00\x00", b"\xf0\xff", b"\x70a", b"\x10", b"\x01\x11"]
    for x, got in zip(bad, driver((1, 256, x) for x in bad)):
        compare("block-malformed", invalid, x, ref.unpack(x, 256), got)
        invalid += got is None
    return dict(verified_version=version, seed=SEED, valid=count, same_encoding=identical,
                different_encoding=count-identical, different_seeds=differences,
                distinct_payloads=len(distinct), malformed=invalid, wrong_size_rejected=count,
                undersized_rejected=undersized, truncated_rejected=truncated,
                truncated_accepted=count-truncated, other_malformed_accepted=len(bad)-invalid,
                expected_rejections=count+undersized+truncated+invalid,
                decode_checks=count+extra+len(bad), mismatches=0)


def suite(src, package, full):
    from frame_oracle import check as frames
    return dict(blocks=check(src, 2400 if full else 128, package),
                frames=frames(src, 512 if full else 120, package))

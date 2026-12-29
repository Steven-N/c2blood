"""LZ4 frame cross-decoding, checksum failures, and a pinned native fixture."""
import ctypes as ct
from pathlib import Path
import tempfile
from common import BUILD, ROOT, Problem
from harness import Driver, check_version, compare, native, signature
from check_lz4 import raw_case, SEED
from inputs import Recipe, require

FIXTURE = ROOT / "tests/fixtures/independent.lz4"
SAMPLE = b"native frame from LZ4 1.10.0\n" * 47 + bytes(range(256))


class Pref(ct.Structure):
    _fields_ = [("block_size", ct.c_int), ("block_mode", ct.c_int),
                ("content_checksum", ct.c_int), ("frame_type", ct.c_int),
                ("size", ct.c_uint64), ("dict", ct.c_uint), ("block_checksum", ct.c_int),
                ("level", ct.c_int), ("autoflush", ct.c_uint), ("speed", ct.c_uint),
                ("reserved", ct.c_uint * 3)]


class Frames:
    def __init__(self, src):
        lib = native("lz4frame", [src / f"lib/{name}.c" for name in
                                  ("lz4", "lz4hc", "xxhash", "lz4frame")])
        p, z, u = ct.c_void_p, ct.c_size_t, ct.c_uint
        self.version = signature(lib, "LZ4_versionString", ct.c_char_p)()
        self.bound = signature(lib, "LZ4F_compressFrameBound", z, z, p)
        self.encode = signature(lib, "LZ4F_compressFrame", z, p, z, p, z, p)
        self.new = signature(lib, "LZ4F_createDecompressionContext", z, ct.POINTER(p), u)
        self.free = signature(lib, "LZ4F_freeDecompressionContext", z, p)
        self.error = signature(lib, "LZ4F_isError", u, z)
        self.decode = signature(lib, "LZ4F_decompress", z, p, p, ct.POINTER(z), p, ct.POINTER(z), p)

    def pack(self, data, index=0):
        pref = Pref(4 + index % 4, index % 2, 1, 0, len(data), 0, 1, 0)
        cap = self.bound(len(data), ct.byref(pref))
        require(not self.error(cap), "frame bound failed")
        out = ct.create_string_buffer(cap)
        n = self.encode(out, cap, data, len(data), ct.byref(pref))
        require(not self.error(n), "native frame encoding failed")
        return out.raw[:n]

    def unpack(self, frame, limit):
        ctx = ct.c_void_p()
        require(not self.error(self.new(ct.byref(ctx), 100)), "native frame create failed")
        try:
            n = ct.c_size_t(limit + 1)
            used = ct.c_size_t(len(frame))
            out = ct.create_string_buffer(n.value)
            status = self.decode(ctx, out, ct.byref(n), frame, ct.byref(used), None)
            if status or used.value != len(frame) or n.value > limit:
                return None
            return out.raw[:n.value]
        finally:
            self.free(ctx)


def check(src, count=48, package=None):
    ref = Frames(src)
    driver = Driver("lz4", package)
    version = check_version(src / "lib/lz4.h", "LZ4", ref.version, driver)
    fixture = FIXTURE.read_bytes()
    compare("fixture-native", 0, fixture, SAMPLE, ref.unpack(fixture, len(SAMPLE)))
    compare("fixture-blood", 0, fixture, SAMPLE, driver([(4, len(SAMPLE), fixture)])[0])
    invalid = checked = 0
    for start in range(0, count, 36):
        ids = list(range(start, min(start+36, count)))
        raw = [raw_case(i) for i in ids]
        c = [ref.pack(x, i) for i, x in zip(ids, raw)]
        encoded = driver((3, (1 if i < 16 else [257, 4013, 65537][i % 3]), x) for i, x in zip(ids, raw))
        cases = []
        for i, x, a, b in zip(ids, raw, c, encoded):
            require(b and b[4] & 0x14 == 0x14, f"frame {i} missing checksums")
            compare("frame-native", SEED+i, b, x, ref.unpack(b, len(x)))
            # Check the header, block checksum (when present) and content checksum.
            broken = [a[:-1], a[:6] + bytes([a[6] ^ 1]) + a[7:],
                      a[:-1] + bytes([a[-1] ^ 1])]
            if x:
                broken.append(a[:-9] + bytes([a[-9] ^ 1]) + a[-8:])
            for block in broken:
                require(ref.unpack(block, len(x)) is None, f"native accepted damaged case {i}")
                cases.append((i, len(x), block, None))
                invalid += 1
            if x:
                cases.append((i, len(x)-1, a, None))
                invalid += 1
            cases.extend([(i, len(x), a, x), (i, len(x), b, x)])
        results = driver((4, cap, b) for i, cap, b, expected in cases)
        for (i, cap, block, expected), got in zip(cases, results):
            compare(f"frame-blood-{cap}", SEED+i, block, expected, got)
        checked += len(cases)+len(raw)
    return dict(verified_version=version, seed=SEED, valid=count, invalid=invalid, decode_checks=checked+2,
                fixture="independent.lz4", mismatches=0)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=BUILD) as td:
        root = Recipe("lz4").stage(Path(td)/"src", translated=False)
        data = Frames(root).pack(SAMPLE)
        if FIXTURE.exists():
            require(data == FIXTURE.read_bytes(), "native fixture differs")
        else:
            with FIXTURE.open("xb") as out:
                out.write(data)
        print(check(root))

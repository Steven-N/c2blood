"""Compare metadata, pixels and compressed bytes in both directions."""
import ctypes as ct
import random
import struct
from harness import Driver, compare, native, signature

SEED = 0x901C0DE
META = struct.Struct("<IIBB")


class Info(ct.Structure):
    _fields_ = [("width", ct.c_uint), ("height", ct.c_uint),
                ("channels", ct.c_ubyte), ("colorspace", ct.c_ubyte)]


class Images:
    def __init__(self, src):
        lib = native("qoi", [src / "qoi.h"], ["-x", "c", "-DQOI_NO_STDIO", "-DQOI_IMPLEMENTATION"])
        p, i = ct.c_void_p, ct.c_int
        self.encode = signature(lib, "qoi_encode", p, p, ct.POINTER(Info), ct.POINTER(i))
        self.decode = signature(lib, "qoi_decode", p, p, i, ct.POINTER(Info), i)
        self.free = signature(ct.CDLL(None), "free", None, p)

    def pack(self, image):
        desc = Info(*META.unpack_from(image))
        n = ct.c_int()
        blob = self.encode(image[10:], ct.byref(desc), ct.byref(n))
        if not blob:
            raise ValueError("native QOI encode failed")
        try:
            return ct.string_at(blob, n.value)
        finally:
            self.free(blob)

    def unpack(self, encoded):
        if len(encoded) >= 14:
            w, h = struct.unpack_from(">II", encoded, 4)
            if w * h > 4194304:
                raise ValueError("invalid differential input exceeds bound")
        desc = Info()
        pixels = self.decode(encoded, len(encoded), ct.byref(desc), 0)
        if not pixels:
            return None
        try:
            w, h, c = desc.width, desc.height, desc.channels
            return META.pack(w, h, c, desc.colorspace) + ct.string_at(pixels, w * h * c)
        finally:
            self.free(pixels)


def pixels(i):
    rng = random.Random(SEED + i)
    w, h = [(1, 1), (62, 1), (63, 2), (127, 7), (257, 197)][i] if i < 5 else (
        rng.randrange(1, 61), rng.randrange(1, 46))
    c = 3 + (i & 1)
    if i % 5 == 0:
        data = rng.randbytes(c) * (w * h)
    elif i % 5 == 1:
        data = bytes(t % 256 for j in range(w*h) for t in [j, j+1, j-1, 255][:c])
    elif i % 5 == 2:
        colors = [rng.randbytes(c) for _ in range(8)]
        data = b"".join(rng.choice(colors) for _ in range(w*h))
    elif i % 5 == 3:
        data = bytes((j*5 + k) % 256 for j in range(w*h) for k in range(c))
    else:
        data = rng.randbytes(w*h*c)
    return META.pack(w, h, c, (i >> 1) & 1) + data


def check(src, count=64, package=None):
    oracle = Images(src)
    driver = Driver("qoi", package)
    identical = rejected = accepted = 0
    for start in range(0, count, 128):
        ids = list(range(start, min(start + 128, count)))
        raw = [pixels(i) for i in ids]
        native_blobs = [oracle.pack(x) for x in raw]
        blood_blobs = driver((0, 0, x) for x in raw)
        cases = []
        for i, image, a, b in zip(ids, raw, native_blobs, blood_blobs):
            compare("qoi-native", SEED+i, b, image, oracle.unpack(b))
            identical += a == b
            # Keep sizes defined and bounded. The reference permits missing
            # stream data once the minimum header+padding is present.
            if i % 4 == 0:
                bad = a[:i % 22]
            elif i % 4 == 1:
                bad = b"!" + a[1:]
            elif i % 4 == 2:
                bad = a[:12] + b"\x02" + a[13:]
            else:
                bad = a[:-1]
            expected = oracle.unpack(bad)
            rejected += expected is None
            accepted += expected is not None
            cases.extend([(i, bad, expected), (i, a, image), (i, b, image)])
        replies = driver((1, 0, x) for _, x, _ in cases)
        for (i, x, expected), got in zip(cases, replies):
            compare("qoi-blood", SEED+i, x, expected, got)
    return dict(seed=SEED, valid=count, malformed_rejected=rejected,
                truncated_accepted=accepted, same_encoding=identical,
                decode_checks=count*4, mismatches=0)


def suite(src, package, full):
    return dict(images=check(src, 2200 if full else 64, package))

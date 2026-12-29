"""Exact native coordinates and an independent bounds/overlap check."""
import ctypes as ct
import random
import struct
from harness import Driver, native, signature, compare

SEED = 0xA71A5
PAIR = struct.Struct("<II")


class Rect(ct.Structure):
    _fields_ = [(s, ct.c_int) for s in ("id", "w", "h", "x", "y", "packed")]


class Node(ct.Structure):
    _fields_ = [("x", ct.c_int), ("y", ct.c_int), ("next", ct.c_void_p)]


class Context(ct.Structure):
    _fields_ = [(s, ct.c_int) for s in ("w", "h", "align", "init", "mode", "count")] + [
        ("active", ct.c_void_p), ("free", ct.c_void_p), ("extra", Node * 2)]


def case(idx):
    rng = random.Random(SEED + idx)
    if idx < 7:
        return [(1, 1, []), (1, 1, [(0, 0), (0, 1), (1, 0)]),
                (1, 1, [(1, 1), (1, 1)]), (32767, 32767, [(32767, 32767), (5, 8)]),
                (31, 12, [(16, 4), (6, 5), (17, 7), (13, 5), (3, 31)]),
                (8, 8, [(32767, 32767), (8, 9)]), (128, 64, [(2, 1)] * 4096)][idx]
    w, h = rng.randint(1, 512), rng.randint(1, 512)
    n = rng.randint(2, 59)
    if idx % 5 == 0:
        sizes = [(rng.randrange(w + 10), rng.randrange(h + 10)) for _ in range(n)]
    elif idx % 5 == 1:
        sizes = [(rng.randint(1, w), 1)] * n
    else:
        sizes = [(rng.randrange(1 + w // 4), rng.randrange(1 + h // 4)) for _ in range(n)]
    return w, h, sizes


def validate(label, w, h, sizes, result, payload):
    placed = []
    complete = True
    for idx, (a, b) in enumerate(sizes):
        x, y = PAIR.unpack_from(result, 1 + idx * PAIR.size)
        if x == y == 0xffffffff:
            complete = False
        elif a and b:
            compare("atlas-bounds", label, payload, True, x+a <= w and y+b <= h)
            placed.append((x, y, x+a, y+b))
        else:
            compare("atlas-empty", label, payload, (0, 0), (x, y))
    active = []
    for x, y, right, bottom in sorted(placed):
        active = [(r, t, b) for r, t, b in active if r > x]
        compare("atlas-overlap", label, payload, True,
                all(y >= b or t >= bottom for _, t, b in active))
        active.append((right, y, bottom))
    compare("atlas-complete", label, payload, int(complete), result[0])
    return complete


def suite(src, package, full):
    lib = native("atlas", [src / "stb_rect_pack.h"], ["-x", "c", "-DSTB_RECT_PACK_IMPLEMENTATION=1"])
    ctx, i = ct.POINTER(Context), ct.c_int
    init = signature(lib, "stbrp_init_target", None, ctx, i, i, ct.POINTER(Node), i)
    heuristic = signature(lib, "stbrp_setup_heuristic", None, ctx, i)
    pack = signature(lib, "stbrp_pack_rects", i, ctx, ct.POINTER(Rect), i)
    count = 1280 if full else 40
    inputs, expected = [], []
    for idx in range(count):
        w, h, sizes = case(idx)
        data = PAIR.pack(w, h) + b''.join(PAIR.pack(*v) for v in sizes)
        for mode in (0, 1):
            context = Context()
            nodes = (Node * w)()
            init(ct.byref(context), w, h, nodes, w)
            heuristic(ct.byref(context), mode)
            rects = (Rect * max(len(sizes), 1))()
            for j, (width, height) in enumerate(sizes):
                rects[j] = Rect(j, width, height, 0, 0, 0)
            ok = pack(ct.byref(context), rects, len(sizes))
            coords = b''.join(PAIR.pack(r.x, r.y) if r.packed else b'\xff' * 8
                              for r in rects[:len(sizes)])
            inputs.append((mode, 0, data))
            expected.append(bytes([ok]) + coords)
    results = Driver("atlas", package)(inputs)
    complete = 0
    for n, (record, want, got) in enumerate(zip(inputs, expected, results)):
        label = f"{SEED+n//2}-{n%2}"
        compare("atlas", label, record[2], want, got)
        complete += validate(label, *case(n//2), got, record[2])
    return dict(layouts=dict(seed=SEED, targets=count, modes=2, complete=complete,
                            partial=2*count-complete, comparisons=len(results), mismatches=0))

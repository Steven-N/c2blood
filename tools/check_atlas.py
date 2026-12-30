"""Exact native coordinates and an independent bounds/overlap check via isolated C2R2 probes."""
import random
import struct
from harness import (
    Driver,
    NativeC2R2Driver,
    compare,
    compare_c2r2_batches,
    ubsan_enabled,
)

SEED = 0xA71A5
PAIR = struct.Struct("<II")

_ATLAS_NATIVE_C = r'''#include "c2r2_native.h"
#define STB_RECT_PACK_IMPLEMENTATION 1
#include "stb_rect_pack.h"

static void handle(C2R2Out *out, uint32_t idx, uint32_t op, uint32_t arg,
                   const uint8_t *data, uint32_t dlen, void *ud) {
    (void)arg; (void)ud;
    if (dlen < 8 || ((dlen - 8) % 8) != 0) {
        c2r2_reply_host_error(out, idx, "invalid atlas input length");
        return;
    }
    int w = (int)c2r2_get_u32_le(data);
    int h = (int)c2r2_get_u32_le(data + 4);
    size_t n = (size_t)(dlen - 8) / 8u;
    stbrp_context ctx;
    stbrp_node *nodes = (stbrp_node *)calloc(w > 0 ? (size_t)w : 1u, sizeof(stbrp_node));
    stbrp_rect *rects = (stbrp_rect *)calloc(n > 0 ? n : 1u, sizeof(stbrp_rect));
    if (!nodes || !rects) { free(nodes); free(rects); c2r2_reply_host_error(out, idx, "oom"); return; }
    stbrp_init_target(&ctx, w, h, nodes, w);
    stbrp_setup_heuristic(&ctx, (int)op);
    for (size_t j = 0; j < n; j++) {
        rects[j].id = (int)j;
        rects[j].w = (stbrp_coord)c2r2_get_u32_le(data + 8 + j * 8);
        rects[j].h = (stbrp_coord)c2r2_get_u32_le(data + 12 + j * 8);
    }
    int ok = stbrp_pack_rects(&ctx, rects, (int)n);
    size_t rlen = 1u + n * 8u;
    uint8_t *res = (uint8_t *)malloc(rlen);
    if (!res) { free(nodes); free(rects); c2r2_reply_host_error(out, idx, "oom"); return; }
    res[0] = (uint8_t)(ok & 0xff);
    for (size_t j = 0; j < n; j++) {
        if (rects[j].was_packed) {
            c2r2_put_u32_le(res + 1 + j * 8, (uint32_t)rects[j].x);
            c2r2_put_u32_le(res + 5 + j * 8, (uint32_t)rects[j].y);
        } else {
            c2r2_put_u32_le(res + 1 + j * 8, 0xffffffffu);
            c2r2_put_u32_le(res + 5 + j * 8, 0xffffffffu);
        }
    }
    c2r2_reply_ok(out, idx, res, rlen);
    free(res);
    free(nodes);
    free(rects);
}

int main(void) { return c2r2_run(handle, NULL, 1, NULL); }
'''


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
            compare("atlas-bounds", label, payload, True, x + a <= w and y + b <= h)
            placed.append((x, y, x + a, y + b))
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
    use_san = ubsan_enabled()
    count = 1280 if full else 40
    inputs = []
    for idx in range(count):
        w, h, sizes = case(idx)
        data = PAIR.pack(w, h) + b"".join(PAIR.pack(*v) for v in sizes)
        for mode in (0, 1):
            inputs.append((mode, 0, data))

    with NativeC2R2Driver("atlas", _ATLAS_NATIVE_C, (), [f"-I{src}"], ubsan=use_san) as ref:
        driver = Driver("atlas", package)
        _, blood_out = compare_c2r2_batches(
            "atlas", inputs,
            native_runner=ref.run_batch, blood_runner=driver.run_batch,
            package="atlas", opt=driver.opt, repro_meta=driver.repro_metadata(),
        )
        complete = 0
        for n, (record, rec) in enumerate(zip(inputs, blood_out.responses)):
            label = f"{SEED + n // 2}-{n % 2}"
            complete += validate(label, *case(n // 2), rec["payload"], record[2])
        layouts = dict(seed=SEED, targets=count, modes=2, complete=complete,
                       partial=2 * count - complete, comparisons=len(blood_out.responses), mismatches=0)
        if use_san:
            layouts["native_sanitizer"] = ref.sanitizer_mode
        return dict(layouts=layouts)

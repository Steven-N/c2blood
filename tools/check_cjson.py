"""Cross-check every type, key, binary64 value and printed byte via isolated C2R2 probes."""
import json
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

SEED = 0xC05019

_CJSON_NATIVE_C = r'''#include "c2r2_native.h"
#include "cJSON.h"

typedef struct { uint8_t *data; size_t len; size_t cap; } Buf;

static void buf_push(Buf *b, const void *src, size_t n) {
    if (n == 0) return;
    if (b->len + n > b->cap) {
        size_t nc = b->cap ? b->cap * 2 : 1024;
        while (nc < b->len + n) nc *= 2;
        uint8_t *nb = (uint8_t *)realloc(b->data, nc);
        if (!nb) _Exit(11);
        b->data = nb; b->cap = nc;
    }
    memcpy(b->data + b->len, src, n);
    b->len += n;
}

static void buf_u8(Buf *b, uint8_t v) { buf_push(b, &v, 1); }

static void buf_field(Buf *b, const char *s) {
    size_t n = s ? strlen(s) : 0;
    uint8_t le[4];
    c2r2_put_u32_le(le, (uint32_t)n);
    buf_push(b, le, 4);
    if (n > 0) buf_push(b, s, n);
}

static void inspect_node(Buf *b, const cJSON *n) {
    uint8_t tag = (uint8_t)(n->type & 255);
    buf_u8(b, tag);
    if (tag == 8) {
        uint64_t bits = 0;
        memcpy(&bits, &n->valuedouble, 8);
        uint8_t le[8];
        c2r2_put_u64_le(le, bits);
        buf_push(b, le, 8);
    } else if (tag == 16) {
        buf_field(b, n->valuestring);
    } else if (tag == 32 || tag == 64) {
        for (const cJSON *item = n->child; item; item = item->next) {
            if (tag == 64) buf_field(b, item->string);
            inspect_node(b, item);
        }
        buf_u8(b, 0);
    }
}

static void handle(C2R2Out *out, uint32_t idx, uint32_t op, uint32_t arg,
                   const uint8_t *data, uint32_t dlen, void *ud) {
    (void)arg; (void)ud;
    if (op == 9) {
        const char *v = cJSON_Version();
        c2r2_reply_ok(out, idx, v, strlen(v));
        return;
    }
    if (op == 0) {
        char *text = (char *)malloc((size_t)dlen + 1);
        if (!text) { c2r2_reply_host_error(out, idx, "oom"); return; }
        if (dlen > 0) memcpy(text, data, dlen);
        text[dlen] = '\0';
        cJSON *node = cJSON_ParseWithLengthOpts(text, (size_t)dlen + 1, NULL, 1);
        free(text);
        if (!node) {
            c2r2_reply_rejected(out, idx, NULL, 0);
            return;
        }
        char *printed = cJSON_PrintUnformatted(node);
        if (!printed) {
            cJSON_Delete(node);
            c2r2_reply_host_error(out, idx, "cJSON_PrintUnformatted failed");
            return;
        }
        Buf b = {NULL, 0, 0};
        inspect_node(&b, node);
        buf_field(&b, printed);
        c2r2_reply_ok(out, idx, b.data, b.len);
        free(b.data);
        cJSON_free(printed);
        cJSON_Delete(node);
        return;
    }
    c2r2_reply_host_error(out, idx, "unknown cjson op");
}

int main(void) { return c2r2_run(handle, NULL, 1, NULL); }
'''


def corpus(count):
    rng = random.Random(SEED)
    symbols = 'a!éβ☀🌍𐀀絵𝄞ㄅ\t\b\r\n\\/" '
    def word():
        return "".join(rng.choices(symbols, k=rng.randrange(20)))
    def tree(depth):
        t = rng.randrange(8 if depth else 6)
        if t < 2:
            return rng.choice([None, True, False])
        if t < 4:
            return word()
        if t == 4:
            return rng.randrange(-2**53, 2**53)
        if t == 5:
            return rng.uniform(-1.0, 1.0) * 10.0 ** rng.randrange(-295, 296)
        if t == 6:
            return [tree(depth - 1) for _ in range(rng.randrange(7))]
        return {word(): tree(depth - 1) for _ in range(rng.randrange(6))}
    fixed = [b'null', b' true \n', b'-0', b'0.001', b'1.2e-5', b'1.2345678901234567',
             b'9007199254740993', b'1.7976931348623157e308', b'5e-324', b'1e-500', b'1e309', b'-1e309',
             b'\xef\xbb\xbf[true]', b'{"a":1,"a":2,"A":3}', b'"\\ud83c\\udf0d"',
             b'"\\\\u0000"', b'[' * 64 + b'0' + b']' * 64, b'{"":[[],{},{}]}']
    invalid = [b'', b' ', b'[0,]', b'{"a":null', b'[] false', b'"\\uD800"', b'"\\uDC00"',
               b'"\\uDC00\\uD800"', b'1e+', b'{"unfinished":', b'trueX', b'"\\"', b'[}',
               b'[' * 65 + b'0' + b']' * 65, b'"\\x00"']
    seen = set()
    for i in range(count):
        data = fixed[i] if i < len(fixed) else json.dumps(
            tree(5), ensure_ascii=i % 2 == 0, indent=2 if i % 7 == 0 else None).encode()
        while data in seen:
            data = b'[' + data + b',' + str(i).encode() + b']'
        seen.add(data)
        bad = invalid[i] if i < len(invalid) else (
            b'{"partial":[' + data + b',null' if i % 2 else data + b'#')
        # A successful parse must also work immediately after any failure.
        yield bad
        yield data


def check(src, count=80, package=None):
    use_san = ubsan_enabled()
    with NativeC2R2Driver("cjson", _CJSON_NATIVE_C, [src / "cJSON.c"],
                          [f"-I{src}", "-DCJSON_NESTING_LIMIT=64"], ubsan=use_san) as ref:
        driver = Driver("cjson", package)
        native_ver = ref([(9, 0, b"")])[0]
        version = check_version(src / "cJSON.h", "CJSON", native_ver, driver)
        cases = list(corpus(count))
        if len(set(cases)) != len(cases):
            raise ValueError("duplicate JSON case")
        reqs = [(0, 0, line) for line in cases]
        nat_out, _ = compare_c2r2_batches(
            "cjson", reqs,
            native_runner=ref.run_batch, blood_runner=driver.run_batch,
            package="cjson", opt=driver.opt, repro_meta=driver.repro_metadata(),
        )
        for i, (line, rec) in enumerate(zip(cases, nat_out.responses)):
            accepted = rec["tag"] == TAG_OK
            if accepted != bool(i % 2):
                compare("cjson-fixture", f"{SEED}-{i}", line, bool(i % 2), accepted)
        result = dict(
            verified_version=version, distinct=len(set(cases)), seed=SEED,
            valid=count, invalid=count, mismatches=0,
            comparison="ordered tree, keys, binary64 bits, compact UTF-8",
        )
        if use_san:
            result["native_sanitizer"] = ref.sanitizer_mode
        return result


def suite(src, package, full):
    return dict(trees=check(src, 2500 if full else 80, package))

"""Cross-check every type, key, binary64 value and printed byte against upstream C."""
import ctypes as ct
import json
import random
import struct
from harness import Driver, check_version, compare, native, signature

SEED = 0xC05019


class Node(ct.Structure):
    pass


Ptr = ct.POINTER(Node)
Node._fields_ = [("next", Ptr), ("prev", Ptr), ("child", Ptr), ("kind", ct.c_int),
                 ("text", ct.c_char_p), ("integer", ct.c_int), ("double", ct.c_double),
                 ("key", ct.c_char_p)]


def field(text):
    return struct.pack("<I", len(text)) + text


def inspect(p):
    n = p.contents
    tag = n.kind & 255
    data = bytearray([tag])
    if tag == 8:
        data += struct.pack("<d", n.double)
    if tag == 16:
        data += field(n.text)
    if tag in (32, 64):
        item = n.child
        while item:
            if tag == 64:
                data += field(item.contents.key)
            data += inspect(item)
            item = item.contents.next
        data.append(0)
    return bytes(data)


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
    lib = native("cjson", [src / "cJSON.c"], ["-DCJSON_NESTING_LIMIT=64"])
    parse = signature(lib, "cJSON_ParseWithLengthOpts", Ptr, ct.c_char_p, ct.c_size_t,
                      ct.c_void_p, ct.c_int)
    delete = signature(lib, "cJSON_Delete", None, Ptr)
    compact = signature(lib, "cJSON_PrintUnformatted", ct.c_void_p, Ptr)
    release = signature(lib, "cJSON_free", None, ct.c_void_p)
    driver = Driver("cjson", package)
    version = check_version(src / "cJSON.h", "CJSON",
                            signature(lib, "cJSON_Version", ct.c_char_p)(), driver)
    cases = list(corpus(count))
    if len(set(cases)) != len(cases):
        raise ValueError("duplicate JSON case")
    replies = driver((0, 0, line) for line in cases)
    for i, (line, reply) in enumerate(zip(cases, replies)):
        node = parse(line, len(line) + 1, None, 1)
        if bool(node) != bool(i % 2):
            compare("cjson-fixture", f"{SEED}-{i}", line, bool(i % 2), bool(node))
        expected = None
        if node:
            printed = compact(node)
            try:
                expected = inspect(node) + field(ct.string_at(printed))
            finally:
                release(printed)
                delete(node)
        compare("cjson", f"{SEED}-{i}", line, expected, reply)
    return dict(verified_version=version, distinct=len(set(cases)), seed=SEED, valid=count, invalid=count, mismatches=0,
                comparison="ordered tree, keys, binary64 bits, compact UTF-8")


def suite(src, package, full):
    return dict(trees=check(src, 2500 if full else 80, package))

#!/usr/bin/env python3
"""Declarative oracle.json v1 validator and deterministic boundary harness generator."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
from typing import Any, Mapping, Sequence

ORACLE_SCHEMA = 1

# Consolidated §3.6 oracle error codes
E_ORACLE = "E_ORACLE"
E_ORACLE_NO_LENGTH = "E_ORACLE_NO_LENGTH"
E_ORACLE_UNSUPPORTED_TYPE = "E_ORACLE_UNSUPPORTED_TYPE"
E_ORACLE_UNSUPPORTED_LENGTH = "E_ORACLE_UNSUPPORTED_LENGTH"
E_ORACLE_BAD_DIRECTION = "E_ORACLE_BAD_DIRECTION"
E_ORACLE_OWNERSHIP = "E_ORACLE_OWNERSHIP"
E_ORACLE_BAD_ALIAS = "E_ORACLE_BAD_ALIAS"
E_ORACLE_CONFLICT = "E_ORACLE_CONFLICT"
E_ORACLE_AMBIGUOUS = "E_ORACLE_AMBIGUOUS"

ALL_ERROR_CODES = (
    E_ORACLE,
    E_ORACLE_NO_LENGTH,
    E_ORACLE_UNSUPPORTED_TYPE,
    E_ORACLE_UNSUPPORTED_LENGTH,
    E_ORACLE_BAD_DIRECTION,
    E_ORACLE_OWNERSHIP,
    E_ORACLE_BAD_ALIAS,
    E_ORACLE_CONFLICT,
    E_ORACLE_AMBIGUOUS,
)

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MAX_BUFFER_BYTES = 64 * 1024 * 1024

_TOP_KEYS = {"schema", "cross_check", "functions"}
_CROSS_CHECK_KEYS = {"mode", "functions"}
_FN_KEYS = {"params", "returns", "variadic", "header", "error_when", "cases"}
_PARAM_DECL_KEYS = {"name", "type"}
_CASE_KEYS = {"id", "args", "result", "errno"}
_ARG_KEYS = {
    "name",
    "type",
    "direction",
    "length",
    "nullable",
    "ownership",
    "alias",
    "valid_on_error",
    "value",
}
_RESULT_KEYS = {"type", "length", "nullable", "ownership", "valid_on_error"}
_LENGTH_KEYS = {"bytes", "elements", "param", "c_string", "max_bytes"}
_UNSUPPORTED_LENGTH_KEYS = {"from_return", "output_param", "expr", "runtime", "out_param"}
_ERROR_WHEN_KEYS = {"return_eq", "return_ne", "return_lt", "return_null"}

_DIRECTIONS = {"in", "out", "inout"}
_PTR_OWNERSHIPS = {"caller", "callee", "borrowed"}
_ERRNO_MODES = {"ignore", "compare", "zero"}
_CROSS_MODES = {"boundary", "trace"}

# Scalar C type normalization on wasm32-ilp32-ld64-v1
_SCALAR_MAP: dict[str, tuple[str, int, str, str]] = {
    # canonical_c: (norm_kind, byte_width, c_type, blood_type)
    "void": ("void", 0, "void", "()"),
    "_Bool": ("u8", 1, "uint8_t", "u8"),
    "bool": ("u8", 1, "uint8_t", "u8"),
    "char": ("i8", 1, "int8_t", "i8"),
    "signed char": ("i8", 1, "int8_t", "i8"),
    "int8_t": ("i8", 1, "int8_t", "i8"),
    "unsigned char": ("u8", 1, "uint8_t", "u8"),
    "uint8_t": ("u8", 1, "uint8_t", "u8"),
    "short": ("i16", 2, "int16_t", "i16"),
    "short int": ("i16", 2, "int16_t", "i16"),
    "signed short": ("i16", 2, "int16_t", "i16"),
    "signed short int": ("i16", 2, "int16_t", "i16"),
    "int16_t": ("i16", 2, "int16_t", "i16"),
    "unsigned short": ("u16", 2, "uint16_t", "u16"),
    "unsigned short int": ("u16", 2, "uint16_t", "u16"),
    "uint16_t": ("u16", 2, "uint16_t", "u16"),
    "int": ("i32", 4, "int32_t", "i32"),
    "signed": ("i32", 4, "int32_t", "i32"),
    "signed int": ("i32", 4, "int32_t", "i32"),
    "long": ("i32", 4, "int32_t", "i32"),
    "long int": ("i32", 4, "int32_t", "i32"),
    "signed long": ("i32", 4, "int32_t", "i32"),
    "signed long int": ("i32", 4, "int32_t", "i32"),
    "int32_t": ("i32", 4, "int32_t", "i32"),
    "ptrdiff_t": ("i32", 4, "int32_t", "i32"),
    "ssize_t": ("i32", 4, "int32_t", "i32"),
    "unsigned": ("u32", 4, "uint32_t", "u32"),
    "unsigned int": ("u32", 4, "uint32_t", "u32"),
    "unsigned long": ("u32", 4, "uint32_t", "u32"),
    "unsigned long int": ("u32", 4, "uint32_t", "u32"),
    "uint32_t": ("u32", 4, "uint32_t", "u32"),
    "size_t": ("u32", 4, "uint32_t", "u32"),
    "long long": ("i64", 8, "int64_t", "i64"),
    "long long int": ("i64", 8, "int64_t", "i64"),
    "signed long long": ("i64", 8, "int64_t", "i64"),
    "signed long long int": ("i64", 8, "int64_t", "i64"),
    "int64_t": ("i64", 8, "int64_t", "i64"),
    "unsigned long long": ("u64", 8, "uint64_t", "u64"),
    "unsigned long long int": ("u64", 8, "uint64_t", "u64"),
    "uint64_t": ("u64", 8, "uint64_t", "u64"),
    "float": ("f32", 4, "float", "f32"),
    "double": ("f64", 8, "double", "f64"),
    "long double": ("ld64", 8, "long double", "f64"),
}
_INT_KINDS = {"i8", "u8", "i16", "u16", "i32", "u32", "i64", "u64"}
_CHAR_KINDS = {"i8", "u8"}


class OracleError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _fail(code: str, msg: str) -> None:
    raise OracleError(code, msg)


def _check(ok: bool, code: str, msg: str) -> None:
    if not ok:
        raise OracleError(code, msg)


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _check_keys(node: Any, allowed: set[str], label: str) -> None:
    _check(isinstance(node, dict), E_ORACLE, f"{label} must be an object")
    extra = set(node) - allowed
    _check(not extra, E_ORACLE, f"{label}: unknown keys {sorted(extra)}")


def _parse_json_strict(raw: str, label: str) -> Any:
    def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        d: dict[str, Any] = {}
        for k, v in pairs:
            if k in d:
                raise OracleError(E_ORACLE, f"{label}: duplicate key {k!r}")
            d[k] = v
        return d

    def _reject_const(tok: str) -> Any:
        raise OracleError(E_ORACLE, f"{label}: invalid JSON constant {tok!r}")

    try:
        return json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_const)
    except json.JSONDecodeError as exc:
        raise OracleError(E_ORACLE, f"{label}: invalid JSON: {exc}") from exc


# ============================================================================
# Type Representation & Validation
# ============================================================================

@dataclass(frozen=True)
class FieldType:
    name: str
    ty: "CType"


@dataclass(frozen=True)
class CType:
    kind: str  # "scalar" | "pointer" | "struct"
    norm: str  # e.g. "i32", "f64", "ld64", "void", "ptr", "struct:Point"
    width: int  # element/object byte width (4 for ILP32 pointer, 0 for void/struct-aggregate)
    c_spelling: str
    blood_type: str
    pointee: "CType | None" = None
    pointee_const: bool = False
    struct_name: str | None = None
    fields: tuple[FieldType, ...] = ()

    @property
    def is_pointer(self) -> bool:
        return self.kind == "pointer"

    @property
    def is_integer(self) -> bool:
        return self.kind == "scalar" and self.norm in _INT_KINDS

    @property
    def is_void(self) -> bool:
        return self.kind == "scalar" and self.norm == "void"

    def signature_key(self) -> Any:
        if self.kind == "scalar":
            return ("scalar", self.norm)
        if self.kind == "pointer":
            assert self.pointee is not None
            return ("pointer", self.pointee_const, self.pointee.signature_key())
        return ("struct", self.struct_name, tuple((f.name, f.ty.signature_key()) for f in self.fields))


def _normalize_ws(s: str) -> str:
    return " ".join(s.strip().split())


def parse_c_type(spec: Any, label: str, *, allow_void: bool = False, in_struct: bool = False) -> CType:
    if isinstance(spec, dict):
        kind = spec.get("kind")
        if kind in ("union", "callback", "function", "function_pointer", "bitfield", "vla", "complex"):
            _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: unsupported type kind {kind!r}")
        if spec.get("vla") is True or "bitfield" in spec or spec.get("variadic") is True:
            _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: unsupported VLA/bitfield/variadic type")
        if kind == "pointer":
            _check_keys(spec, {"kind", "pointee", "const", "depth"}, label)
            depth = spec.get("depth", 1)
            _check(_is_int(depth) and depth >= 1, E_ORACLE, f"{label}: pointer depth must be positive int")
            if depth > 1:
                _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: pointer depth {depth} > 1 is unsupported")
            if in_struct:
                _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: pointer fields inside value structs are unsupported")
            p_const = spec.get("const", False)
            _check(isinstance(p_const, bool), E_ORACLE, f"{label}: pointer const must be bool")
            pointee = parse_c_type(spec.get("pointee"), f"{label}.pointee", allow_void=True, in_struct=False)
            if pointee.is_pointer:
                _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: pointer depth > 1 is unsupported")
            c_qual = "const " if p_const else ""
            return CType(
                kind="pointer",
                norm="ptr",
                width=4,
                c_spelling=f"{c_qual}{pointee.c_spelling} *",
                blood_type="u32",
                pointee=pointee,
                pointee_const=p_const,
            )
        if kind == "struct":
            _check_keys(spec, {"kind", "name", "fields"}, label)
            sname = spec.get("name")
            _check(isinstance(sname, str) and bool(_IDENT.match(sname)), E_ORACLE,
                   f"{label}: invalid struct name {sname!r}")
            raw_fields = spec.get("fields")
            _check(isinstance(raw_fields, list) and bool(raw_fields), E_ORACLE,
                   f"{label}: struct {sname} requires a nonempty fields list")
            seen_fields: set[str] = set()
            parsed_fields: list[FieldType] = []
            for idx, fld in enumerate(raw_fields):
                flabel = f"{label}.fields[{idx}]"
                _check(isinstance(fld, dict), E_ORACLE, f"{flabel} must be an object")
                if "bitfield" in fld or "bits" in fld:
                    _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{flabel}: bitfields are unsupported")
                _check_keys(fld, {"name", "type"}, flabel)
                fname = fld.get("name")
                _check(isinstance(fname, str) and bool(_IDENT.match(fname)), E_ORACLE,
                       f"{flabel}: invalid field name {fname!r}")
                _check(fname not in seen_fields, E_ORACLE_AMBIGUOUS,
                       f"{flabel}: duplicate struct field {fname!r}")
                seen_fields.add(fname)
                fty = parse_c_type(fld.get("type"), f"{flabel}.type", allow_void=False, in_struct=True)
                parsed_fields.append(FieldType(name=fname, ty=fty))
            return CType(
                kind="struct",
                norm=f"struct:{sname}",
                width=0,
                c_spelling=f"struct {sname}",
                blood_type="u32",
                struct_name=sname,
                fields=tuple(parsed_fields),
            )
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: unsupported structured type {spec!r}")

    _check(isinstance(spec, str) and bool(spec.strip()), E_ORACLE, f"{label}: type must be a nonempty string or object")
    text = _normalize_ws(spec)

    # Reject unsupported constructs explicitly before scalar/pointer parsing
    if "..." in text:
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: variadic type {spec!r} is unsupported")
    if "(" in text or ")" in text:
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: callback/function-pointer type {spec!r} is unsupported")
    if ":" in text:
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: bitfield type {spec!r} is unsupported")
    if "[" in text or "]" in text:
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: VLA/array parameter type {spec!r} is unsupported")
    if re.search(r"\b(?:union|_Complex|complex|__int128|__uint128_t|__int128_t)\b", text):
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: unsupported C type {spec!r}")

    star_count = text.count("*")
    if star_count > 1:
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: pointer depth {star_count} > 1 in {spec!r} is unsupported")

    if star_count == 1:
        if in_struct:
            _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: pointer field {spec!r} inside value struct is unsupported")
        lhs, rhs = text.split("*", 1)
        rhs_tokens = _normalize_ws(rhs).split() if rhs.strip() else []
        for tok in rhs_tokens:
            if tok not in ("const", "restrict", "__restrict", "__restrict__"):
                _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: unsupported pointer qualifier {tok!r} in {spec!r}")
        lhs_tokens = _normalize_ws(lhs).split()
        pointee_const = "const" in lhs_tokens
        cleaned = [t for t in lhs_tokens if t not in ("const", "volatile", "restrict", "__restrict", "__restrict__")]
        if "volatile" in lhs_tokens:
            _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: volatile pointee {spec!r} is unsupported")
        base_str = " ".join(cleaned)
        if base_str not in _SCALAR_MAP:
            _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: unsupported pointee type {base_str!r} in {spec!r}")
        norm, width, c_spell, blood_ty = _SCALAR_MAP[base_str]
        pointee = CType(kind="scalar", norm=norm, width=width, c_spelling=c_spell, blood_type=blood_ty)
        c_qual = "const " if pointee_const else ""
        return CType(
            kind="pointer",
            norm="ptr",
            width=4,
            c_spelling=f"{c_qual}{c_spell} *",
            blood_type="u32",
            pointee=pointee,
            pointee_const=pointee_const,
        )

    # Scalar value type
    tokens = text.split()
    if "volatile" in tokens:
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: volatile scalar {spec!r} is unsupported")
    cleaned = [t for t in tokens if t != "const"]
    base_str = " ".join(cleaned)
    if base_str not in _SCALAR_MAP:
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: unsupported scalar type {spec!r}")
    norm, width, c_spell, blood_ty = _SCALAR_MAP[base_str]
    if norm == "void" and not allow_void:
        _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{label}: bare void is only valid for return types or void *")
    return CType(kind="scalar", norm=norm, width=width, c_spelling=c_spell, blood_type=blood_ty)


# ============================================================================
# Length Specification Validation
# ============================================================================

def _validate_length(
    raw_len: Any,
    ty: CType,
    arg_map: Mapping[str, tuple[CType, str]],
    *,
    self_name: str | None,
    label: str,
) -> dict[str, Any]:
    _check(isinstance(raw_len, dict), E_ORACLE_NO_LENGTH, f"{label}: pointer requires explicit length object")
    bad_unsup = set(raw_len) & _UNSUPPORTED_LENGTH_KEYS
    if bad_unsup:
        _fail(
            E_ORACLE_UNSUPPORTED_LENGTH,
            f"{label}: unsupported/output-dependent length key(s) {sorted(bad_unsup)}",
        )
    _check_keys(raw_len, _LENGTH_KEYS, label)

    modes = [k for k in ("bytes", "elements", "param", "c_string") if k in raw_len]
    if not modes:
        _fail(E_ORACLE_NO_LENGTH, f"{label}: length object must declare one of bytes, elements, param, or c_string")
    if len(modes) > 1:
        _fail(E_ORACLE_AMBIGUOUS, f"{label}: length declares multiple conflicting modes {modes}")

    mode = modes[0]
    if mode != "c_string" and "max_bytes" in raw_len:
        _fail(E_ORACLE_UNSUPPORTED_LENGTH, f"{label}: max_bytes is only valid with c_string: true")

    if mode == "bytes":
        val = raw_len["bytes"]
        _check(
            _is_int(val) and 0 <= val <= _MAX_BUFFER_BYTES,
            E_ORACLE_UNSUPPORTED_LENGTH,
            f"{label}: length.bytes must be integer in 0..{_MAX_BUFFER_BYTES}",
        )
        return {"mode": "bytes", "bytes": val}

    if mode == "elements":
        val = raw_len["elements"]
        _check(
            _is_int(val) and 0 <= val <= _MAX_BUFFER_BYTES,
            E_ORACLE_UNSUPPORTED_LENGTH,
            f"{label}: length.elements must be nonnegative integer",
        )
        assert ty.pointee is not None
        _check(
            not ty.pointee.is_void and ty.pointee.width > 0,
            E_ORACLE_UNSUPPORTED_LENGTH,
            f"{label}: length.elements requires sized non-void pointee",
        )
        total = val * ty.pointee.width
        _check(total <= _MAX_BUFFER_BYTES, E_ORACLE_UNSUPPORTED_LENGTH, f"{label}: element buffer exceeds 64 MiB")
        return {"mode": "elements", "elements": val, "bytes": total}

    if mode == "c_string":
        _check(raw_len["c_string"] is True, E_ORACLE_UNSUPPORTED_LENGTH, f"{label}: c_string must be true")
        mb = raw_len.get("max_bytes")
        _check(
            _is_int(mb) and 1 <= mb <= _MAX_BUFFER_BYTES,
            E_ORACLE_UNSUPPORTED_LENGTH,
            f"{label}: c_string requires positive integer max_bytes",
        )
        assert ty.pointee is not None
        _check(
            ty.pointee.kind == "scalar" and ty.pointee.norm in _CHAR_KINDS,
            E_ORACLE_UNSUPPORTED_LENGTH,
            f"{label}: c_string requires char/uint8_t/int8_t pointer",
        )
        return {"mode": "c_string", "max_bytes": mb}

    # mode == "param"
    pname = raw_len["param"]
    _check(isinstance(pname, str) and bool(_IDENT.match(pname)), E_ORACLE_UNSUPPORTED_LENGTH,
           f"{label}: length.param must be a parameter identifier")
    _check(pname != self_name, E_ORACLE_UNSUPPORTED_LENGTH, f"{label}: length.param cannot reference itself")
    _check(pname in arg_map, E_ORACLE_UNSUPPORTED_LENGTH,
           f"{label}: length.param {pname!r} does not name an argument")
    ref_ty, ref_dir = arg_map[pname]
    _check(
        ref_dir == "in",
        E_ORACLE_UNSUPPORTED_LENGTH,
        f"{label}: output-dependent length referencing {ref_dir!r} parameter {pname!r} is unsupported",
    )
    _check(
        ref_ty.is_integer,
        E_ORACLE_UNSUPPORTED_LENGTH,
        f"{label}: length.param {pname!r} must have integer scalar type, got {ref_ty.c_spelling!r}",
    )
    return {"mode": "param", "param": pname}


# ============================================================================
# Full oracle.json v1 Validator
# ============================================================================

def _infer_arg_type(arg: Mapping[str, Any], fn_param_ty: CType | None, label: str) -> CType:
    if "type" in arg:
        parsed = parse_c_type(arg["type"], f"{label}.type", allow_void=False)
        if fn_param_ty is not None:
            _check(
                parsed.signature_key() == fn_param_ty.signature_key(),
                E_ORACLE_AMBIGUOUS,
                f"{label}: arg type {parsed.c_spelling!r} conflicts with function param type {fn_param_ty.c_spelling!r}",
            )
        return parsed
    if fn_param_ty is not None:
        return fn_param_ty
    # Infer pointer vs scalar cleanly when explicit "type" is omitted (per §5.3 minimal example)
    ptr_hints = ("length", "ownership", "nullable", "alias")
    if any(k in arg for k in ptr_hints) or arg.get("direction") in ("out", "inout"):
        return parse_c_type("uint8_t *", f"{label}.type")
    return parse_c_type("int32_t", f"{label}.type")


def _infer_result_type(res: Mapping[str, Any] | None, fn_ret_ty: CType | None, label: str) -> CType:
    if res is None:
        if fn_ret_ty is not None and not fn_ret_ty.is_void:
            _fail(E_ORACLE_AMBIGUOUS, f"{label}: null result conflicts with non-void function return {fn_ret_ty.c_spelling!r}")
        return parse_c_type("void", f"{label}.type", allow_void=True)
    if "type" in res:
        parsed = parse_c_type(res["type"], f"{label}.type", allow_void=True)
        if fn_ret_ty is not None:
            _check(
                parsed.signature_key() == fn_ret_ty.signature_key(),
                E_ORACLE_AMBIGUOUS,
                f"{label}: result type {parsed.c_spelling!r} conflicts with function return {fn_ret_ty.c_spelling!r}",
            )
        return parsed
    if fn_ret_ty is not None:
        return fn_ret_ty
    if any(k in res for k in ("length", "ownership", "nullable")):
        return parse_c_type("uint8_t *", f"{label}.type", allow_void=True)
    return parse_c_type("int32_t", f"{label}.type", allow_void=True)


def validate_oracle_obj(doc: Any, label: str = "oracle.json") -> dict[str, Any]:
    """Validate an oracle.json v1 object and return a canonical normalized representation."""
    _check_keys(doc, _TOP_KEYS, label)
    missing = _TOP_KEYS - set(doc)
    _check(not missing, E_ORACLE, f"{label}: missing required keys {sorted(missing)}")
    _check(_is_int(doc["schema"]) and doc["schema"] == ORACLE_SCHEMA, E_ORACLE,
           f"{label}: schema must be {ORACLE_SCHEMA}, got {doc['schema']!r}")

    cc = doc["cross_check"]
    _check_keys(cc, _CROSS_CHECK_KEYS, f"{label}.cross_check")
    _check(cc.get("mode") in _CROSS_MODES, E_ORACLE,
           f"{label}.cross_check.mode must be one of {sorted(_CROSS_MODES)}")
    cc_fns = cc.get("functions")
    _check(isinstance(cc_fns, list) and bool(cc_fns), E_ORACLE,
           f"{label}.cross_check.functions must be a nonempty list")
    seen_cc: set[str] = set()
    for fn in cc_fns:
        _check(isinstance(fn, str) and bool(_IDENT.match(fn)), E_ORACLE,
               f"{label}.cross_check.functions: invalid function identifier {fn!r}")
        _check(fn not in seen_cc, E_ORACLE_AMBIGUOUS,
               f"{label}.cross_check.functions: duplicate function {fn!r}")
        seen_cc.add(fn)

    fns = doc["functions"]
    _check(isinstance(fns, dict) and bool(fns), E_ORACLE, f"{label}.functions must be a nonempty object")
    for fn in cc_fns:
        _check(fn in fns, E_ORACLE_AMBIGUOUS,
               f"{label}.cross_check.functions references undeclared function {fn!r}")

    norm_functions: dict[str, dict[str, Any]] = {}
    for fn_name, fn_spec in sorted(fns.items()):
        flabel = f"{label}.functions.{fn_name}"
        _check(isinstance(fn_name, str) and bool(_IDENT.match(fn_name)), E_ORACLE,
               f"{flabel}: invalid C function identifier {fn_name!r}")
        _check_keys(fn_spec, _FN_KEYS, flabel)

        variadic = fn_spec.get("variadic", False)
        _check(isinstance(variadic, bool), E_ORACLE, f"{flabel}.variadic must be bool")
        if variadic:
            _fail(E_ORACLE_UNSUPPORTED_TYPE, f"{flabel}: variadic functions are unsupported")

        header = fn_spec.get("header")
        if header is not None:
            _check(isinstance(header, str) and bool(header) and "\\" not in header and "\0" not in header,
                   E_ORACLE, f"{flabel}.header must be a relative path")
            hp = PurePosixPath(header)
            _check(not hp.is_absolute() and ".." not in hp.parts and hp.as_posix() == header,
                   E_ORACLE, f"{flabel}.header unsafe path {header!r}")

        error_when = fn_spec.get("error_when")
        if error_when is not None:
            _check_keys(error_when, _ERROR_WHEN_KEYS, f"{flabel}.error_when")
            _check(len(error_when) == 1, E_ORACLE_AMBIGUOUS,
                   f"{flabel}.error_when must specify exactly one predicate")
            ek, ev = next(iter(error_when.items()))
            if ek == "return_null":
                _check(isinstance(ev, bool), E_ORACLE, f"{flabel}.error_when.return_null must be bool")
            else:
                _check(_is_int(ev), E_ORACLE, f"{flabel}.error_when.{ek} must be int")

        fn_params: list[tuple[str, CType]] | None = None
        if "params" in fn_spec:
            raw_params = fn_spec["params"]
            _check(isinstance(raw_params, list), E_ORACLE, f"{flabel}.params must be a list")
            fn_params = []
            seen_p: set[str] = set()
            for idx, p in enumerate(raw_params):
                plabel = f"{flabel}.params[{idx}]"
                _check_keys(p, _PARAM_DECL_KEYS, plabel)
                pname = p.get("name")
                _check(isinstance(pname, str) and bool(_IDENT.match(pname)), E_ORACLE,
                       f"{plabel}.name invalid identifier {pname!r}")
                _check(pname not in seen_p, E_ORACLE_AMBIGUOUS, f"{plabel}: duplicate parameter {pname!r}")
                seen_p.add(pname)
                pty = parse_c_type(p.get("type"), f"{plabel}.type", allow_void=False)
                fn_params.append((pname, pty))

        fn_ret: CType | None = None
        if "returns" in fn_spec:
            fn_ret = parse_c_type(fn_spec["returns"], f"{flabel}.returns", allow_void=True)

        raw_cases = fn_spec.get("cases")
        _check(isinstance(raw_cases, list) and bool(raw_cases), E_ORACLE,
               f"{flabel}.cases must be a nonempty list")

        seen_case_ids: set[str] = set()
        expected_sig: tuple[tuple[tuple[str, Any], ...], Any] | None = None
        norm_cases: list[dict[str, Any]] = []
        canonical_params: list[tuple[str, CType]] | None = None
        canonical_ret: CType | None = None

        for cidx, case in enumerate(raw_cases):
            clabel = f"{flabel}.cases[{cidx}]"
            _check_keys(case, _CASE_KEYS, clabel)
            cid = case.get("id")
            _check(isinstance(cid, str) and bool(_CASE_ID.match(cid)), E_ORACLE,
                   f"{clabel}.id invalid case id {cid!r}")
            _check(cid not in seen_case_ids, E_ORACLE_AMBIGUOUS,
                   f"{clabel}: duplicate case id {cid!r}")
            seen_case_ids.add(cid)

            errno_mode = case.get("errno", "ignore")
            _check(errno_mode in _ERRNO_MODES, E_ORACLE,
                   f"{clabel}.errno must be one of {sorted(_ERRNO_MODES)}")

            raw_args = case.get("args")
            _check(isinstance(raw_args, list), E_ORACLE, f"{clabel}.args must be a list")
            if fn_params is not None:
                _check(
                    len(raw_args) == len(fn_params),
                    E_ORACLE_AMBIGUOUS,
                    f"{clabel}.args count ({len(raw_args)}) != function params count ({len(fn_params)})",
                )

            # Pass 1: validate arg names, types, directions, ownerships, nullability
            arg_records: list[dict[str, Any]] = []
            arg_map: dict[str, tuple[CType, str]] = {}
            seen_args: set[str] = set()
            for aidx, arg in enumerate(raw_args):
                alabel = f"{clabel}.args[{aidx}]"
                _check_keys(arg, _ARG_KEYS, alabel)
                aname = arg.get("name")
                _check(isinstance(aname, str) and bool(_IDENT.match(aname)), E_ORACLE,
                       f"{alabel}.name invalid identifier {aname!r}")
                _check(aname not in seen_args, E_ORACLE_AMBIGUOUS, f"{alabel}: duplicate arg name {aname!r}")
                seen_args.add(aname)
                fn_pty = None
                if fn_params is not None:
                    expected_pname, fn_pty = fn_params[aidx]
                    _check(
                        aname == expected_pname,
                        E_ORACLE_AMBIGUOUS,
                        f"{alabel}: arg name {aname!r} != function param {expected_pname!r}",
                    )

                aty = _infer_arg_type(arg, fn_pty, alabel)

                if "direction" in arg:
                    direction = arg["direction"]
                    _check(direction in _DIRECTIONS, E_ORACLE_BAD_DIRECTION,
                           f"{alabel}: invalid direction {direction!r}")
                else:
                    if aty.is_pointer:
                        _fail(E_ORACLE_BAD_DIRECTION, f"{alabel}: pointer argument requires explicit direction")
                    direction = "in"

                if not aty.is_pointer and direction != "in":
                    _fail(E_ORACLE_BAD_DIRECTION,
                          f"{alabel}: non-pointer argument {aname!r} cannot have direction {direction!r}")
                if aty.is_pointer and aty.pointee_const and direction in ("out", "inout"):
                    _fail(E_ORACLE_BAD_DIRECTION,
                          f"{alabel}: const pointer {aname!r} cannot have writable direction {direction!r}")

                nullable = arg.get("nullable", False)
                _check(isinstance(nullable, bool), E_ORACLE, f"{alabel}.nullable must be bool")
                if not aty.is_pointer and nullable:
                    _fail(E_ORACLE_CONFLICT, f"{alabel}: non-pointer argument {aname!r} cannot be nullable")

                valid_on_error = arg.get("valid_on_error", False)
                _check(isinstance(valid_on_error, bool), E_ORACLE, f"{alabel}.valid_on_error must be bool")

                if aty.is_pointer:
                    _check("ownership" in arg and arg["ownership"] in _PTR_OWNERSHIPS, E_ORACLE_OWNERSHIP,
                           f"{alabel}: pointer argument requires ownership in {sorted(_PTR_OWNERSHIPS)}")
                    ownership = arg["ownership"]
                    if aty.pointee_const and ownership == "callee":
                        _fail(E_ORACLE_CONFLICT,
                              f"{alabel}: const pointer {aname!r} cannot transfer callee ownership")
                else:
                    ownership = arg.get("ownership", "none")
                    _check(ownership == "none", E_ORACLE_OWNERSHIP,
                           f"{alabel}: non-pointer argument must omit ownership or set 'none', got {ownership!r}")

                if "value" in arg and arg["value"] is None and not nullable:
                    _fail(E_ORACLE_CONFLICT, f"{alabel}: non-nullable argument {aname!r} cannot have null value")

                raw_alias = arg.get("alias", [])
                _check(isinstance(raw_alias, list), E_ORACLE_BAD_ALIAS, f"{alabel}.alias must be a list")
                if not aty.is_pointer and raw_alias:
                    _fail(E_ORACLE_BAD_ALIAS, f"{alabel}: non-pointer argument {aname!r} cannot declare aliases")

                arg_map[aname] = (aty, direction)
                arg_records.append(
                    {
                        "name": aname,
                        "ty": aty,
                        "direction": direction,
                        "nullable": nullable,
                        "ownership": ownership,
                        "alias": raw_alias,
                        "valid_on_error": valid_on_error,
                        "raw": arg,
                        "label": alabel,
                    }
                )

            # Pass 2: validate explicit pointer lengths & aliases/conflicts across all args
            by_name = {rec["name"]: rec for rec in arg_records}
            for rec in arg_records:
                aty: CType = rec["ty"]
                raw_arg = rec["raw"]
                alabel = rec["label"]
                if aty.is_pointer:
                    _check("length" in raw_arg and raw_arg["length"] is not None, E_ORACLE_NO_LENGTH,
                           f"{alabel}: pointer argument {rec['name']!r} requires explicit length")
                    rec["length"] = _validate_length(
                        raw_arg["length"],
                        aty,
                        arg_map,
                        self_name=rec["name"],
                        label=f"{alabel}.length",
                    )
                else:
                    if "length" in raw_arg and raw_arg["length"] is not None:
                        _fail(E_ORACLE_UNSUPPORTED_LENGTH,
                              f"{alabel}: non-pointer argument {rec['name']!r} cannot declare length")
                    rec["length"] = None

            for rec in arg_records:
                alabel = rec["label"]
                seen_al: set[str] = set()
                for target in rec["alias"]:
                    _check(isinstance(target, str) and bool(_IDENT.match(target)), E_ORACLE_BAD_ALIAS,
                           f"{alabel}: invalid alias target {target!r}")
                    _check(target != rec["name"], E_ORACLE_BAD_ALIAS,
                           f"{alabel}: self-aliasing on {rec['name']!r} is invalid")
                    _check(target not in seen_al, E_ORACLE_BAD_ALIAS,
                           f"{alabel}: duplicate alias target {target!r}")
                    seen_al.add(target)
                    _check(target in by_name, E_ORACLE_BAD_ALIAS,
                           f"{alabel}: alias target {target!r} is not an argument")
                    other = by_name[target]
                    _check(other["ty"].is_pointer, E_ORACLE_BAD_ALIAS,
                           f"{alabel}: alias target {target!r} is not a pointer")
                    _check(rec["name"] in other["alias"], E_ORACLE_BAD_ALIAS,
                           f"{alabel}: asymmetric alias between {rec['name']!r} and {target!r}")
                    # Conflict rules on aliased pointers
                    if rec["ownership"] != other["ownership"]:
                        _fail(
                            E_ORACLE_CONFLICT,
                            f"{alabel}: aliased arguments {rec['name']!r} ({rec['ownership']}) and "
                            f"{target!r} ({other['ownership']}) have conflicting ownership",
                        )
                    if rec["ownership"] == "callee":
                        _fail(
                            E_ORACLE_CONFLICT,
                            f"{alabel}: aliased arguments {rec['name']!r} and {target!r} cannot both have callee ownership",
                        )
                    if rec["direction"] == "out" or other["direction"] == "out":
                        _fail(
                            E_ORACLE_CONFLICT,
                            f"{alabel}: write-only 'out' argument cannot alias {target!r}",
                        )
                    if rec["direction"] != other["direction"]:
                        _fail(
                            E_ORACLE_CONFLICT,
                            f"{alabel}: aliased arguments {rec['name']!r} ({rec['direction']}) and "
                            f"{target!r} ({other['direction']}) have conflicting mutability",
                        )
                    if (
                        rec["direction"] == "inout"
                        and rec["length"]["mode"] == "bytes"
                        and other["length"]["mode"] == "bytes"
                        and rec["length"]["bytes"] != other["length"]["bytes"]
                    ):
                        _fail(
                            E_ORACLE_CONFLICT,
                            f"{alabel}: aliased inout arguments {rec['name']!r} and {target!r} have mismatched byte lengths",
                        )

            # Pass 3: validate result
            raw_res = case.get("result")
            rlabel = f"{clabel}.result"
            if raw_res is not None:
                _check_keys(raw_res, _RESULT_KEYS, rlabel)
            res_ty = _infer_result_type(raw_res, fn_ret, rlabel)
            norm_res: dict[str, Any] | None
            if raw_res is None and res_ty.is_void:
                norm_res = None
            else:
                rdict = raw_res if raw_res is not None else {}
                res_nullable = rdict.get("nullable", False)
                _check(isinstance(res_nullable, bool), E_ORACLE, f"{rlabel}.nullable must be bool")
                res_voe = rdict.get("valid_on_error", False)
                _check(isinstance(res_voe, bool), E_ORACLE, f"{rlabel}.valid_on_error must be bool")
                if res_ty.is_pointer:
                    _check("length" in rdict and rdict["length"] is not None, E_ORACLE_NO_LENGTH,
                           f"{rlabel}: pointer result requires explicit length")
                    res_len = _validate_length(rdict["length"], res_ty, arg_map, self_name=None, label=f"{rlabel}.length")
                    _check("ownership" in rdict and rdict["ownership"] in _PTR_OWNERSHIPS, E_ORACLE_OWNERSHIP,
                           f"{rlabel}: pointer result requires ownership in {sorted(_PTR_OWNERSHIPS)}")
                    res_own = rdict["ownership"]
                    if res_own == "caller":
                        _fail(E_ORACLE_CONFLICT,
                              f"{rlabel}: pointer return cannot claim 'caller' ownership (use 'callee' or 'borrowed')")
                else:
                    if not res_ty.is_void and res_nullable:
                        _fail(E_ORACLE_CONFLICT, f"{rlabel}: non-pointer result cannot be nullable")
                    if "length" in rdict and rdict["length"] is not None:
                        _fail(E_ORACLE_UNSUPPORTED_LENGTH, f"{rlabel}: non-pointer result cannot declare length")
                    res_own = rdict.get("ownership", "none")
                    _check(res_own == "none", E_ORACLE_OWNERSHIP,
                           f"{rlabel}: non-pointer result must omit ownership or set 'none'")
                    res_len = None
                norm_res = {
                    "type": res_ty,
                    "length": res_len,
                    "nullable": res_nullable,
                    "ownership": res_own,
                    "valid_on_error": res_voe,
                }

            # Pass 4: verify consistent function signature across all cases
            case_sig = (
                tuple((r["name"], r["ty"].signature_key()) for r in arg_records),
                res_ty.signature_key(),
            )
            if expected_sig is None:
                expected_sig = case_sig
                canonical_params = [(r["name"], r["ty"]) for r in arg_records]
                canonical_ret = res_ty
            else:
                _check(
                    case_sig == expected_sig,
                    E_ORACLE_AMBIGUOUS,
                    f"{clabel}: signature conflicts with earlier case in function {fn_name!r}",
                )

            norm_cases.append(
                {
                    "id": cid,
                    "errno": errno_mode,
                    "args": [
                        {
                            "name": r["name"],
                            "type": r["ty"],
                            "direction": r["direction"],
                            "length": r["length"],
                            "nullable": r["nullable"],
                            "ownership": r["ownership"],
                            "alias": sorted(r["alias"]),
                            "valid_on_error": r["valid_on_error"],
                            "value": r["raw"].get("value"),
                        }
                        for r in arg_records
                    ],
                    "result": norm_res,
                }
            )

        assert canonical_params is not None and canonical_ret is not None
        norm_functions[fn_name] = {
            "name": fn_name,
            "header": header,
            "error_when": error_when,
            "params": canonical_params,
            "returns": canonical_ret,
            "cases": norm_cases,
        }

    return {
        "schema": ORACLE_SCHEMA,
        "cross_check": {"mode": cc["mode"], "functions": list(cc_fns)},
        "functions": norm_functions,
    }


def validate_oracle_file(path: str | Path) -> tuple[dict[str, Any], str]:
    p = Path(path)
    _check(p.is_file() and not p.is_symlink(), E_ORACLE, f"missing or unsafe oracle.json path: {p}")
    raw = p.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OracleError(E_ORACLE, f"{p}: not valid UTF-8") from exc
    doc = _parse_json_strict(text, p.name)
    normalized = validate_oracle_obj(doc, p.name)
    return normalized, hashlib.sha256(raw).hexdigest()


# ============================================================================
# Deterministic Boundary Harness Code Generator (C + Blood)
# ============================================================================

def _collect_structs(normalized: Mapping[str, Any]) -> dict[str, CType]:
    structs: dict[str, CType] = {}

    def visit(ty: CType) -> None:
        if ty.kind == "pointer" and ty.pointee is not None:
            visit(ty.pointee)
        elif ty.kind == "struct":
            assert ty.struct_name is not None
            for fld in ty.fields:
                visit(fld.ty)
            if ty.struct_name in structs:
                _check(
                    structs[ty.struct_name].signature_key() == ty.signature_key(),
                    E_ORACLE_AMBIGUOUS,
                    f"conflicting definitions for struct {ty.struct_name}",
                )
            else:
                structs[ty.struct_name] = ty

    for fn in normalized["functions"].values():
        for _, pty in fn["params"]:
            visit(pty)
        visit(fn["returns"])
    return structs


def _serialize_ctype(ty: CType) -> dict[str, Any]:
    if ty.kind == "scalar":
        return {"kind": "scalar", "norm": ty.norm, "width": ty.width, "c": ty.c_spelling, "blood": ty.blood_type}
    if ty.kind == "pointer":
        assert ty.pointee is not None
        return {
            "kind": "pointer",
            "const": ty.pointee_const,
            "c": ty.c_spelling,
            "pointee": _serialize_ctype(ty.pointee),
        }
    return {
        "kind": "struct",
        "name": ty.struct_name,
        "c": ty.c_spelling,
        "fields": [{"name": f.name, "type": _serialize_ctype(f.ty)} for f in ty.fields],
    }


def _c_emit_scalar_call(norm: str, expr: str) -> str:
    return {
        "i8": f"c2_emit_u8(out, (uint8_t)({expr}));",
        "u8": f"c2_emit_u8(out, (uint8_t)({expr}));",
        "i16": f"c2_emit_u16_le(out, (uint16_t)({expr}));",
        "u16": f"c2_emit_u16_le(out, (uint16_t)({expr}));",
        "i32": f"c2_emit_u32_le(out, (uint32_t)({expr}));",
        "u32": f"c2_emit_u32_le(out, (uint32_t)({expr}));",
        "i64": f"c2_emit_u64_le(out, (uint64_t)({expr}));",
        "u64": f"c2_emit_u64_le(out, (uint64_t)({expr}));",
        "f32": f"c2_emit_f32_canon(out, (float)({expr}));",
        "f64": f"c2_emit_f64_canon(out, (double)({expr}));",
        "ld64": f"c2_emit_f64_canon(out, (double)({expr}));",
    }[norm]


def _c_length_expr(length: Mapping[str, Any], arg_prefix: str = "arg_") -> str:
    mode = length["mode"]
    if mode in ("bytes", "elements"):
        return f"(size_t){length['bytes']}u"
    if mode == "c_string":
        return f"(size_t){length['max_bytes']}u"
    return f"(size_t)({arg_prefix}{length['param']})"


def _render_c_adapter(normalized: Mapping[str, Any], structs: Mapping[str, CType], case_table: list[dict[str, Any]]) -> str:
    lines: list[str] = [
        "/* Generated deterministically by tools/oracle_gen.py from oracle.json v1. */",
        "/* Normalizes integer widths, canonical NaNs, field-by-field structs (no padding),",
        " * and declared buffer bytes; excludes raw addresses, sp, brk, and hidden sret pointers. */",
        "#include <errno.h>",
        "#include <math.h>",
        "#include <stddef.h>",
        "#include <stdint.h>",
        "#include <stdlib.h>",
        "#include <string.h>",
        "",
    ]

    headers = sorted({fn["header"] for fn in normalized["functions"].values() if fn["header"]})
    for h in headers:
        lines.append(f'#include "{h}"')
    if headers:
        lines.append("")

    lines.extend([
        "typedef struct {",
        "    uint8_t *data;",
        "    size_t len;",
        "    size_t cap;",
        "    int oom;",
        "} c2_buf;",
        "",
        "static void c2_buf_reserve(c2_buf *b, size_t extra) {",
        "    if (b->oom) return;",
        "    if (extra > SIZE_MAX - b->len) { b->oom = 1; return; }",
        "    size_t need = b->len + extra;",
        "    if (need <= b->cap) return;",
        "    size_t ncap = b->cap ? b->cap : 64u;",
        "    while (ncap < need) {",
        "        if (ncap > SIZE_MAX / 2u) { ncap = need; break; }",
        "        ncap *= 2u;",
        "    }",
        "    uint8_t *p = (uint8_t *)realloc(b->data, ncap);",
        "    if (!p) { b->oom = 1; return; }",
        "    b->data = p;",
        "    b->cap = ncap;",
        "}",
        "",
        "static void c2_emit_bytes(c2_buf *b, const void *src, size_t n) {",
        "    if (n == 0u) return;",
        "    c2_buf_reserve(b, n);",
        "    if (b->oom) return;",
        "    memcpy(b->data + b->len, src, n);",
        "    b->len += n;",
        "}",
        "",
        "static void c2_emit_u8(c2_buf *b, uint8_t v) { c2_emit_bytes(b, &v, 1u); }",
        "static void c2_emit_u16_le(c2_buf *b, uint16_t v) {",
        "    uint8_t tmp[2] = { (uint8_t)(v & 0xffu), (uint8_t)((v >> 8) & 0xffu) };",
        "    c2_emit_bytes(b, tmp, 2u);",
        "}",
        "static void c2_emit_u32_le(c2_buf *b, uint32_t v) {",
        "    uint8_t tmp[4] = {",
        "        (uint8_t)(v & 0xffu), (uint8_t)((v >> 8) & 0xffu),",
        "        (uint8_t)((v >> 16) & 0xffu), (uint8_t)((v >> 24) & 0xffu)",
        "    };",
        "    c2_emit_bytes(b, tmp, 4u);",
        "}",
        "static void c2_emit_u64_le(c2_buf *b, uint64_t v) {",
        "    uint8_t tmp[8];",
        "    for (unsigned i = 0u; i < 8u; ++i) tmp[i] = (uint8_t)((v >> (i * 8u)) & 0xffu);",
        "    c2_emit_bytes(b, tmp, 8u);",
        "}",
        "static void c2_emit_f32_canon(c2_buf *b, float v) {",
        "    uint32_t bits = 0x7fc00000u;",
        "    if (!isnan(v)) memcpy(&bits, &v, 4u);",
        "    c2_emit_u32_le(b, bits);",
        "}",
        "static void c2_emit_f64_canon(c2_buf *b, double v) {",
        "    uint64_t bits = 0x7ff8000000000000ULL;",
        "    if (!isnan(v)) memcpy(&bits, &v, 8u);",
        "    c2_emit_u64_le(b, bits);",
        "}",
        "static void c2_emit_cstr(c2_buf *b, const char *s, size_t max_bytes) {",
        "    size_t n = 0u;",
        "    while (n < max_bytes && s[n] != '\\0') ++n;",
        "    c2_emit_u32_le(b, (uint32_t)n);",
        "    c2_emit_bytes(b, s, n);",
        "}",
        "",
    ])

    # Emit struct definitions (guarded if no header) and field-by-field serializers (no padding)
    for sname in sorted(structs):
        sty = structs[sname]
        lines.append(f"/* Field-by-field serializer for struct {sname} (excludes struct padding). */")
        lines.append(f"static void c2_emit_struct_{sname}(c2_buf *out, const struct {sname} *s) {{")
        for fld in sty.fields:
            if fld.ty.kind == "struct":
                lines.append(f"    c2_emit_struct_{fld.ty.struct_name}(out, &s->{fld.name});")
            else:
                lines.append(f"    {_c_emit_scalar_call(fld.ty.norm, f's->{fld.name}')}")
        lines.append("}")
        lines.append("")

    # Emit per-case adapter functions
    for entry in case_table:
        cidx = entry["case_index"]
        fn_name = entry["function"]
        fn = normalized["functions"][fn_name]
        case = entry["case"]
        lines.append(f"/* Case {cidx}: {fn_name} ({case['id']}) */")
        lines.append(f"static int c2_boundary_case_{cidx}(c2_buf *out) {{")
        if case["errno"] != "ignore":
            lines.append("    errno = 0;")

        # Declare arguments (scalars first so length.param references are defined)
        allocs_to_free: list[str] = []
        alias_primary: dict[str, str] = {}
        for arg in case["args"]:
            aname = arg["name"]
            aty: CType = arg["type"]
            if not aty.is_pointer:
                val = arg["value"]
                if aty.kind == "struct":
                    lines.append(f"    {aty.c_spelling} arg_{aname};")
                    lines.append(f"    memset(&arg_{aname}, 0, sizeof(arg_{aname}));")
                else:
                    lit = "0" if val is None else str(val)
                    lines.append(f"    {aty.c_spelling} arg_{aname} = ({aty.c_spelling})({lit});")

        for arg in case["args"]:
            aname = arg["name"]
            aty = arg["type"]
            if not aty.is_pointer:
                continue
            len_expr = _c_length_expr(arg["length"])
            lines.append(f"    size_t len_{aname} = {len_expr};")
            # Check if this arg aliases an already-allocated arg
            aliased_to = next((a for a in arg["alias"] if a in alias_primary), None)
            if arg["nullable"] and arg["value"] is None and aliased_to is None:
                lines.append(f"    {aty.c_spelling} arg_{aname} = NULL;")
            elif aliased_to is not None:
                lines.append(f"    {aty.c_spelling} arg_{aname} = ({aty.c_spelling})buf_{alias_primary[aliased_to]};")
            else:
                lines.append(f"    uint8_t *buf_{aname} = (uint8_t *)calloc(len_{aname} ? len_{aname} : 1u, 1u);")
                lines.append(f"    if (!buf_{aname}) return -1;")
                lines.append(f"    {aty.c_spelling} arg_{aname} = ({aty.c_spelling})buf_{aname};")
                alias_primary[aname] = aname
                if arg["ownership"] != "callee":
                    allocs_to_free.append(f"buf_{aname}")

        call_args = ", ".join(f"arg_{a['name']}" for a in case["args"])
        ret_ty: CType = fn["returns"]
        if ret_ty.is_void:
            lines.append(f"    {fn_name}({call_args});")
        else:
            lines.append(f"    {ret_ty.c_spelling} ret = {fn_name}({call_args});")

        if case["errno"] != "ignore":
            lines.append("    int saved_errno = errno;")

        # Error classification (emitted only when needed by pointer/buffer guards)
        res = case["result"]
        needs_is_err = (
            (res is not None and ret_ty.is_pointer and not res["valid_on_error"])
            or any(
                a["type"].is_pointer and a["direction"] in ("out", "inout") and not a["valid_on_error"]
                for a in case["args"]
            )
        )
        if needs_is_err:
            ew = fn["error_when"]
            if ew is None:
                lines.append("    int is_err = 0;")
            elif "return_null" in ew:
                lines.append(
                    f"    int is_err = (ret == NULL) ? {1 if ew['return_null'] else 0} : {0 if ew['return_null'] else 1};"
                )
            elif "return_eq" in ew:
                lines.append(f"    int is_err = (ret == ({ret_ty.c_spelling})({ew['return_eq']}));")
            elif "return_ne" in ew:
                lines.append(f"    int is_err = (ret != ({ret_ty.c_spelling})({ew['return_ne']}));")
            else:
                lines.append(f"    int is_err = (ret < ({ret_ty.c_spelling})({ew['return_lt']}));")

        # Emit normalized return value (never raw pointer addresses or hidden sret pointers)
        if res is not None and not ret_ty.is_void:
            if ret_ty.is_pointer:
                rlen = _c_length_expr(res["length"])
                lines.append("    c2_emit_u8(out, (uint8_t)(ret != NULL));")
                guard = "ret != NULL" if res["valid_on_error"] else "ret != NULL && !is_err"
                lines.append(f"    if ({guard}) {{")
                if res["length"]["mode"] == "c_string":
                    lines.append(f"        c2_emit_cstr(out, (const char *)ret, {rlen});")
                else:
                    lines.append(f"        c2_emit_bytes(out, ret, {rlen});")
                lines.append("    }")
                if res["ownership"] == "callee":
                    lines.append("    if (ret != NULL) free((void *)ret);")
            elif ret_ty.kind == "struct":
                lines.append(f"    c2_emit_struct_{ret_ty.struct_name}(out, &ret);")
            else:
                lines.append(f"    {_c_emit_scalar_call(ret_ty.norm, 'ret')}")

        # Emit normalized output/inout buffer bytes
        for arg in case["args"]:
            aname = arg["name"]
            aty = arg["type"]
            if not aty.is_pointer or arg["direction"] not in ("out", "inout"):
                continue
            guard = f"arg_{aname} != NULL" if arg["valid_on_error"] else f"arg_{aname} != NULL && !is_err"
            lines.append(f"    c2_emit_u8(out, (uint8_t)({guard}));")
            lines.append(f"    if ({guard}) {{")
            if arg["length"]["mode"] == "c_string":
                lines.append(f"        c2_emit_cstr(out, (const char *)arg_{aname}, len_{aname});")
            else:
                lines.append(f"        c2_emit_bytes(out, arg_{aname}, len_{aname});")
            lines.append("    }")

        if case["errno"] == "compare":
            lines.append("    c2_emit_u32_le(out, (uint32_t)saved_errno);")
        elif case["errno"] == "zero":
            lines.append("    c2_emit_u8(out, (uint8_t)(saved_errno == 0));")

        for bvar in reversed(allocs_to_free):
            lines.append(f"    free({bvar});")
        lines.append("    return out->oom ? -1 : 0;")
        lines.append("}")
        lines.append("")

    lines.extend([
        "static int c2_boundary_dispatch(uint32_t case_idx, c2_buf *out) {",
        "    switch (case_idx) {",
    ])
    for entry in case_table:
        cidx = entry["case_index"]
        lines.append(f"        case {cidx}u: return c2_boundary_case_{cidx}(out);")
    lines.extend([
        "        default: return -2;",
        "    }",
        "}",
        "",
    ])
    return "\n".join(lines)


def _blood_push_scalar(norm: str, expr: str) -> str:
    return {
        "i8": f"out.push_byte(({expr}).to_u8())",
        "u8": f"out.push_byte(({expr}))",
        "i16": f"push_u16_le(mut out, ({expr}).to_u16())",
        "u16": f"push_u16_le(mut out, ({expr}))",
        "i32": f"out.push_u32_le(({expr}).to_u32())",
        "u32": f"out.push_u32_le(({expr}))",
        "i64": f"push_u64_le(mut out, ({expr}).to_u64())",
        "u64": f"push_u64_le(mut out, ({expr}))",
        "f32": f"push_f32_canon(mut out, ({expr}))",
        "f64": f"push_f64_canon(mut out, ({expr}))",
        "ld64": f"push_f64_canon(mut out, ({expr}))",
    }[norm]


def _blood_length_expr(length: Mapping[str, Any]) -> str:
    mode = length["mode"]
    if mode in ("bytes", "elements"):
        return f"{length['bytes']}u32"
    if mode == "c_string":
        return f"{length['max_bytes']}u32"
    return f"arg_{length['param']}.to_u32()"


def _render_blood_driver(
    normalized: Mapping[str, Any],
    case_table: list[dict[str, Any]],
    package_name: str,
) -> str:
    lines: list[str] = [
        "// Generated deterministically by tools/oracle_gen.py from oracle.json v1.",
        "// Normalizes integer widths, canonical NaNs, field-by-field structs (no padding),",
        "// and declared buffer bytes; excludes raw addresses, sp, brk, and hidden sret pointers.",
        "",
        f"namespace {package_name}_boundary",
        "",
        "priv fn push_u16_le(mut out: std.bytes.Bytes, v: u16) {",
        "    out.push_byte((v & 0xffu16).to_u8())",
        "    out.push_byte(((v >> 8u16) & 0xffu16).to_u8())",
        "}",
        "",
        "priv fn push_u64_le(mut out: std.bytes.Bytes, v: u64) {",
        "    out.push_u32_le((v & 0xffffffffu64).to_u32())",
        "    out.push_u32_le(((v >> 32u64) & 0xffffffffu64).to_u32())",
        "}",
        "",
        "priv fn push_f32_canon(mut out: std.bytes.Bytes, v: f32) {",
        "    let bits: u32 = if v != v { 0x7fc00000u32 } else { std.f32.to_bits(v) }",
        "    out.push_u32_le(bits)",
        "}",
        "",
        "priv fn push_f64_canon(mut out: std.bytes.Bytes, v: f64) {",
        "    let bits: u64 = if v != v { 0x7ff8000000000000u64 } else { std.f64.to_bits(v) }",
        "    push_u64_le(mut out, bits)",
        "}",
        "",
        "priv fn push_guest_cstr(mut out: std.bytes.Bytes, mem: [u8], ptr: u32, max_bytes: u32) {",
        "    let base = ptr.to_u64()",
        "    let limit = max_bytes.to_u64()",
        "    let n = 0u64",
        "    while n < limit && base + n < mem.len() && mem[base + n] != 0u8 {",
        "        n += 1u64",
        "    }",
        "    out.push_u32_le(n.to_u32())",
        "    if n > 0u64 && base + n <= mem.len() {",
        "        out.push_bytes(mem[base..base + n])",
        "    }",
        "}",
        "",
        f"pub fn run_boundary_case(mut vm: {package_name}.mem.Cx, case_idx: u32) -> Vec<u8> fails {{ {package_name}.mem.Thrown }} {{",
        "    let out = std.bytes.Bytes.new()",
        "    match case_idx {",
    ]

    for entry in case_table:
        cidx = entry["case_index"]
        fn_name = entry["function"]
        fn = normalized["functions"][fn_name]
        case = entry["case"]
        ret_ty: CType = fn["returns"]
        lines.append(f"        {cidx}u32 => {{ // {fn_name}: {case['id']}")
        if case["errno"] != "ignore":
            lines.append("            vm.set_errno(0i32)")
        allocs: list[str] = []
        alias_primary: dict[str, str] = {}
        for arg in case["args"]:
            aname = arg["name"]
            aty: CType = arg["type"]
            if not aty.is_pointer:
                if aty.kind == "scalar":
                    val = 0 if arg["value"] is None else arg["value"]
                    suffix = aty.blood_type
                    lines.append(f"            let arg_{aname}: {suffix} = {val}{suffix}")
                elif aty.kind == "struct":
                    lines.append(f"            // Struct {aty.struct_name} passed via guest staging buffer (fields serialized excluding padding)")
                    lines.append(f"            let arg_{aname}: u32 = vm.calloc(64u32, 1u32)")
                    allocs.append(f"arg_{aname}")
        for arg in case["args"]:
            aname = arg["name"]
            aty = arg["type"]
            if not aty.is_pointer:
                continue
            len_expr = _blood_length_expr(arg["length"])
            lines.append(f"            let len_{aname}: u32 = {len_expr}")
            aliased_to = next((a for a in arg["alias"] if a in alias_primary), None)
            if arg["nullable"] and arg["value"] is None and aliased_to is None:
                lines.append(f"            let arg_{aname}: u32 = 0u32")
            elif aliased_to is not None:
                lines.append(f"            let arg_{aname}: u32 = arg_{alias_primary[aliased_to]}")
            else:
                lines.append(f"            let arg_{aname}: u32 = vm.calloc(if len_{aname} > 0u32 {{ len_{aname} }} else {{ 1u32 }}, 1u32)")
                alias_primary[aname] = aname
                if arg["ownership"] != "callee":
                    allocs.append(f"arg_{aname}")
        call_args = ", ".join(f"arg_{a['name']}" for a in case["args"])
        if ret_ty.is_void:
            lines.append(f"            vm.{fn_name}({call_args})?")
        else:
            lines.append(f"            let ret = vm.{fn_name}({call_args})?")

        res = case["result"]
        needs_is_err = (
            (res is not None and ret_ty.is_pointer and not res["valid_on_error"])
            or any(
                a["type"].is_pointer and a["direction"] in ("out", "inout") and not a["valid_on_error"]
                for a in case["args"]
            )
        )
        if needs_is_err:
            ew = fn["error_when"]
            if ew is None:
                lines.append("            let is_err = false")
            elif "return_null" in ew:
                cmp_op = "==" if ew["return_null"] else "!="
                lines.append(f"            let is_err = ret {cmp_op} 0u32")
            elif "return_eq" in ew:
                lines.append(f"            let is_err = ret == {ew['return_eq']}{ret_ty.blood_type}")
            elif "return_ne" in ew:
                lines.append(f"            let is_err = ret != {ew['return_ne']}{ret_ty.blood_type}")
            else:
                lines.append(f"            let is_err = ret < {ew['return_lt']}{ret_ty.blood_type}")

        if res is not None and not ret_ty.is_void:
            if ret_ty.is_pointer:
                rlen = _blood_length_expr(res["length"])
                lines.append("            out.push_byte(if ret != 0u32 { 1u8 } else { 0u8 })")
                guard = "ret != 0u32" if res["valid_on_error"] else "ret != 0u32 && !is_err"
                lines.append(f"            if {guard} {{")
                if res["length"]["mode"] == "c_string":
                    lines.append(f"                push_guest_cstr(mut out, vm.m, ret, {rlen})")
                else:
                    lines.append(f"                out.push_bytes(vm.m[ret.to_u64()..ret.to_u64() + ({rlen}).to_u64()])")
                lines.append("            }")
                if res["ownership"] == "callee":
                    lines.append("            if ret != 0u32 { vm.free(ret) }")
            elif ret_ty.kind == "scalar":
                lines.append(f"            {_blood_push_scalar(ret_ty.norm, 'ret')}")

        for arg in case["args"]:
            aname = arg["name"]
            aty = arg["type"]
            if not aty.is_pointer or arg["direction"] not in ("out", "inout"):
                continue
            guard = f"arg_{aname} != 0u32" if arg["valid_on_error"] else f"arg_{aname} != 0u32 && !is_err"
            lines.append(f"            out.push_byte(if {guard} {{ 1u8 }} else {{ 0u8 }})")
            lines.append(f"            if {guard} {{")
            if arg["length"]["mode"] == "c_string":
                lines.append(f"                push_guest_cstr(mut out, vm.m, arg_{aname}, len_{aname})")
            else:
                lines.append(f"                out.push_bytes(vm.m[arg_{aname}.to_u64()..arg_{aname}.to_u64() + len_{aname}.to_u64()])")
            lines.append("            }")

        if case["errno"] == "compare":
            lines.append("            out.push_u32_le(vm.errno().to_u32())")
        elif case["errno"] == "zero":
            lines.append("            out.push_byte(if vm.errno() == 0i32 { 1u8 } else { 0u8 })")

        for avar in reversed(allocs):
            lines.append(f"            if {avar} != 0u32 {{ vm.free({avar}) }}")
        lines.append("        }")

    lines.extend([
        f"        _ => {{ fail {package_name}.mem.Thrown {{}} }}",
        "    }",
        "    out.into_vec()",
        "}",
        "",
    ])
    return "\n".join(lines)


def generate_boundary_harness(
    oracle_path: str | Path,
    out_dir: str | Path,
    *,
    package_name: str = "target",
) -> dict[str, str]:
    normalized, src_sha = validate_oracle_file(oracle_path)
    structs = _collect_structs(normalized)

    case_table: list[dict[str, Any]] = []
    idx = 0
    for fn_name in normalized["cross_check"]["functions"]:
        fn = normalized["functions"][fn_name]
        for case in fn["cases"]:
            case_table.append({"case_index": idx, "function": fn_name, "case": case})
            idx += 1

    manifest = {
        "schema": ORACLE_SCHEMA,
        "source_sha256": src_sha,
        "mode": normalized["cross_check"]["mode"],
        "functions": {
            fn_name: {
                "params": [{"name": n, "type": _serialize_ctype(t)} for n, t in fn["params"]],
                "returns": _serialize_ctype(fn["returns"]),
                "cases": [c["id"] for c in fn["cases"]],
            }
            for fn_name, fn in sorted(normalized["functions"].items())
        },
        "cases": [
            {"case_index": e["case_index"], "function": e["function"], "case_id": e["case"]["id"]}
            for e in case_table
        ],
    }

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    artifacts = {
        "boundary_manifest.json": json.dumps(manifest, indent=2, sort_keys=True, allow_nan=False) + "\n",
        "boundary_native.c": _render_c_adapter(normalized, structs, case_table),
        "boundary_driver.blood": _render_blood_driver(normalized, case_table, package_name),
    }
    digests: dict[str, str] = {}
    for fname, content in sorted(artifacts.items()):
        data = content.encode("utf-8")
        (out / fname).write_bytes(data)
        digests[fname] = hashlib.sha256(data).hexdigest()
    return digests


# ============================================================================
# Self-Test Covering All 9 E_ORACLE_* Error Codes & Deterministic Generation
# ============================================================================

def self_test() -> int:
    checks = 0
    seen_codes: set[str] = set()

    def expect_error(doc: Any, expected_code: str, note: str) -> None:
        nonlocal checks
        try:
            validate_oracle_obj(doc, note)
        except OracleError as exc:
            if exc.code != expected_code:
                raise AssertionError(f"{note}: expected {expected_code}, got {exc.code} ({exc.message})") from exc
            seen_codes.add(exc.code)
            checks += 1
        else:
            raise AssertionError(f"{note}: expected {expected_code} but validation succeeded")

    # Exact §5.3 canonical example must pass!
    spec_example = {
        "schema": 1,
        "cross_check": {"mode": "boundary", "functions": ["c_fn_name"]},
        "functions": {
            "c_fn_name": {
                "cases": [
                    {
                        "id": "case-1",
                        "args": [
                            {
                                "name": "buf",
                                "direction": "inout",
                                "length": {"bytes": 16},
                                "nullable": False,
                                "ownership": "caller",
                                "alias": [],
                                "valid_on_error": False,
                            }
                        ],
                        "result": {
                            "length": {"bytes": 16},
                            "nullable": True,
                            "ownership": "callee",
                            "valid_on_error": False,
                        },
                        "errno": "ignore",
                    }
                ]
            }
        },
    }
    validate_oracle_obj(spec_example, "spec_example")
    checks += 1

    # 1. E_ORACLE: unknown key, bad schema, invalid errno
    expect_error({**spec_example, "unknown_key": 1}, E_ORACLE, "unknown top key")
    expect_error({**spec_example, "schema": 2}, E_ORACLE, "unsupported schema")
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {"f": {"cases": [{"id": "c1", "args": [], "errno": "bogus"}]}},
        },
        E_ORACLE,
        "invalid errno mode",
    )

    # 2. E_ORACLE_NO_LENGTH: missing pointer length on arg and on result
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [{"name": "p", "type": "uint8_t *", "direction": "in", "ownership": "caller"}],
                        }
                    ]
                }
            },
        },
        E_ORACLE_NO_LENGTH,
        "missing arg pointer length",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [],
                            "result": {"type": "uint8_t *", "ownership": "callee"},
                        }
                    ]
                }
            },
        },
        E_ORACLE_NO_LENGTH,
        "missing result pointer length",
    )

    # 3. E_ORACLE_UNSUPPORTED_TYPE: variadic, callback, union by value, bitfield, VLA, pointer depth > 1
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {"f": {"variadic": True, "cases": [{"id": "c1", "args": []}]}},
        },
        E_ORACLE_UNSUPPORTED_TYPE,
        "variadic function",
    )
    for bad_ty, label in (
        ("int (*)(int)", "callback function pointer"),
        ("union U", "union by value"),
        ({"kind": "union", "name": "U"}, "structured union"),
        ({"kind": "struct", "name": "S", "fields": [{"name": "b", "type": "unsigned int", "bitfield": 3}]}, "bitfield"),
        ("int[n]", "VLA"),
        ("int **", "pointer depth 2"),
        ("_Complex double", "complex type"),
    ):
        expect_error(
            {
                "schema": 1,
                "cross_check": {"mode": "boundary", "functions": ["f"]},
                "functions": {
                    "f": {
                        "cases": [
                            {
                                "id": "c1",
                                "args": [{"name": "x", "type": bad_ty, "direction": "in"}],
                            }
                        ]
                    }
                },
            },
            E_ORACLE_UNSUPPORTED_TYPE,
            label,
        )

    # 4. E_ORACLE_UNSUPPORTED_LENGTH: output-dependent length referencing out/inout param or from_return
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {"name": "out_n", "type": "size_t *", "direction": "out", "length": {"bytes": 4}, "ownership": "caller"},
                                {"name": "buf", "type": "uint8_t *", "direction": "out", "length": {"param": "out_n"}, "ownership": "caller"},
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_UNSUPPORTED_LENGTH,
        "output-dependent length param",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {"name": "buf", "type": "uint8_t *", "direction": "out", "length": {"from_return": True}, "ownership": "caller"}
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_UNSUPPORTED_LENGTH,
        "from_return length",
    )

    # 5. E_ORACLE_BAD_DIRECTION: invalid direction, out on scalar, inout on const pointer
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [{"name": "x", "type": "int", "direction": "sideways"}],
                        }
                    ]
                }
            },
        },
        E_ORACLE_BAD_DIRECTION,
        "unknown direction",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [{"id": "c1", "args": [{"name": "x", "type": "int", "direction": "out"}]}]
                }
            },
        },
        E_ORACLE_BAD_DIRECTION,
        "out on scalar",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {
                                    "name": "p",
                                    "type": "const uint8_t *",
                                    "direction": "inout",
                                    "length": {"bytes": 8},
                                    "ownership": "caller",
                                }
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_BAD_DIRECTION,
        "inout on const pointer",
    )

    # 6. E_ORACLE_OWNERSHIP: missing/invalid ownership on pointer arg and result
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [{"name": "p", "type": "uint8_t *", "direction": "in", "length": {"bytes": 8}}],
                        }
                    ]
                }
            },
        },
        E_ORACLE_OWNERSHIP,
        "missing arg ownership",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {
                                    "name": "p",
                                    "type": "uint8_t *",
                                    "direction": "in",
                                    "length": {"bytes": 8},
                                    "ownership": "shared",
                                }
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_OWNERSHIP,
        "invalid ownership",
    )

    # 7. E_ORACLE_BAD_ALIAS: self-alias, missing target, asymmetric alias
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {
                                    "name": "p",
                                    "type": "uint8_t *",
                                    "direction": "in",
                                    "length": {"bytes": 8},
                                    "ownership": "caller",
                                    "alias": ["p"],
                                }
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_BAD_ALIAS,
        "self alias",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {
                                    "name": "a",
                                    "type": "uint8_t *",
                                    "direction": "in",
                                    "length": {"bytes": 8},
                                    "ownership": "caller",
                                    "alias": ["b"],
                                },
                                {
                                    "name": "b",
                                    "type": "uint8_t *",
                                    "direction": "in",
                                    "length": {"bytes": 8},
                                    "ownership": "caller",
                                    "alias": [],
                                },
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_BAD_ALIAS,
        "asymmetric alias",
    )

    # 8. E_ORACLE_CONFLICT: conflicting ownership on aliases, out aliasing, nullable=false with null
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {
                                    "name": "a",
                                    "type": "uint8_t *",
                                    "direction": "in",
                                    "length": {"bytes": 8},
                                    "ownership": "caller",
                                    "alias": ["b"],
                                },
                                {
                                    "name": "b",
                                    "type": "uint8_t *",
                                    "direction": "in",
                                    "length": {"bytes": 8},
                                    "ownership": "borrowed",
                                    "alias": ["a"],
                                },
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_CONFLICT,
        "aliased conflicting ownership",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {
                                    "name": "a",
                                    "type": "uint8_t *",
                                    "direction": "out",
                                    "length": {"bytes": 8},
                                    "ownership": "caller",
                                    "alias": ["b"],
                                },
                                {
                                    "name": "b",
                                    "type": "uint8_t *",
                                    "direction": "in",
                                    "length": {"bytes": 8},
                                    "ownership": "caller",
                                    "alias": ["a"],
                                },
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_CONFLICT,
        "out aliasing in",
    )

    # 9. E_ORACLE_AMBIGUOUS: undeclared cross_check fn, conflicting case arity, multiple length modes
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["missing_fn"]},
            "functions": {"other_fn": {"cases": [{"id": "c1", "args": []}]}},
        },
        E_ORACLE_AMBIGUOUS,
        "undeclared cross_check function",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {"id": "c1", "args": [{"name": "x", "type": "int", "direction": "in"}]},
                        {"id": "c2", "args": [{"name": "x", "type": "double", "direction": "in"}]},
                    ]
                }
            },
        },
        E_ORACLE_AMBIGUOUS,
        "conflicting arg types across cases",
    )
    expect_error(
        {
            "schema": 1,
            "cross_check": {"mode": "boundary", "functions": ["f"]},
            "functions": {
                "f": {
                    "cases": [
                        {
                            "id": "c1",
                            "args": [
                                {"name": "n", "type": "size_t", "direction": "in"},
                                {
                                    "name": "p",
                                    "type": "uint8_t *",
                                    "direction": "in",
                                    "length": {"bytes": 8, "param": "n"},
                                    "ownership": "caller",
                                },
                            ],
                        }
                    ]
                }
            },
        },
        E_ORACLE_AMBIGUOUS,
        "multiple length modes",
    )

    # Verify every single one of the 9 §3.6 E_ORACLE* codes was exercised!
    missing_codes = set(ALL_ERROR_CODES) - seen_codes
    if missing_codes:
        raise AssertionError(f"self-test missed error codes: {sorted(missing_codes)}")

    # Rich valid oracle.json + deterministic boundary harness generation check
    rich_oracle = {
        "schema": 1,
        "cross_check": {"mode": "boundary", "functions": ["transform_buf", "sum_point"]},
        "functions": {
            "transform_buf": {
                "error_when": {"return_lt": 0},
                "cases": [
                    {
                        "id": "basic-16",
                        "args": [
                            {"name": "n", "type": "size_t", "direction": "in", "value": 16},
                            {
                                "name": "src",
                                "type": "const uint8_t *",
                                "direction": "in",
                                "length": {"param": "n"},
                                "nullable": False,
                                "ownership": "caller",
                                "alias": [],
                                "valid_on_error": False,
                            },
                            {
                                "name": "dst",
                                "type": "uint8_t *",
                                "direction": "out",
                                "length": {"param": "n"},
                                "nullable": False,
                                "ownership": "caller",
                                "alias": [],
                                "valid_on_error": False,
                            },
                        ],
                        "result": {"type": "int32_t"},
                        "errno": "compare",
                    }
                ],
            },
            "sum_point": {
                "cases": [
                    {
                        "id": "pt-1",
                        "args": [
                            {
                                "name": "pt",
                                "type": {
                                    "kind": "struct",
                                    "name": "Point",
                                    "fields": [
                                        {"name": "tag", "type": "uint8_t"},
                                        {"name": "val", "type": "long double"},
                                    ],
                                },
                                "direction": "in",
                            }
                        ],
                        "result": {"type": "long double"},
                        "errno": "ignore",
                    }
                ]
            },
        },
    }

    with tempfile.TemporaryDirectory(prefix="c2blood-oracle-selftest-") as tmp:
        root = Path(tmp)
        oj = root / "oracle.json"
        oj.write_text(json.dumps(rich_oracle, indent=2), encoding="utf-8")
        d1 = generate_boundary_harness(oj, root / "out1", package_name="demo")
        d2 = generate_boundary_harness(oj, root / "out2", package_name="demo")
        if d1 != d2:
            raise AssertionError("boundary harness generation is nondeterministic")
        c_src = (root / "out1" / "boundary_native.c").read_text(encoding="utf-8")
        b_src = (root / "out1" / "boundary_driver.blood").read_text(encoding="utf-8")
        if "c2_emit_struct_Point" not in c_src or "c2_emit_f64_canon" not in c_src:
            raise AssertionError("generated C adapter missing expected serializers")
        if "push_f64_canon" not in b_src or "run_boundary_case" not in b_src:
            raise AssertionError("generated Blood driver missing expected helpers")
        # Also syntax-check the generated C helpers with clang if available (supplying stub decls)
        stub_c = root / "compile_check.c"
        stub_c.write_text(
            "#include <stddef.h>\n#include <stdint.h>\n"
            "struct Point { uint8_t tag; long double val; };\n"
            "int32_t transform_buf(size_t n, const uint8_t *src, uint8_t *dst);\n"
            "long double sum_point(struct Point pt);\n"
            + c_src,
            encoding="utf-8",
        )
        res = subprocess.run(
            ["clang", "-std=c11", "-fsyntax-only", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", str(stub_c)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if res.returncode != 0:
            raise AssertionError(f"generated C adapter failed clang syntax check:\n{res.stderr.decode()}")
        checks += 3

    return checks


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate declarative oracle.json v1 specs and generate deterministic boundary harnesses."
    )
    parser.add_argument("--validate", metavar="ORACLE_JSON", help="Validate an oracle.json file")
    parser.add_argument("--generate", metavar="ORACLE_JSON", help="Validate and generate boundary C + Blood harnesses")
    parser.add_argument("--out", metavar="DIR", help="Output directory for --generate")
    parser.add_argument("--package", default="target", help="Target Blood package name for --generate (default: target)")
    parser.add_argument("--self-test", action="store_true", help="Test all E_ORACLE_* codes and boundary generation")
    args = parser.parse_args(argv)

    try:
        if args.self_test:
            count = self_test()
            print(f"PASS oracle_gen self-test ({count} checks across all {len(ALL_ERROR_CODES)} E_ORACLE* codes)")
            return 0
        if args.validate:
            norm, digest = validate_oracle_file(args.validate)
            fn_count = len(norm["functions"])
            case_count = sum(len(f["cases"]) for f in norm["functions"].values())
            print(f"VALID oracle.json schema=1 functions={fn_count} cases={case_count} sha256={digest}")
            return 0
        if args.generate:
            if not args.out:
                parser.error("--generate requires --out <dir>")
            digests = generate_boundary_harness(args.generate, args.out, package_name=args.package)
            print(json.dumps({"ok": True, "out": str(Path(args.out)), "files": digests}, sort_keys=True))
            return 0
        parser.error("provide --validate, --generate --out <dir>, or --self-test")
    except OracleError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    except (AssertionError, OSError, ValueError) as exc:
        print(f"oracle_gen: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

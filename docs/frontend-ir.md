# C Frontend Seam & Normalized IR (`Tree`)

`c2blood` separates C parsing/preprocessing from Blood lowering across two explicit boundaries:

1. **The `Frontend` seam** ([`compiler/src/frontend.blood`](../compiler/src/frontend.blood)) — owns all target flags, frontend probing, header sandboxing, and AST production. [`driver.blood`](../compiler/src/driver.blood) never constructs `clang` commands, `-ivfsoverlay` JSON, or `-ast-dump=json` flags directly.
2. **The `Tree` IR** ([`compiler/src/tree.blood`](../compiler/src/tree.blood)) — `c2blood`'s owned, flat-arena normalized C syntax tree. Every downstream pass (`ctype.blood`, `unit.blood`, `expr.blood`, `stmt.blood`, `flat.blood`, `rename.blood`, `layout.blood`) consumes only `Tree` plus the staged C source bytes.

This document specifies both contracts so Anomaly's upcoming Blood-native C frontend can replace the external `clang` subprocess without modifying any lowering pass.

---

## 1. The `Frontend` Contract (`compiler/src/frontend.blood`)

All external C frontend interaction passes through six public entry points and two value structs in `namespace port`:

### Types & Constants

| Item | Definition | Role |
| --- | --- | --- |
| `FRONTEND_TARGET` | `"wasm32-unknown-unknown"` | Fixed ILP32 little-endian ABI target (32-bit pointers, `long`, `size_t`, `ptrdiff_t`; 64-bit `long long`, `double`). |
| `FrontendInfo` | `{ name: str, version: str, target: str }` | Frontend identity recorded in `c2blood doctor`, `provenance.json`, and per-unit cache keys (`unit_base_key`). |
| `FrontendUnit` | `{ name: str, path: str, flags: Vec<str>, ast_out: str, depfile: Option<str> }` | One staged translation unit to parse (`path` is relative to `src`; `depfile` is `.Some(...)` when caching is active). |

### Operations

1. **`frontend_base_flags() -> Vec<str>`**
   Returns the baseline C compilation flags enforced for every unit:
   - Target & language: `-target wasm32-unknown-unknown`, `-x c`, `-std=gnu11`, `-fsyntax-only`, `-nostdinc`, `-fno-builtin`, `-fno-color-diagnostics`
   - Fail-closed diagnostics: `-Werror=undefined-internal`, `-Werror=unknown-attributes`, `-Werror=unsequenced`, `-Werror=date-time`, `-Werror=implicit-function-declaration`, `-Werror=incompatible-function-pointer-types`, `-Werror=ignored-attributes`
   - Target adjustments & freestanding headers: `-Dvisibility(x)=`, `-U__SIZEOF_INT128__`, `-isystem __c2include`

2. **`frontend_probe(ws: Workspace) -> FrontendInfo`**
   Probes the active frontend and fails with `CliError` if unavailable or returning an empty version string. `version` must change whenever frontend semantics or output change so `cache.blood:unit_base_key` invalidates stale unit artifacts.

3. **`frontend_write_vfs_overlay(src: str, work: str) -> str`**
   Builds the include-containment manifest (`work/headers.json` with `"redirecting-with": "redirect-only"`) enumerating every regular file staged under `src` (including `src/__c2include/`). Guarantees `#include` resolution cannot read host system headers or escape `src`.

4. **`frontend_dump_unit(ws: Workspace, src: str, overlay: str, unit: FrontendUnit) -> u64`**
   Parses a single unit with working directory `src`, writing the serialized AST to `unit.ast_out` and (when `unit.depfile` is `.Some(df)`) a GNU Make dependency file listing every included header. Returns elapsed nanoseconds.

5. **`frontend_dump_batch(ws: Workspace, src: str, overlay: str, units: Vec<FrontendUnit>, width: u64) -> Vec<u64>`**
   Parses multiple units in parallel (up to `width` workers). Internally schedules largest C files first to minimize parallel tail latency, but **must** check failures and return elapsed nanoseconds in the exact deterministic order of `units`.

6. **`frontend_dump_layout(ws: Workspace, src: str, overlay: str, layout_src: str, flags: Vec<str>, out_ast: str)`**
   Parses the synthetic layout header wrapper (`__c2layout.c`, relative to `src`) using the merged layout flags from `driver.blood:layout_clang_options`, writing its AST to `out_ast` for `layout.blood`.

---

## 2. `Tree` — `c2blood`'s Normalized C IR (`compiler/src/tree.blood`)

`Tree` is a compact arena representing a single preprocessed, type-checked C translation unit:

~~~blood
pub struct Span { at: u32, len: u32 }

pub struct Tree {
    pub src: Vec<u8>      // backing byte buffer referenced by all Span fields
    pub nodes: Vec<Node>  // flat arena; nodes[0] is sentinel .Null, nodes[1] is .TranslationUnit
    pub files: Vec<str>   // 1-indexed file table; files[0] == ""
    ...
}
~~~

### Arena & Child-Link Invariants

- **`nodes[0]`** is always a sentinel `Node` with `kind == .Null` ("no node"). Downstream passes treat index `0u32` as null everywhere.
- **`nodes[1]`** is always the root `.TranslationUnit` whose children are the top-level declarations in source order.
- **Singly-linked child lists**: Each `Node` stores `child: u32` (first child, or `0u32`) and `next: u32` (next sibling, or `0u32`).
- **Backing buffer `src`**: `Tree.raw(span)` returns `src[at..at+len]`; `Tree.text(span)` decodes JSON string escapes (`\n`, `\t`, `\uXXXX`, `\"`, `\\`, etc.). Note that [`rename.blood`](../compiler/src/rename.blood) (`Tree.rename_all`, used for `"isolate": true` units) mutates `Tree` by appending prefixed identifier bytes directly to `t.src` and updating `Node.name`.
- **1-indexed file table `files`**: `files[0]` is `""`. Paths under `__c2include/` (or equal to `__c2include`) identify `c2blood`'s freestanding synthetic headers; `unit.blood:validate_node` and `layout.blood:is_system_decl` rely on this prefix to skip system-header declarations.

### `Node` Fields

| Field | Type | Meaning |
| --- | --- | --- |
| `kind` | `K` | Normalized AST node kind (table below). |
| `flags` | `u32` | Bitmask of `F_*` flags (table below). |
| `child`, `next` | `u32` | First child and next sibling indices (`0u32` = none). |
| `id` | `u64` | Unique declaration/node identity (64-bit integer; Clang uses pointer hex `0x...`). Must be unique per declaration within a `Tree` and stable between a declaration and every reference (`to`). |
| `to` | `u64` | Target declaration `id`: referenced decl on `Ref`, field decl on `Member` / union `InitList`, target `Label` decl on `Goto` / `LabelStmt`, owned tag decl on `Typedef` / `TypeNode`. |
| `to_kind` | `K` | `K` of the declaration identified by `to` (e.g. `.Var`, `.Parm`, `.Function`, `.EnumConst`, `.Record`, `.Enum`). |
| `to_ty` | `Span` | Fallback `qualType` of the referenced declaration (used by `unit.blood:global` for undeclared/implicit extern globals). |
| `name` | `Span` | Declaration name, `Ref`/`Member` identifier, `SizeOf` trait spelling (`"sizeof"`, `"alignof"`, `"_Alignof"`, `"__alignof"`), or `Atomic` builtin name (`"__atomic_load_n"`, `"__atomic_store_n"`). |
| `ty`, `dty` | `Span` | Written type string (`qualType`) and desugared type string (`desugaredQualType`). If desugared is absent, `dty` **must** equal `ty`. |
| `ty2` | `Span` | Secondary type string: `argType` on `SizeOf` type-form, `computeLHSType` on `Assign` (`+=`, etc.), or `fixedUnderlyingType` on `Enum`. |
| `val` | `Span` | Literal spelling (`Int`/`Char`/`Float`/`Str`/`Const`), operator spelling (`Unary`/`Binary`/`Assign`), cast kind (`Implicit`/`Cast`), or unsupported attribute kind name when `F_UNSUPPORTED_ATTR` is set. |
| `file`, `end_file` | `u16` | Indices into `Tree.files` for begin/end of source range (at macro expansion site). |
| `line`, `end_line`, `col` | `u32` | 1-based begin/end line and begin column (updated by `loc` if present). |
| `at`, `end`, `end_len` | `u32` | Byte offsets in `files[file]` / `files[end_file]` and end-token byte length (at macro expansion site). |
| `sp_file`, `sp_at` | `u16`, `u32` | Spelling file index and byte offset when `F_MACRO` is set. |

### Complete `K` Node Kind Reference

#### Sentinels (2)
- `Null` — sentinel / omitted child (e.g. missing `For` clause or empty `InitList` slot).
- `Other` — unrecognized AST node; ignored in benign declaration positions, rejected if reached as a statement or expression.

#### Declarations (12)
| Kind | Clang JSON Origin | Expected Fields & Children |
| --- | --- | --- |
| `TranslationUnit` | `TranslationUnitDecl` | Root at `nodes[1]`; children are top-level decls in source order. |
| `Function` | `FunctionDecl` | `id`, `name`, `ty`/`dty`, `F_STATIC`/`F_EXTERN`/`F_INLINE`/`F_VARIADIC` + propagated attr flags; children include `Parm`s, attributes, and optional `Compound` body. |
| `Var` | `VarDecl` | `id`, `name`, `ty`/`dty`, `F_STATIC`/`F_EXTERN`/`F_INIT`/`F_THREAD_LOCAL`; initializer (if `F_INIT`) is the last non-attribute/non-type child. |
| `Parm` | `ParmVarDecl` | `id`, `name` (may be empty), `ty`/`dty`. |
| `Typedef` | `TypedefDecl` | `id`, `name`, `ty`/`dty`; may contain `Aligned` attr or `TypeNode` descendant with `to`/`to_kind` pointing to an owned unnamed `Record`/`Enum`. |
| `Record` | `RecordDecl` | `id`, `name` (empty if unnamed), `F_COMPLETE`, `F_UNION`; children are nested `Record`/`Enum`, `Field`, `IndirectField`, and `Packed`/`Aligned`/`MaxAlign` attrs. |
| `Enum` | `EnumDecl` | `id`, `name`, optional `ty2` (`fixedUnderlyingType`); children are `EnumConst` and `Packed`/`Aligned` attrs. |
| `EnumConst` | `EnumConstantDecl` | `id`, `name`, `ty`/`dty`; optional constant-expression child (if omitted, value increments previous enumerator by 1 starting from 0). |
| `Field` | `FieldDecl` | `id`, `name` (empty for anonymous struct/union or padding bitfield), `ty`/`dty`, `F_BITFIELD`; if `F_BITFIELD`, first child yields constant bit-width; optional `Packed`/`Aligned` attr children. |
| `IndirectField` | `IndirectFieldDecl` | Present in anonymous member records; skipped during `lay_out` (members are resolved recursively through anonymous `Field`s). |
| `Label` | `LabelDecl` | `id`, `name`. |
| `StaticAssert` | `StaticAssertDecl` | Top-level compile-time assertion (checked by frontend). |

#### Statements (17)
| Kind | Clang JSON Origin | Expected Children & Flags |
| --- | --- | --- |
| `Compound` | `CompoundStmt` | Children are statements in execution order; `at` marks block start for comment flushing. |
| `If` | `IfStmt` | Children: `[cond, then_stmt]` or `[cond, then_stmt, else_stmt]` with `F_ELSE`. |
| `While` | `WhileStmt` | Children: `[cond, body]` (last child is `body`). |
| `Do` | `DoStmt` | Children: `[body, cond]`. |
| `For` | `ForStmt` | **Always 5 children**: `[init, cond_var, cond, step, body]`, using `.Null` placeholders for omitted clauses. |
| `Switch` | `SwitchStmt` | First child is probe expression; last child is body (`Compound` or single stmt). |
| `Case` | `CaseStmt` | Normal: `[lo, stmt]` (last child is `stmt`). GNU range (`F_RANGE`): `[lo, hi, stmt]`. |
| `Default` | `DefaultStmt` | Child: `[stmt]`. |
| `Break` | `BreakStmt` | No children. |
| `Continue` | `ContinueStmt` | No children. |
| `Return` | `ReturnStmt` | Optional single return-value expression child (`0u32` for `return;`). |
| `Goto` | `GotoStmt` | `to` = target `LabelDecl` `id`. |
| `LabelStmt` | `LabelStmt` | `id` and/or `to` matching `Goto.to`; last child is the labeled statement. |
| `DeclStmt` | `DeclStmt` | Children are local `Var`, `Record`, `Enum`, or `Typedef` decls. |
| `NullStmt` | `NullStmt` | Empty `;` statement. |
| `Attributed` | `AttributedStmt` | Attributes followed by wrapped statement as last child. |
| `Asm` | `GCCAsmStmt` | Rejected fail-closed by validator/lowering (`inline assembly is unsupported`). |

#### Expressions (30)
| Kind | Clang JSON Origin | Expected Fields & Children |
| --- | --- | --- |
| `Int` | `IntegerLiteral` | `ty`/`dty`; `val` = unsigned/signed decimal integer text. |
| `Char` | `CharacterLiteral` | `ty`/`dty`; `val` = decimal integer code point text. |
| `Float` | `FloatingLiteral` | `ty`/`dty`; `val` = decimal float text (e.g. `1.0E+3`, `0.5`, `100`). |
| `Str` | `StringLiteral` | `ty`/`dty`; `val` = C-quoted string literal (`"..."`, `L"..."`, `u"..."`, `U"..."`) with C escapes. |
| `Ref` | `DeclRefExpr` | `name`, `to`, `to_kind`, `to_ty`, `ty`/`dty`. |
| `Member` | `MemberExpr` | `name`, `to` (target `FieldDecl` `id`), `F_ARROW`, `ty`/`dty`; child is base expression. |
| `Index` | `ArraySubscriptExpr` | `ty`/`dty`; children `[lhs, rhs]` (either may be the pointer, supporting `2[p]`). |
| `Call` | `CallExpr` | `ty`/`dty`; first child is callee expression, remaining siblings are arguments in order. |
| `Unary` | `UnaryOperator` | `val` = operator spelling (`-`, `+`, `~`, `!`, `*`, `&`, `++`, `--`, `__extension__`), `F_POSTFIX`, `ty`/`dty`; child is operand. |
| `Binary` | `BinaryOperator` | `val` = operator spelling (`+`, `-`, `*`, `/`, `%`, `&`, `|`, `^`, `<<`, `>>`, `==`, `!=`, `<`, `>`, `<=`, `>=`, `&&`, `||`, `,`, `=`), `ty`/`dty`; children `[lhs, rhs]`. |
| `Assign` | `CompoundAssignOperator` | `val` = compound operator (`+=`, `-=`, etc.), `ty`/`dty`, `ty2` = `computeLHSType`; children `[lhs, rhs]`. |
| `Cond` | `ConditionalOperator` | `ty`/`dty`; children `[cond, then_expr, else_expr]`. |
| `BinCond` | `BinaryConditionalOperator` | GNU `a ?: b`; `ty`/`dty`; first child is common expr, last child is fallback expr. |
| `Implicit` | `ImplicitCastExpr` | `val` = cast kind, `ty`/`dty`; child is operand. |
| `Cast` | `CStyleCastExpr` | `val` = cast kind, `ty`/`dty`; child is operand. |
| `Paren` | `ParenExpr`, `ExprWithCleanups` | `ty`/`dty`; child is inner expression. |
| `InitList` | `InitListExpr` | `ty`/`dty`; if `F_FILLER`, first child is the array filler followed by explicit element children; for unions, `to` is initialized `FieldDecl` `id` and `name` is its name. |
| `Compound2` | `CompoundLiteralExpr` | `ty`/`dty`; child is `InitList`. |
| `ImplicitInit` | `ImplicitValueInitExpr` | `ty`/`dty`; represents zero-initialization. |
| `SizeOf` | `UnaryExprOrTypeTraitExpr` | `name` = `"sizeof"` / `"alignof"` / `"_Alignof"` / `"__alignof"`, `ty`/`dty`; `ty2` set for type operand, else `child` is expression operand. |
| `OffsetOf` | `OffsetOfExpr` | `ty`/`dty`; `file`/`at`/`end`/`end_len` **must** slice the exact `offsetof(TYPE, member...)` text in source because `expr.blood:offset_of` parses it from `sources`. |
| `StmtExpr` | `StmtExpr` | GNU `({ ... })`; `ty`/`dty`; child is `Compound`. |
| `VaArg` | `VAArgExpr` | `ty`/`dty`; child is `va_list` expression. |
| `Predefined` | `PredefinedExpr` | `__func__`/`__FUNCTION__`; `ty`/`dty`; last child is `Str` with the C function name. |
| `Generic` | `GenericSelectionExpr` | `ty`/`dty`; first child is controlling expr, remaining siblings are association wrappers with `F_ELSE` (`selected`) on the chosen arm whose last child is the selected expr. |
| `Const` | `ConstantExpr` | `ty`/`dty`; optional pre-evaluated integer `val`; child is underlying expression. |
| `Opaque` | `OpaqueValueExpr` | `ty`/`dty`; child is source expression. |
| `Atomic` | `AtomicExpr` | `name` = builtin name, `ty`/`dty`; children `[ptr, memorder]` (`__atomic_load_n`) or `[ptr, memorder, val]` (`__atomic_store_n`). |
| `NullPtr` | `CXXNullPtrLiteralExpr`, `ObjCAvailabilityCheckExpr` | Evaluates to `0`. |
| `AddrLabel` | `AddrLabelExpr` | Rejected fail-closed (`address of a label`). |
| `Choose` | `ChooseExpr` | Rejected unless lowered away by frontend. |

#### Attributes & Types (8)
- `Packed` (`PackedAttr`), `Aligned` (`AlignedAttr`, child holds constant alignment expression), `MaxAlign` (`MaxFieldAlignmentAttr` — rejected fail-closed as `#pragma pack`), `GnuInline` (`GNUInlineAttr`), `Constructor` (`ConstructorAttr`), `AlwaysInline` (`AlwaysInlineAttr`), `NoInline` (`NoInlineAttr`), `TypeNode` (`*Type` nodes carrying `to`/`to_kind` for `ownedTagDecl`).

### `F_*` Bitflags Reference

| Flag | Bit | Set On / Meaning |
| --- | --- | --- |
| `F_ARROW` | `1 << 0` | `Member`: `->` vs `.`. |
| `F_POSTFIX` | `1 << 1` | `Unary`: postfix `++`/`--`. |
| `F_STATIC` | `1 << 2` | `Function`/`Var`: `storageClass == "static"`. |
| `F_EXTERN` | `1 << 3` | `Function`/`Var`: `storageClass == "extern"`. |
| `F_INLINE` | `1 << 4` | `Function`: `inline` keyword. |
| `F_COMPLETE` | `1 << 5` | `Record`: complete definition (not forward decl). |
| `F_BITFIELD` | `1 << 6` | `Field`: bit-field declaration. |
| `F_ELSE` | `1 << 7` | `If` (`hasElse`) and `Generic` association (`selected`). |
| `F_INIT` | `1 << 8` | `Var`: has initializer (`hasInit` or `init`). |
| `F_VARIADIC` | `1 << 9` | `Function`: variadic parameter list. |
| `F_UNION` | `1 << 10` | `Record`: `tagUsed == "union"`. |
| `F_RANGE` | `1 << 11` | `Case`: GNU `case lo ... hi:` (`isGNURange`). |
| `F_FILLER` | `1 << 12` | `InitList`: first child is `array_filler`. |
| `F_MACRO` | `1 << 13` | Node begin comes from a macro expansion (`sp_file`/`sp_at` populated). |
| `F_CONDVAR` | `1 << 14` | Condition variable (`hasVar`). |
| `F_MACRO_ARG` | `1 << 15` | Node begin comes from a macro argument (`isMacroArgExpansion`). |
| `F_OWN_COPY` | `1 << 16` | Propagated onto `Function` from child `.GnuInline` (`__attribute__((gnu_inline))`). |
| `F_STARTS` | `1 << 17` | Propagated onto `Function` from child `.Constructor` (`__attribute__((constructor))`). |
| `F_ALWAYS_INLINE` | `1 << 18` | Propagated onto `Function` from child `.AlwaysInline`. |
| `F_NO_INLINE` | `1 << 19` | Propagated onto `Function` from child `.NoInline`. |
| `F_THREAD_LOCAL` | `1 << 20` | `Var` with TLS specifier (`_Thread_local`/`__thread`); rejected fail-closed. |
| `F_UNSUPPORTED_ATTR` | `1 << 21` | Unsupported attribute/decl (`AliasAttr`, `WeakAttr`, `DestructorAttr`, `CleanupAttr`, `IFuncAttr`, `AsmLabelAttr`, `FileScopeAsmDecl`, `MSAsmStmt`, `ModeAttr`, `TransparentUnionAttr`, `WeakRefAttr`, `CommonAttr`, `MSStructAttr`); `val` holds the offending kind name. |

### Type String & Cast-Kind Contract

`ctype.blood:Types.read` parses `ty` (falling back to `dty`) using Clang's canonical C declarator syntax:

- **Qualifiers** (ignored during layout/type identity, checked via substring for `const` and `volatile`): `const`, `volatile`, `restrict`, `__restrict`, `_Nonnull`, `_Nullable`, `register`, `static`, `_Noreturn`.
- **Primitives (ILP32)**: `void`, `_Bool`/`bool`, `[signed|unsigned] char` (1B), `[signed|unsigned] short [int]` (2B), `[signed|unsigned] int` / `[signed|unsigned] long [int]` (4B), `[signed|unsigned] long long [int]` (8B), `float` (4B), `double` (8B), `long double` (layout-only 16B `T_WIDE_STORAGE`, rejected as a value), `__builtin_va_list` (`u32`), `wchar_t`/`char32_t` (`i32`), `char16_t` (`u16`).
- **Tags**: `struct Foo`, `union Foo`, `enum Foo`. Unnamed tags **must** spell their declaration location as `(unnamed struct at FILE:LINE:COL)` or `(anonymous union at FILE:LINE:COL)` (optional `outer::` prefix is stripped), matching `unit.blood:place_name` (`"${files[x.file]}:${x.line}:${x.col}"`).
- **Declarators**: `*`, `(*)(params)`, `[N]` (decimal constant or compile-time constant expression evaluated by `eval_const_bound`), `[ident]` (single-identifier VLA bound), `(params)` / `(params, ...)`, and trailing `__attribute__((...))`.
- **Explicitly rejected types** (`unit.blood:unsupported_type`): `long double` (except struct alignment fields), `_Complex`, `_BitInt(`, `__vector_size__`, `ext_vector_type`, `__int128`, `_Atomic(`, `_Float16`, `__fp16`, `__bf16`, `__float128`, `_Float128`, `_Decimal32`, `_Decimal64`, `_Decimal128`.
- **Cast-kind names** matched by `expr.blood:cast` and `gen.blood:constant`:
  `LValueToRValue`, `ArrayToPointerDecay`, `FunctionToPointerDecay`, `BuiltinFnToFnPtr`, `IntegralToBoolean`, `PointerToBoolean`, `FloatingToBoolean`, `FloatingToIntegral`, `IntegralToFloating`, `IntegralCast`, `BooleanToSignedIntegral`, `ToVoid`, `NullToPointer`, `BitCast`, `LValueBitCast`, `NoOp`, `ToUnion`.

### Key Downstream Invariants

1. **All `Ref` and `Member` nodes carry resolved `to` IDs** matching the `id` of their target `Var`/`Parm`/`Function`/`EnumConst`/`Field` declaration (and `Goto.to` matches `LabelStmt.to` or `LabelStmt.id`).
2. **Implicit conversions are explicit in the AST**: lvalue-to-rvalue loads, array/function-to-pointer decays, integer promotions, and boolean conversions appear as `.Implicit` cast nodes.
3. **File paths in `Tree.files` are relative to staged `src`** (no host absolute paths outside `src`), with `__c2include/...` for freestanding headers.
4. **Source offsets (`at`/`end`/`end_len`) match the exact staged file bytes** so `unit.blood:flush_notes` attaches comments accurately and `expr.blood:offset_of` can slice `offsetof(...)` expressions.
5. **`Tree` is self-contained for `layout.blood` and `rename.blood`**: `layout.blood` only reads `Tree` (no source files needed); `rename.blood` rewrites `Node.name` spans in place for isolated units.

---

## 3. Plugging In Anomaly's Blood-Native Clang Frontend

Follow this checklist to wire an in-process Blood-native C frontend directly behind `frontend.blood`, eliminating Clang subprocesses, JSON AST serialization, and on-disk VFS overlays:

1. **Implement a direct `Tree` builder in `compiler/src/tree.blood`**
   - Add a `Tree.new_builder()` constructor (initializing `files = [""]` and sentinel `nodes[0] = .Null`) plus `intern_str` / `push_node` helpers that populate `nodes` and `files` directly from the native C AST without encoding/decoding JSON.
   - Add a `raw_strings: bool` flag on `Tree` (default `false` for JSON-parsed trees) so `Tree.text(span)` returns `std.text.from_utf8_lossy(t.raw(span))` directly in O(1) without JSON unescaping when constructed natively.
   - Ensure the builder emits all required `K` kinds, `F_*` flags (including upward propagation of `F_OWN_COPY`, `F_STARTS`, `F_ALWAYS_INLINE`, `F_NO_INLINE`, and `F_UNSUPPORTED_ATTR`), `For` 5-child padding, `InitList` `F_FILLER` prepending, and canonical `ty`/`dty`/`val` spellings above.

2. **Enforce ILP32 target & freestanding include containment in-process**
   - Configure the native preprocessor/sema for `wasm32-unknown-unknown` (ILP32, little-endian, no `__SIZEOF_INT128__`, `visibility(x)` empty, `gnu11`, and the `-Werror=...` rules in `frontend_base_flags()`).
   - Provide an in-memory include resolver restricted strictly to `src/` and `src/__c2include/` (matching `frontend_write_vfs_overlay` semantics) that records every resolved relative header path directly in a `Vec<str>` for `cache.blood`, bypassing `headers.json` and `-MD -MF` depfiles.

3. **Dispatch inside `compiler/src/frontend.blood`**
   - Update `frontend_probe(ws)` to select the native frontend (e.g. via build feature or `C2BLOOD_FRONTEND=native|clang` toggle during bring-up) and return `FrontendInfo { name: "blood-clang", version: ..., target: FRONTEND_TARGET }`.
   - Add an in-process lowering entry point (`frontend_parse_unit(...) -> (Tree, Vec<str>)` returning the `Tree` and exact header dependency list) and call `G.run_unit` directly from the driver/worker pool, skipping temporary `.json` AST files, `.d` depfiles, and subprocess spawns altogether.
   - Keep `frontend_dump_unit` / `frontend_dump_batch` / `frontend_dump_layout` working for the Clang fallback backend during dual-backend verification.

4. **Preserve fail-closed semantics and location fidelity**
   - Map unsupported GNU/MSVC attributes to `F_UNSUPPORTED_ATTR` with `val` set to the attribute name.
   - Preserve exact expansion-site `file`/`line`/`col`/`at`/`end`/`end_len` and spelling-site `sp_file`/`sp_at` so unnamed record locations (`FILE:LINE:COL`), `offsetof(...)` slicing, comment attachment, and source-excerpt diagnostics remain identical.

5. **Verify parity against the external Clang backend**
   - Run the compiler unit tests (`blood test` in `compiler/`) and ABI/negative test suites with both frontends.
   - Build catalog recipes with the native frontend and run `c2blood verify` against Clang-generated golden outputs — identical `Tree` semantics should yield **byte-for-byte identical** generated Blood files and `image_sha256` digests.

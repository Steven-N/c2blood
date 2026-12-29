# Adding a library

1. Choose a lowercase recipe key. Copy `recipes/answer` to `recipes/myport` and replace the sample files in its `src` with reviewed sources. Set the package and namespace to `myport`. List files, translation units and expected C definitions explicitly. Use one translation unit per independently compiled C file. For a single-header implementation, see the [QOI recipe](../recipes/qoi/recipe.json).
2. For an upstream archive, add its HTTPS URL, top directory, verification note and SHA-256 to `sources.lock.json`. Set `source` in the recipe to the lock key. Use `./c2blood fetch myport` once. Include the upstream notices in both `files` and `notices`. Review each update before changing the pin. Never edit the staged archive.
3. Run `./c2blood analyze myport` and then `./c2blood build myport`. Address unresolved dependencies by selecting additional translation units, switching off unwanted features with upstream configuration, or implementing a tested portable runtime operation.
4. Read the emitted method signatures in `catalog/packages/myport/generated/code_unit_*.blood`. Write your API in the parent package beside package.blood. Open the namespace you selected. `machine()` constructs a fresh context using embedded data. When there are C constructors it also runs them and can fail with `myport.mem.Thrown`. Call methods inside `provide { myport.code.call.All }`. Bound counts before converting them, use `defer` for every acquired guest resource, translate runtime failures into a public error, and return owned copies. See [blocks.blood](../catalog/packages/lz4/blocks.blood).
5. Add sibling Blood tests. Compare an independently compiled pristine native reference and run a consumer outside your development package. Run `./c2blood build myport`, `./c2blood test myport` and `./c2blood verify myport`. Native tests for a new package must be supplied by the porter. Keep test-only C out of the package.

## Recipe fields

All paths are relative to the staged input root unless indicated. Absolute paths, traversal, symlinks, arbitrary compiler switches and unknown fields are rejected.

| Field | Meaning |
| --- | --- |
| package, namespace | Independent package name and Blood prefix. Use lowercase identifiers. Namespace defaults to the package name. |
| source | Optional lock key. Omit for local files under the recipe's src directory. |
| files | Nonempty list of staged paths or glob patterns. Only regular files are copied. |
| units | Objects with `path` and optional `name` (defaults to file stem), `flags`, `includes`, `defines`, `isolate`. The last prefixes the definitions of a standalone program for multi-test builds. |
| defines, includes, flags | Object of literal macro values and two lists. Common options precede per-unit options. The allowlist in tools/inputs.py includes C99, C11, C17, GNU variants, wrapv and selected warnings. |
| exports | Required C definitions checked at link time. All externally defined functions are translated, plus reachable static ones. This field asserts the expected API and does not prune code. |
| runtime | Include `core`. Add `text` for number, string and printf formatting, `sort` for qsort, `control` for structured longjmp, or `capture` with text for test-only in-memory output. |
| notices | Paths to upstream license and notice texts copied into the package. |
| extra, support | Extra source inputs from the recipe's src directory, or portable Blood runtime files relative to the recipe. Both are translation-only. |
| patches | Recipe-relative JSON files. Each is an ordered list of objects with `file`, `before`, `after` and `reason`. Exact byte matches must occur once. Patches touch only scratch copies. |

A second `build --out trial myport` installs into `.local/exports/trial`. Generated files have an ownership ledger and hashes. Move any handwritten changes to sibling files before rebuilding. Never edit the generated directory or copy a cache into source control.

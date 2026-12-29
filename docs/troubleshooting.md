# Troubleshooting

Start with `./c2blood --help` and `./c2blood analyze answer`. All paths below are relative to the release root. Run commands from a writable copy. `./c2blood job` uses the checked-in packages and is a quick independent check even when staging fails.

| Diagnostic or symptom | What to check |
| --- | --- |
| `missing tool or input` | Inspect the executable named in the error. Use Blood 0.0.24 and Apple Clang 17. Set `C2BLOOD_BLOOD` or `C2BLOOD_CLANG` to the full executable path when discovery picks the wrong one. |
| `input missing` | Stage the archive at `.local/inputs/KEY.tar.gz` using the exact key from [the lock](../sources.lock.json). `./c2blood fetch --all` downloads missing archives when online. |
| `SHA-256 mismatch` | Keep the suspect file for inspection outside the inputs directory. Obtain the exact original release again, verify its origin and run fetch. An existing bad file is never silently replaced. |
| `unknown recipe`, `duplicate key` or `unknown keys` | Check the spelling of the recipe directory and its JSON fields. Repeated keys are errors even if the values agree. |
| `unsupported compiler flag` or `invalid value for define` | Use the allowed flags and plain macro values in [the manifest reference](porting.md#manifest-reference). Supply includes as directories. The CLI runs argument vectors directly. |
| `file not found` or `missing source files` | Check the archive root, filename case, selected headers and per-unit includes. Clang's overlay exposes only staged files and the synthetic C headers. Ambient host includes will not help. |
| `expected a reason and one exact match` | Review the staged source and patch after any pin change. The old UTF-8 byte sequence must appear exactly once, even counting overlapping occurrences. |
| `unsafe path`, `unsafe symlink`, `non-package export directory` | Use a new relative destination below `.local/exports`. `--out "fresh A/lz4"` works. Use ordinary directories, outside other packages and their generated outputs. |
| `modified or unrelated files`, `unrelated directory` or `refusing to replace unowned output` | Save local work first. Keep custom files beside `generated/`. Restore that entire generated directory from a known-good copy or use a fresh output name. Editing the ledger defeats the ownership check. |
| `generated files are out of date` | Verify the compiler versions, headers, recipe and source pin. Inspect differences in a fresh output first. Run `build` and then `verify` for each affected package. A change in the compiler fingerprint alone changes the ledger. |
| `unresolved function`, `unresolved global` or `unresolved callback` | Add the defining unit or required portable runtime module. Make sure conditionals and prototypes match across files. Reduce an unsupported dependency to a fixture before implementing it. |
| `duplicate definition` or `incompatible signatures` | Look for two copies of a single-header implementation, mismatched per-unit macros, array extents, return types, or a different layout behind a pointer. Share one authoritative declaration. |
| `missing declared exports` | Check each promised C name against definitions in the chosen configuration. A header declaration alone is insufficient. |
| `unsupported static initializer`, `unsupported type` or `variable array bound` | Isolate the smallest source that exhibits it. Check [the ABI restrictions](compatibility.md). Preserve the reproducer and compare to native C before extending the lowering. |
| An error in `api.blood` during build | The candidate failed the wrapper check. Inspect the translated signature, namespace, callback layer and `fails` clause. Use a trial package to review a changing API. |
| `service_wiring` mentioning `cjson.mem.Calls` | The callback layer belongs to another package. Keep each wrapper's `provide` local. The combined consumer test deliberately exercises this error. |
| `mismatch at seed` | Retain the input, native expectation and guest reply in `.local/build/failures`. Inspect the seed and comparison group. The case generators live in [tools](../tools). |

Generation holds a local lock. A concurrent build waits. After an interrupted command, check whether it has stopped, then verify the package. Each successful installation swaps the complete generated directory of one package. A multi-recipe command can finish earlier packages before encountering an error in a later one. A stale working folder under `.local/build` is never proof of success. CI removes its old result at entry and writes the new result only on success.

For compiler-only checks run `./ci conformance`. For deliberate failures run `./ci negative`. For repeated failures, reuse and memory checks run `./ci stress`. To replay individual generated programs by zero-based ID, use

~~~sh
python3 -B tools/conformance.py 3 17 29 33 126
~~~

A program's seed is the generator base plus its ID. The runner uses all three salts. Published C cases have their own five-digit file IDs and an explicit [exclusion table](../tools/conformance.py). Read [the report](../REPORT.md) for the difference between expected rejection, unsupported input and a semantic failure.

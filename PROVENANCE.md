# Source record and notices

`c2blood` itself (compiler, runtime, headers, driver, generated support templates, and standalone fixtures) is licensed under the [MIT License](LICENSE), with retained BSD-3-Clause University of California notices on the optional `sort` and `scan` runtime modules ([notices/BSD-3-Clause-UCB.txt](notices/BSD-3-Clause-UCB.txt)). Translated upstream C libraries retain their own upstream licenses and notices.

## One source export

The starting point was committed Vampire Tap revision `8cc61a6b2a39cf5a9f5be217fc7a380a02e56de7`. The independent sibling was created first. Read-only Git operations selected the commit and paths and wrote one tar archive with optional locks and lazy fetching disabled. The saved archive had 282 entries, no links and SHA-256 `7fbd5377380164d3ebff0bc702fc248dd23f4280c54c1a1158a67a94751a5b35`. Paths and entry types were checked before extraction. The pin, selection and pre-edit file hashes are in [snapshot.json](evidence/snapshot.json). `port/cenv/units.lib` was absent at this revision.

Only the staged copy was used subsequently. No worktree, Git objects, cache, downloaded C sources, Wireshark output or binaries were borrowed. The original shell programs were read as text. They reference a parent checkout, user caches and environment-provided paths, write files, replace directories and invoke external tools. None ran here. The raw copy is excluded from the release.

### What the old standalone test did

`tests/port/torture.sh` built `port.main` with Blood optimization level 2. With no response file, its Clang base was

~~~text
-target wasm32-unknown-unknown -fsyntax-only -nostdinc -fno-builtin -ferror-limit=0
'-Dvisibility(x)=' -U__SIZEOF_INT128__ -isystem <snapshot>/port/cenv/include
~~~

It dumped each JSON AST, invoked `unit TREE NAME SOURCE PREFIX alone` to isolate names and wrote code, symbol records and static segments. The shell copied runtime files, generated an application, called `link` over a unit list, and built the result. The runner provided host, runtime and dispatch services, read an external image, allocated argv in the guest, called the selected main, handled exits, flushed output and checked for faults. Its CPU-limited runs compared exit status and output with native Clang or supplied expectations. Some stages reused timestamp markers or retried with fewer units.

### What this project retains

| Origin | Destination and substantive changes |
| --- | --- |
| `port/package.blood` and `port/src` | [compiler](compiler). Blood frontend, AST reader, C type and layout calculations, expressions, structured and flattened control flow, initializers, callbacks, symbol resolution and delivery. Removed the application driver, path-dependent renaming, callback preferences, old link cache and widening pass. Added strict errors, layout and type checks, structured nonlocal exits, scoped arrays, simple record optimization and per-package output. |
| `port/cenv/include` | [include](include). Selected freestanding headers, with an adapted `setjmp.h`. Some declarations have no implementation. No overlay is required for catalog sources. |
| `src/rt` | [runtime](runtime). Selected memory, allocator, byte, text, formatting, numeric, sorting and math support. The dispatch service and reduced control module draw on `os.blood`, `except.blood` and the abort/assertion portion of `stdlib.blood`. No inherited random number, network, disk or process subsystem. Host state and in-memory capture are separate. |
| `tests/port/c` | [standalone fixtures](recipes/standalone/src). Fifteen adapted cases. Removed dependencies on OS output, undefined evaluation order and indeterminate locals after jumps. The application exception test is excluded. The protected jump, array, word, truth and lifetime fixtures are new. |
| `LICENSES/GPL-2.0-or-later.txt` and `LICENSE` | Recorded in [snapshot.json](evidence/snapshot.json) for historical provenance. Replaced in standalone `c2blood` by [LICENSE](LICENSE) and [notices/MIT.txt](notices/MIT.txt) upon copyright-holder relicensing to MIT. |

The native Blood [driver](compiler/src/driver.blood) and [CLI](compiler/src/cli.blood) (bootstrapped by `./c2blood`) run tools with argument lists, use isolated source trees and the restricted header view, embed relocated data and check candidates before publication (with a thin Python test adapter in [tools/build.py](tools/build.py)). [The compiler entry](compiler/src/main.blood) handles single-AST lowering, linking, layout emission, and the public CLI. [Unit generation](compiler/src/unit.blood) records troubles and [linking](compiler/src/link.blood) rejects unresolved or conflicting requirements. [Delivery](compiler/src/deliver.blood) resolves effect markers. [Renaming](compiler/src/rename.blood) is opt-in for independent programs. Unknown license identifiers are never filled in from a library name.

## Distinct rights and sources

* The imported Blood compiler, runtime, hand-written headers, and standalone fixtures originally carried `GPL-2.0-or-later` notices inside Vampire Tap because that application distributes Wireshark. None of Wireshark's C sources are present in `c2blood`. The copyright holder relicensed the standalone `c2blood` toolchain, runtime, headers, generated support templates, and standalone fixtures under the [MIT License](LICENSE).
* The runtime is **copied into each generated package** along with [notices/MIT.txt](notices/MIT.txt). The optional `sort` (`qsort`/`heapsort`/`bsearch`) and `scan` (`sscanf`) modules follow Apple's Libc / BSD implementations and retain their Berkeley Regents BSD-3-Clause notices both inline (`SPDX-License-Identifier: MIT AND BSD-3-Clause`) and in [notices/BSD-3-Clause-UCB.txt](notices/BSD-3-Clause-UCB.txt), which is automatically copied into any generated package that selects `sort` or `scan`. The scanner in the snapshot ended its disclaimer mid-sentence; the concluding line was restored from the matching disclaimer in the sort module. Translated upstream C code and embedded static data retain each upstream library's own license terms.
* Each package's `generated/provenance.json` identifies the exact pin, files and post-staging hashes, patches, manifest, flags, tool versions, compiler, driver, runtime, image and emitted files. The [lock](sources.lock.json) carries all URLs, release IDs, archive roots, SHA-256 values and the level of verification obtained. Local pins from HTTPS downloads detect changed inputs on later builds. They offer less assurance about the initial download than a publisher's signed manifest.
* The nine source archives remain separate inputs. Lua 5.5.1 core and tests matched the publisher's SHA-256 listings. LZ4 1.10.0 matched the inventory in the export. The two immutable header pins were also compared byte-for-byte with the raw commit versions. LZ4 1.9.4, the cJSON tags and the public C suite use locally recorded archive digests. No upstream installer, build script or test runner is executed.
* The native LZ4 fixture in [tests/fixtures](tests/fixtures) was produced by [the frame oracle](tools/frame_oracle.py) using the 1.10.0 reference and its recorded sample. Upstream Lua tests and public C tests are staged from the lock for verification only. They are excluded from the source archive. The Blood toolchain, Clang and platform tools are prerequisites and are never packaged.

| Upstream | Code and notice in the candidate |
| --- | --- |
| LZ4 1.10.0 | Four units including xxHash. [Library terms](catalog/packages/lz4/generated/upstream-0-LICENSE.txt) and the separate BSD two-clause notice in [xxHash](catalog/packages/lz4/generated/code_unit_xxhash.blood) name Yann Collet. |
| QOI `ffb2d2c` | Memory-only header. [MIT text](catalog/packages/qoi/generated/upstream-0-LICENSE.txt) names Dominic Szablewski. |
| cJSON 1.7.19 | One C unit. [Permission notice](catalog/packages/cjson/generated/upstream-0-LICENSE.txt) names Dave Gamble and cJSON contributors. |
| Lua 5.5.1 | Twenty core units plus a separate local embedding adapter. [Upstream notice](catalog/packages/lua/generated/upstream-0-lua.h.txt) at the end of the preserved header names Lua.org and PUC-Rio. The notice file is never compiled. |
| stb_rect_pack 1.02 | [Upstream terms](catalog/packages/atlas/generated/upstream-0-LICENSE.txt) include the MIT and public-domain alternatives. The MIT text names Sean Barrett. |

### Why LZ4 is unpatched

The snapshot's `port/cenv/tools/patches/lz4-1.10.0.patch` forces `reg_t` to 64 bits and forces offset tables (`byU32`) in places where a 32-bit build can choose pointer tables (`byPtr`). The guest really has narrower pointers and `size_t`. Those changes try to reproduce host match selection and compressed byte choices. Interoperability requires the same decoded bytes and error contract. Both current and alternate releases work with upstream's own choices. Keep the observed raw encoding differences visible. No catalog recipe applies a source patch.

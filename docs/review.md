# Maintainer review

Two independent read-only passes compared the initial LZ4 proof at `8f0a9f9` with `20235e5`. Both examined the emerging release scripts. The specification was the supplied implementation brief. The written engineering contract was the [porting guide](porting.md). No issue tracker or external repository was needed. Findings refer to that checkpoint.

## Standards

| Finding | Verification target |
| --- | --- |
| A patch could match twice with overlapping byte sequences | Require equal first and last match offsets and reject ambiguity through the CLI. |
| Local wildcards could select directories | Skip real directories and reject linked inputs. Exercise nested paths. |
| cJSON read an object key before validating the node, and used an unbounded string scan | Validate the whole node first. Bound reads by guest heap and byte budget. Exercise invalid pointers. |
| Lua lacked stack cleanup on some exceptional exits. A frame header was released only on the successful path | Check the state after copying results and defer cleanup on at-risk operations. |
| Block metrics omitted categories of expected rejections | Count wrong sizes, small buffers and truncations separately. |
| Rehearsal skipped the entire stress object in result comparisons | Retain workload, trial counts, limits and verdict. Omit only measurements that vary. |
| Release updates could mix old and new checksums | Validate both digests, stage a complete release and publish in one directory operation. |
| The catalog list was duplicated in CI and the rehearsal | Keep a single project-owned list for both. This was a maintainability judgment. |

## Spec

| Brief requirement | Finding and verification target |
| --- | --- |
| Reject unsafe outputs | Check the exports parent for links before preparing public and generated C test projects. |
| Machine-readable evidence | Check the stress workload and verdict as noted above. |
| Strict failure | Unknown initializers, floating constants and switch labels could fall back. Exercise a missing AST lowering and remove guesswork. |
| Valid layouts | Test packed and wide enum storage, including mixed signs. |
| Variadic calls | Slot writes could precede stack exhaustion detection. Test against a sentinel just above a full stack. |
| Conflicting symbols | Compare complete pointed-to records while still accepting a forward declaration in a client. |

Eight standards observations and six specification findings included one shared stress comparison issue. The highest concerns in each pass were unchecked wrapper reads and variadic writes above the guest stack. The specification review found no material scope additions.

## Resolution

All thirteen distinct findings were addressed. The revised unit reader reports unsupported initializers and labels, derives enum storage from target types and checks recursive record layouts by point of use. The runtime checks the complete argument area before writing the first slot. The ABI fixture retains a fully occupied stack with a sentinel, two disjoint large VLA scopes, enum values of different widths, and a valid client with an opaque type. The CLI exercises overlapping patches, nested wildcards, linked export roots, incompatible pointed-to records and an unsupported initializer.

The public API tests check invalid cJSON ranges, Lua and frame cleanup, maximum block size and reuse. See [full.json](../evidence/full.json) for the rejection and interoperation counts. After regeneration, the complete suite passed, including 7 ABI tests and 81 negative cases. A separate catalog run passed all 29 Blood tests. The release scanner rejected 12 synthetic invalid inputs. Seven publication checks covered first installation, replacement, preserving stronger evidence, different bytes for the same version, corruption of either digest target, and an unrelated file. The release rehearsal compares every stress field except timings and measured resident sizes.

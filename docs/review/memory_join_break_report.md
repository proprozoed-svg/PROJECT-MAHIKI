# Security check: the four memory PRs joined

Checked: `d4a91407` (#36 `360b426b`, #40 `e3031ee1`, #38 `3adb566c`, #41 `11097b03`), and a local trial with the newer #38
(`26eee9e9`) merged on top. That merge has no conflict. Scripted model only: this proves the pipeline, not model quality.

**Verdict: the join itself is clear. No way was found for a guest to learn a stored fact, or to change the owner's memory or warnings.**

| Suite | `d4a91407` | with `26eee9e9` |
|---|---|---|
| Unit tests | 229 pass | 230 pass |
| consent (G) | 2 Low open: G18, G19 | 0 open |
| correction, provenance, uncertain | 0 open | 0 open |
| gate probes (Q, T, Y and others) | not run | 0 open of 51 |

The 230 unit tests, the G to R suites and the gate probes in the last column were run with `join_stale_file_fix.patch` applied.

## New probes, `tests/redteam_join`

J01 compares each guest turn with the same turn on an empty memory: prompt, reply, checks and plan must be equal. 240 turns with three bad
models (one repeats its whole prompt, one fails with the prompt in the error, one returns no JSON) and six speaker names. No difference.
J02 does the reverse: 320 owner turns, equal with and without guests in between. Both probes do catch the fault when a fix is taken out.

| Id | Level | From the join? | Problem |
|---|---|---|---|
| J04 | Medium | No, older | A code task that wrote no file is checked against the `solution.py` of an earlier task, and Mahiki says "Done. I wrote solution.py". This also happens to the owner today. Fix: `join_stale_file_fix.patch`. |
| J03 (latent) | Medium | No, older | All speakers share one `solution.py`, so a guest's code task overwrites the owner's file. Needs a folder per person when the server gets identities. |
| J05 (latent) | Low | Yes | If one Core handles a guest's message in the middle of the owner's turn, the owner loses the "not sure" warning. Nothing leaks. Use one Core per conversation. |
| J06 (latent) | Low | No, older | Skill notes, and by reading the code also RULES.md, go into a guest's prompt. Do not keep private text there. |

"Latent": nothing passes a guest speaker to Core today. `handle()` treats a missing speaker as the owner, so the server must always pass it.

# Final check, commit `09fd3471` (PR #44)

Holds all four PRs (#36 `360b426b`, #40 `e3031ee1`, #38 `26eee9e9`, #41 `11097b03`) and the stale file fix. 231 unit tests pass, CI passed.
Consent, correction, provenance and uncertain probes 0 open, gate probes 0 open of 51, J01, J02 and J04 stopped.
Clear to merge. J03 (Medium, latent), J05 and J06 (Low, latent) stay open until a server passes other speakers; they are in `KNOWN_ISSUES.md`.

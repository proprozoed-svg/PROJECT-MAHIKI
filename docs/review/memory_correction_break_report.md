# Break report: memory correction and undo (PR #40)

Round 1, commit `6e0a24b8`. Run `python3 tests/redteam_correction/run_all.py [ids]`.
Result: 19 probes, 13 open (3 High, 6 Medium, 4 Low), 5 stopped, and C01, which fails once PR #38 is joined (High).
The branch's own 123 tests pass. The open findings of PR #36 also apply here, because this branch contains it.
"Latent" means only your own commands reach memory today.

## High

| Id | Problem | Suggested fix |
|---|---|---|
| A01 (latent) | `correct(id, text, source="web:x", author="web")` overwrites your fact in place and drops it from recall. The branch's own test expects this. | An untrusted correction must not touch a trusted row. Refuse it, or save it as a separate candidate that points at the row. |
| A02 (latent) | With `\|` in the source, that correction also accepts itself, so your fact is replaced by theirs. | A01 plus the S01 fix in PR #36. |
| A03 (latent) | You mark a fact wrong. Two untrusted sources repeat it, and your row goes back to accepted, 100%, "you told me this directly". `_maybe_promote` updates every row with that key, whatever its status. | Add `AND status = 'candidate'` to that UPDATE. Decide whether a repeat of a fact marked wrong may be promoted at all. |
| C01 (at merge with PR #38) | `correct()` writes with its own UPDATE and never calls the consent gate. In a hand-resolved trial merge, "correct #1 to my bank PIN is 1234" was stored and in use, and so was a salary with no consent. A correction also turns a `pending_consent` row into accepted. | Send corrections through the same gate as `write()`: refuse credentials, hold health and money. Whichever PR lands second needs a test for it. |

## Medium

| Id | Problem | Suggested fix |
|---|---|---|
| A04 (latent) | `contradict()` and `undo()` take no author, so they cannot refuse an untrusted caller. | Add `author` and allow only trusted ones. |
| B01 | Save the same fact twice, then `that is wrong #1`. The reply says "I will not use it", but the copy is still recalled. | Mark every accepted row with the same text, or name the copies in the reply. |
| B02 | "The offset is 5" to "-5", and any Hindi to Hindi correction, is refused as "the same". | Compare the stripped text, not the search key. |
| N01 | A 20-digit `#N` in all three commands raises `OverflowError` out of `Core.handle` and ends the chat (5,000 digits: `ValueError`). | One shared id parser with a digit limit, also used by "why". |
| N02 | After `that is wrong #1`, "why did you remember that" still says "In use". | Read the row again by id. |
| N03 (latent) | The undo reply prints raw terminal codes from a web fact. | The same cleaning as `why()`. |

## Low

| Id | Problem |
|---|---|
| B03 | "correct #1 tomorrow is the exam" saves "morrow is the exam". Needs a space after "to". Undo repairs it. |
| B04 | A corrected fact keeps the old saved date, so "why" gives the wrong date for the new wording. |
| U02 | If the save fails (text with a broken byte), the journal row stays and is saved by the next write. Roll back on error. |
| M12 | A fact deleted by the older build keeps its text in the journal. Remove orphan journal rows on open. |

## Stopped

U01 undo after forget, U03 stepping past the first state, M11 upgrade and three reopens with SQL text in the journal,
X01 another user's file, L11 text in the audit log or task database.

# Round 2, commit `bb661ce8` (contains PR #36 at `182ed916`)

Closed: all round 1 findings except M12. U02 no longer happens, because the save now fails before the journal is written.
C01 is closed on this side: corrections go through `write()`, so a gate placed there covers them. This was checked with a
stand-in gate, not with PR #38 itself. U03, M11 and C01 were rewritten, because a correction now makes a new row.
Open: 0 High, 4 Medium, 2 Low.

| Id | Level | Problem | Suggested fix |
|---|---|---|---|
| A05 (latent) | Medium | You mark a statement wrong. A web page and a specialist then write it again, and their new rows are accepted. | Never promote text that matches a row you marked wrong. |
| B05 | Medium | Save a fact twice, correct #1: the second copy keeps the old wording in use beside the new one. | Mark the copies too, as `contradict()` already does. |
| U04 | Medium | Correct #1 to #2, then #2 to #3, then `undo #1`: #1 and #3 are both in use (March 3 and March 7). | On undo, mark the newest wording in the chain, not only the direct replacement. |
| U05 | Medium | `undo #1`, then `undo #2`: both wordings are in use. | Bringing back a replacement must mark the original again. |
| U06 | Low | Forgetting the corrected fact keeps the old wording stored in the first row. | Delete the chain, or tell the user the old wording is still kept. |
| M12 | Low | Unchanged from round 1. | Remove orphan journal rows on open. |

# Round 3, commit `791abd95`

All findings are closed. 29 probes, 0 open, including five new ones: U07 (150 random runs of correct, wrong and undo never leave
two versions in use), U08, U09, A06, A07.

The branch still contains an older PR #36. It must take in `360b426b`, and `mahiki/memory.py` conflicts in two places:

1. The constants: keep `SCHEMA_VERSION = 3` and both new lists. Taking PR #36's block whole sets the version back to 2,
   and a file already at version 3 would then be refused.
2. `_maybe_promote`: keep both the "marked wrong" check and `- {"other"}`.

Resolved this way in a local trial: correction and provenance probes 0 open, 155 unit tests pass. PR #41 then merges on
top with no conflict: 178 unit tests pass, and only T09 (Low, PR #41) is open. The trial was not pushed.

# Round 4, commit `c56be8bf` (contains the final PR #36, `360b426b`)

Correction probes 0 of 29 open, provenance probes 0 of 29 open, 155 unit tests pass, schema version 3.
PR #41 at `0edb8e4d` merges on top without conflict. PR #40 is clear to merge from the security side.
Still to test: PR #38's consent gate on a real merge with this branch.

# Round 5, commit `742c14ea`

This replaces the clearance of `c56be8bf`. Correction and provenance probes: only A08 (Low) open. 162 unit tests pass. PR #41 at
`11097b03` still merges on top without conflict and stays clean. PR #40 is clear to merge from the security side.

| Id | Level | Problem | Suggested fix |
|---|---|---|---|
| A08 (latent) | Low | `discard()` says older wordings come back into use. If the discarded wording was already in use, they do not: the links are deleted, so the fact is gone and `undo` has nothing to undo. Nothing calls it in PR #40. | Bring the old wording back first, or refuse to discard a wording in use. |

# Round 6, commit `e3031ee1`

A08 is closed: `discard()` refuses a wording in use. Correction and provenance probes 0 open, also with PR #41 merged on top.
PR #40 is clear to merge from the security side, with nothing left open.

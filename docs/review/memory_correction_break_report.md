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

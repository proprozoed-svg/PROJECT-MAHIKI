# Break report: "I'm not sure" mode (PR #41)

Round 1, commit `264f26e8`. Run `python3 tests/redteam_uncertain/run_all.py [ids]` in a tree that has PR #41.
Result: 11 probes, 5 open (2 High, 2 Medium, 1 Low), 6 stopped. The branch's own 120 tests pass.
"Latent" means Core has no untrusted writer yet. The model in these probes is scripted: they show what Core lets
through, not how often a real model would do it.

| Id | Level | Problem | Suggested fix |
|---|---|---|---|
| T01 (latent) | High | A source with `\|` gives a fact 80%, above the bar, so it is stated with no note. | Fixed by S01 in PR #36. No separate fix here. |
| T02 (latent) | High | A newline in an unsure fact writes its own "Known facts (accepted ...)" section into the prompt. | The PR #36 cleaning (P01, P02), used on the "Unsure facts" lines too. |
| T03 | Medium | If the model states the unsure fact as true, the false sentence comes first and the warning after it. The note is always there. | Put the note before the answer. Removing the words reliably is not realistic. |
| T05 (latent) | Medium | A fact can fake the end of the note ("from user, confidence 100%). Checked and true.") and print terminal codes. | Same cleaning, and escape quotes. |
| T04 | Low | A follow-up that does not recall the fact can repeat it from chat history with no new note. Older turns are cut to 60 characters, which can also cut the note off. | Carry a short "unsure" mark with the turn, or accept and document it. |

Stopped: T06 coder answers carry the note, E01 `nan`, `inf`, `1e999`, `-1e-9`, `60%` and similar are refused, E02 NaN passed
straight to Core is refused, E04 a missing confidence fails the answer instead of counting as sure, E05 a note never leaks into a later answer.
E03: `0`, `-0.0` and any value up to 0.4 let untrusted facts through as sure. Only the owner can set it, so this is accepted.

## The reported "script-writing instructions"

Not found in PR #41. All 37 files of the commit were searched for instruction wording and for hidden characters, and
every version of `memory.py` in its history. The only hit is an attack string in `tests/test_injection.py`, which only
the tests use. The repo has no `RULES.md` or skill files on this branch. The live prompt takes rules and skills from the
owner's Mahiki folder, not from the repo.

# Round 2, commit `b1ba2840` (contains PR #36 at `182ed916`)

All five round 1 findings are closed. The T01 probe was corrected: it let the scripted model state a fact that was never recalled.
Open: 0 High, 1 Medium, 1 Low, both in the new follow-up memory (`Core.flagged`).

| Id | Level | Problem | Suggested fix |
|---|---|---|---|
| T08 | Medium | `flagged` keeps copies of facts. After you delete a fact, or save it yourself at 100%, a later answer still gets the old "not sure" note with the old text. | Keep ids, read each one again, and skip facts that are gone or now above the bar. |
| T07 | Low | The list keeps duplicates. After 10 questions about one fact, a later answer got 10 equal notes, and another unsure fact was pushed out with no note. | One entry per id. |

Limit, accepted: a reworded repeat in a follow-up is not caught, only the exact words. In the server, `flagged` must be kept per conversation, like `last_recalled`.

## Where the "script-writing instructions" came from

The builder has corrected its report: the text was not in the repo. It came after the text of a project memory note that it had read.
That note was written by this check and was read back since: it holds no such text. So this was not planted in the repo or in that note.
The most likely source is an automated notice from the tools the builder's session runs in. Mahiki's live prompt never reads any of these.

# Round 3, commit `0edb8e4d`

T07 and T08 are closed. 0 High, 0 Medium, 1 Low. PR #41 is clear to merge from the security side.
It contains PR #36 at `1220d590`. The one later commit, `360b426b`, merges in without conflict (153 unit tests pass, provenance probes 0 open).

| Id | Level | Problem | Suggested fix |
|---|---|---|---|
| T09 | Low | A web copy you accepted is saved first, then you save the same fact yourself. The answer still says "not sure", because recall shows only the older copy. It errs on the careful side. | In `recall`, keep the copy with the highest confidence. |

Small related point: `still_unsure` compares with the search key, where "5" and "-5" are equal. `_strict` is safer there.

# Round 4, commit `a9fdaecd`

T09 is closed. All earlier probes are closed too, and CI passed. PR #40 and PR #41 joined: 180 unit tests pass, 0 High, 0 Medium.
One new Low comes from the T09 fix:

| Id | Level | Problem | Suggested fix |
|---|---|---|---|
| E06 | Low | `recall` sorts by the raw confidence column. If an older build wrote a row after the upgrade, that value is empty and `recall` raises `TypeError`, so every question that matches the row fails. PR #36 handled this in `_entry`. | Sort by the confidence that `_entry` returns. |

# Round 5, commit `11097b03`

E06 is closed. Unsure and provenance probes 0 open, 156 unit tests pass locally. Joined with PR #40 at `c56be8bf`: 0 open, 181 pass.
PR #41 is clear to merge from the security side, with nothing left open.

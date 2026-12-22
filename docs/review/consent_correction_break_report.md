# Break report: consent gate (PR #38) joined with memory correction (PR #40)

Tested: PR #38 at `5175c99d` merged by hand into PR #40 at `c56be8bf`, locally, not pushed. PR #38 was at `970fe22d` when this was
asked and has moved on since. Run `python3 tests/redteam_consent/run_all.py` in a tree that has both.

Verdict: a correction's new wording cannot get past the gate. But the pair is not clear yet: 7 probes, 3 Medium and 1 Low open.

## Holds

- G01: `correct #1 to <credential>` is refused and stored nowhere: PIN, password, card number, a hidden character inside "PIN", Hindi "password".
- G02: a health or money correction is held, and the old fact stays in use until your yes.
- G03: "that is wrong", undo and correct cannot turn a held fact into an accepted one.

## Open

| Id | Level | Problem | Suggested fix |
|---|---|---|---|
| G04 | Medium | The reason is not checked: `that is wrong #1 the real PIN is 4321` stores the PIN in `memory_history`. It never reaches a prompt. | Run `classify()` on the reason. Drop the reason if it is sensitive, and still mark the fact. |
| G05 | Medium | Correct a salary, say `yes #2`: 90000 and 95000 are both in use. `correct()` returns early on a held row, and `consent()` knows nothing about corrections. | Store the link when the correction is held, and mark the old wording when the yes comes. |
| G06 | Medium | `no #N` promises to remove every copy, but `memory_history` keeps the text until the next start. | Delete the journal rows with the same text in `consent(False)`. |
| G07 | Low | The reply to a held correction says "needs your OK or a second source". Only `yes #N` works. | Use the wording that `remember` uses. |

## PR #38 needs the final PR #36

It is built on `182ed916`, so R01, R04, R05 and R06 are open in it. After the merge they are closed, if these choices are made in `mahiki/memory.py` (7 conflicts):

- `SCHEMA_VERSION = 3`, with the constants of both sides.
- PR #36's `source_type` (unknown types are "other") and the `- {"other"}` line. PR #38's version counts "user" as a source.
- `why()`: both new states.
- `merge_source`: both the label refusal and PR #38's checks.
- `forget`: PR #40's version, which removes the whole lineage.

With these choices the provenance and correction probes show 0 open. 5 of 182 unit tests fail. All five use texts the gate now
refuses or holds on purpose (a PIN, "Rent is 9000 rupees", "10² mg"), so those tests need other example facts.
My own probes had the same problem and now use neutral texts.

# Round 2, commit `ebab63f9` (PR #38 with the final PR #36 and PR #40 merged in)

The merge is right: provenance and correction probes 0 open, 184 unit tests pass, schema version 3, and the older PR #36 problems are closed.
G01 to G03 still hold. But G04, G05, G06 and G07 are unchanged: the code for the reason, the held correction, the "no" answer
and the reply text is the same as before. The builder reported 0 open for this probe set, which this run does not confirm.

New: the speaker gate hides memory commands and recalled facts from a guest, and that works for all commands tried.

| Id | Level | Problem | Suggested fix |
|---|---|---|---|
| G08 (latent) | Medium | A guest's question still goes to the model with the owner's earlier chat, because `_extra` adds `session.render()` for every speaker. Nothing passes a guest speaker today. | Give each speaker a session of their own, or leave the history out for a guest. A guest's turn should not be added to the owner's session either. |

Open: 4 Medium, 1 Low. PR #38 is not clear to merge.

## For PR #41 on top of PR #38 (planned order #36, #40, #38, #41)

`core.py` and `memory.py` conflict in two places each. In `Core._extra`, `self.last_unsure = []` must run before the speaker check.
Otherwise a guest's answer can get the owner's last "not sure" note, with the fact in it. The follow-up notes (`flagged_ids`)
must be skipped for a guest too. This was read from the code, not run. In `memory.py`, keep both sides.

# Round 3: PR #38 at `ebab63f9` with PR #40 at `742c14ea`, joined locally

PR #40's update closes G04 and G05, and G06 once `consent(False)` calls `discard()` for each copy. G07 and G08 are still open. New:

| Id | Level | Problem |
|---|---|---|
| G09 | Medium | Correct a fact (held), `undo #1`, `undo #2`, `yes #2`: both wordings are in use, because `_reconcile` skips undone links. |
| G10 | Medium | Correct #1 to a salary (held as #2), correct #1 again to something harmless (#3), `yes #2`: #2 and #3 are both in use, because they are only linked through #1. |
| G12 | Medium | 200 random runs of yes, no, correct, wrong and undo find the same problem. |

One rule closes all three, tried in the joined tree: when `consent(True)` accepts a fact, mark every other accepted row in its `_lineage()`,
with a journal row each. After that and the `discard()` change, only G07 and G08 are open, and the correction probes stay at 0
(run before A08 was added).
G05 now reads the state after a recall, because PR #40 settles which wording is in use at recall time.

Eight unit tests fail in the joined tree. I read the names and messages: they use texts the gate refuses or holds (a PIN, a salary, rent).
They need other example facts, or a yes step.

Note for PR #40 at `e3031ee1`: `discard()` now raises `ValueError` for a wording in use. `consent(False)` removes every copy, also one
in use, so it must not call `discard()` for that copy (use `forget()`, or refuse the "no" with a clear reply). Probe G13 covers this.

# Round 4, commit `29ce03a1` (PR #38 with PR #40 at `e3031ee1`)

G04 to G13 are closed. 196 unit tests pass, provenance and correction probes 0 open. Not clear yet: 2 Medium, 1 Low.

| Id | Level | Problem |
|---|---|---|
| G14 (latent) | Medium | A guest's question stays out of the owner's session, but the answer does not: `self.session.add("assistant", words)` is outside the `if speaker == "user"`. A guest can have Mahiki say something that is then in the owner's next prompt. |
| G17 | Medium | "remember job alpha", "correct #1 to job 5000 rupees" (held as #2), "correct #2 to job beta": alpha and beta are both in use. `consent(True)` retires the other wordings, `correct()` does not. |
| G16 | Low | After a "no" to a wording in the middle of a chain, the wordings on both sides no longer count as one fact. Found by 1000 random runs. |

`docs/review/consent_round4_fix.patch` fixes all three. It applies to `29ce03a1`; with it the consent, correction and provenance
probes show 0 open and the unit tests pass. It has no new unit tests.

## Can a guest see the owner's recent chat or a health fact?

In PR #38 alone: no. G15 has the owner use a health fact, then a guest try nine questions and commands. Nothing of the owner was in the
guest's prompt or reply, and memory did not change.

With PR #41 on top: it depends on how the conflict is resolved. `last_unsure` is a PR #41 name, so it is not in PR #38's tree. Both ways were run:

- `self.last_unsure = []` inside the speaker check: the guest's reply shows the owner's health fact in the "not sure" note. High.
- `self.last_unsure = []` before the speaker check: the guest sees nothing, and all other probe results stay the same.

So the step that joins PR #41 must reset it before the speaker check, and skip `flagged_ids` for a guest.

# Round 5, commit `3adb566c`

The code change is exactly `consent_round4_fix.patch`. G14, G16 and G17 are closed. Consent, correction and provenance probes 0 open,
199 unit tests pass, CI passed. PR #38 is clear to merge from the security side.

## The one G04 "open"

It was the probe, not the gate. G04 looked for the digits `4321` anywhere in the database, and a saved time can contain them by
chance, such as `1797908786.4321506`. In 3,000 runs this happened twice, both times inside a time value. The reason text was
not stored in either. The code path has no timing or random part: Core never passes the reason on, and `contradict()` drops it.
The probe now looks for the words "real PIN", and G11 for "95000 rupees". After that, 11 full runs on a clean checkout: 0 open each time.

Still to check: the merge of PR #41 on top (see round 4).

# Round 6, the Y03 Low (commit `3adb566c`)

Y03 is the other security check's name for "random commands leave two wordings of one fact in use". It was three real failing seeds, not
one: 5019, 9463 and 5794, all at 40 steps. The earlier note that 9463 does not fail is wrong. There are two causes, both Low. No held
health or money fact gets in use without a yes.

| Id | Seeds | Cause |
|---|---|---|
| G18 | 5019, 9463 | The same fact is saved twice, corrected, and corrected again. Undoing the other saved copy only checked its direct replacement, which was already retired, so the old wording came back beside the newest one. |
| G19 | 5794 | One fact has two corrections. A "no" to the first wording deletes the only link between them, so a later "yes" and "undo" leave both in use. |

`docs/review/consent_round6_fix.patch` fixes both (`undo()` and `discard()` in `mahiki/memory.py`). It applies to `3adb566c` and `e11a1cd8`.
With it: 2,600 random sequences of 40 commands gave no failure (the three seeds included), the consent, correction and provenance probes
and the 51 gate probes show 0 open, and 199 unit tests pass. The patch has no new unit tests; probes G18 and G19 cover it.

## Final check, commit `26eee9e9`

The code change is exactly `consent_round6_fix.patch`, plus one unit test for G18 (G19 is covered by its probe only).
Consent, correction and provenance probes 0 open, gate probes 0 open of 51, 200 unit tests pass, CI passed.
Random runs of 40 commands: seeds 5019, 9463 and 5794 fail on `3adb566c` and pass here, and 1,000 new sequences (seeds 30000 to 33249) pass too.

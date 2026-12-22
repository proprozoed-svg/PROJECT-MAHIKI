# Security check: memory joined with the server (PR #45, `1b182281`)

Scripted model and made-up data: this proves the pipeline, not model quality.

**No High. 3 Medium, 2 Low. `docs/review/service_memory_fix.patch` closes the three Mediums.**

| Suite | `1b182281` | with the patch |
|---|---|---|
| Unit tests | all pass | 1,602 pass |
| consent, correction, provenance, uncertain | 0 open | 0 open |
| gate probes | 0 open of 51 | 0 open of 51 (Y01-Y03 once passed the 20 s limit on a busy machine; they pass when run alone) |
| join | J03, J05 open, as agreed | same |

## New probes, `tests/redteam_service`

| Id | Level | Result | Problem |
|---|---|---|---|
| V01 | High | stopped | 11 wordings of a password in a real memory command: kept in no file, prompt or export. |
| V02 | Medium | open, patch | A small slip makes it an ordinary message: "please remember my bank pin 4321", "remember:my ...", "correct #1 my ...". The secret goes to the model and stays in the chat, and the export has the chat. |
| V03 | Medium | open, patch | A held health or money fact stays in the chat history, so it goes to the model with the next message, before any yes and also after a no. With the cloud route on, that is the cloud model. `KNOWN_ISSUES.md` says that the chat is kept, but not this. |
| V04 | Medium | stopped | Three people talking at once, 75 turns: no reply, fact list, chat or prompt held anything of another person. |
| V05 | Medium | stopped | Text of one conversation does not reach another one's prompt, or a one-off message. |
| V06 | Low | open, known | "Why did you remember that" explains the last answer of any conversation of that person. |
| V07 (latent) | Medium | open, patch | #44 had `handle(message, speaker)`, the join has `handle(message, session, speaker)`. An old call `handle(text, "guest")` now runs as the owner. No caller does this today. |
| V08 | Low | open | "that is wrong #1" and "undo #1" in a loop add journal rows without a limit. The 2,000 fact cap does not count them. |
| V09 | Medium | stopped | After "forget", no earlier wording is left in the memory database or the memory files of the export. |

## The patch

- V02: a near miss of a memory command that holds a credential is refused before the model. Cost: a question that starts with "remember" and has a word such as "token" in it is refused too, as `remember ...` itself already does.
- V03: for memory commands, the chat keeps a note in place of a health or money text, in the message and in the reply. Cost: an old chat shows the note, not the words. Memory still has the fact after a yes.
- V07: `session` and `speaker` must be named in the call.

Still true after the patch: a password in an ordinary message stays in that chat, unless `redact()` knows its shape.

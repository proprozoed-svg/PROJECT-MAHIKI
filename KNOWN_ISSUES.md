# Known issues

## Memory consent and corrections (PR #38)

- **Detection is keyword and pattern based.** A sensitive fact that uses none of the listed words is stored
  as an ordinary fact, and a harmless fact with a listed word is held for your yes.
- **Held text is not encrypted** in the memory database.
- **No per-person identity yet.** "Owner" means the trusted `user` author. Real multi-user needs an identity
  from the server layer.
- **Yes and no for held facts go through chat only** ("yes #N" / "no #N"). No screen or button yet.

## Before a server passes other speakers to Core

Nothing does this today. Found by the security check of the joined memory branches (`docs/review/memory_join_break_report.md`).

- **Always pass the speaker.** `Core.handle()` treats a missing speaker as the owner.
- **One folder per person (J03).** Everyone shares one `solution.py`, so a guest's code task overwrites the owner's file.
- **One Core per conversation (J05).** A guest's message handled in the middle of the owner's turn removes the owner's "not sure" warning.
- **No private text in skill notes or `RULES.md` (J06).** Both go into guests' prompts.

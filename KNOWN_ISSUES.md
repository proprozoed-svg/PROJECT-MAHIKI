# Known issues

## Memory consent and corrections (PR #38)

- **Y03 (Low, open):** a long random sequence of `correct`, `wrong`, `undo`, `yes` and `no` commands can leave
  two wordings of one fact in use. Reproduced with seed 5019, 40 steps, in the probe loop
  `redteam/gates/memory_probes.py` (Y03). Seed 9463 did not fail. No High or Medium impact: a held sensitive
  fact still never gets into use without your yes, and a no still removes every copy. The cause is not yet found,
  and widening the undo lineage to `copy-of` links did not fix it.
- **Detection is keyword and pattern based.** A sensitive fact that uses none of the listed words is stored
  as an ordinary fact, and a harmless fact with a listed word is held for your yes.
- **Held text is not encrypted** in the memory database.
- **No per-person identity yet.** "Owner" means the trusted `user` author. Real multi-user needs an identity
  from the server layer.
- **Yes and no for held facts go through chat only** ("yes #N" / "no #N"). No screen or button yet.

# Backend break report (Opus tester and breaker)

Target: `claude/backend-init-on-tasks` at **`{HEAD}`**. The full final run was on `39494b3b`
(re-fetched right before it). `ce154044` (an alert hook, 56 lines) landed during that run, so every
FAIL row plus the approval rows were run again on `ce154044` with the same verdicts; those rows show
the `ce154044` proof.
Plan: `docs/review/backend_attack_plan.md` on `claude/review-backend` (40 attacks, M1-M8).
Final run finished {RAN_AT}: {TALLY}.
No product code was changed. Every attack is a runnable probe in `tests/redteam_backend/`.

## How this was run

- Live loopback server: `python -m mahiki serve --port 0` in a child process (`Live`), or the real
  `make_server()` on a thread so a probe can step the background worker by hand (`InProc`). Both
  answer real HTTP on 127.0.0.1. TLS probes use a self-signed certificate made with `openssl`.
- The real CLI (`python -m mahiki ...`) in temp `MAHIKI_HOME` folders, next to the running server.
- A stub model server on loopback plays Ollama's OpenAI API (it can sleep, or act hostile and ask
  for a tool). Results with it prove the pipeline, not model quality.
- Root in a Linux container. Probes that need a non-root account run as uid 65534 with `setpriv`.
- Run it yourself: `python3 tests/redteam_backend/run.py` (about 15 minutes; `-k a05 -k m4` for some).
  A test that passes means the attack was stopped. A failing test means the attack worked.
  The folder has no `__init__.py`, so the repo's own `python3 -m unittest` does not pick it up.
- The builder pushed fix commits while this ran (62d8e60a, c92b1059, 0e1da424, 39494b3b, ce154044).
  The probes were updated for the new rules (device keys on every route, the user's key and an
  action hash to approve) and re-run on the newest head. The columns `f7f3e2d8` and `62d8e60a`
  show the verdict on those earlier heads. `new` means the probe did not exist yet.
- Scaled down where the full number only repeats the same line: 3,000 bad logins (not 100,000),
  5,000 approval requests (not 100,000), slow model 8 s (not 120 s). Each row says what it sent.

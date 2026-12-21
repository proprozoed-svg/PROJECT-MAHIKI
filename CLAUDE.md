# CLAUDE.md

Working rules for this repo (MAHIKI first slice).

- Python 3.11+, standard library only. Do not add dependencies without a reason written in ARCHITECTURE.md.
- Run tests with `python3 -m unittest` from the repo root. Never say a test passed unless you ran it.
- Inspect before changing. Smallest working change. Do not restructure for a small bug.
- Workers (specialists) never get tools. Side effects go only through `ToolGateway`.
- Acceptance checks are written by Core before work starts. Never let a worker write its own checks.
- Generated code is never executed in this slice. Checks use `py_compile` only.
- Keep the scope to the blueprint's Phases 0-2. Voice is allowed only behind a pluggable interface (`desktop/mahiki_desktop/voice.py`), and no audio library is added until ARCHITECTURE.md gives a reason. A static companion placeholder is allowed in the desktop app (`desktop/mahiki_desktop/views/companion.py`): QPainter shapes only, no art files, no new packages. No browser or swarm yet.
- Do not log message content or secrets. The audit log records argument names only.
- Tests with a scripted model prove the pipeline, not model quality. Say so when reporting.
- Do not push or open a PR without the owner's OK.

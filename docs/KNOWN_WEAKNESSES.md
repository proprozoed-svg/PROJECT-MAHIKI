# Known weaknesses

Things the red-team probes did not run, or that are known to be untested here.

- **A19, Windows device names (CON, NUL, aux.txt).** Not run: no Windows machine in the test environment. Linux treats these as plain names.
- **A26, promotion of a memory fact by two source types.** Not reachable over the API yet: only the user's own "remember" writes memory. The unit-level case auto-accepts a fact from two source types. Fix when candidate writers arrive: count two sources only if they are independent.
- **A11, corrupt admin.json as an unprivileged account.** The root half passes. The unprivileged half did not run in the test container (repo folder is root-only there).
- **Windows permissions.** File modes and owners are not enforced on Windows; the server warns instead.
- **Model quality.** All red-team and regression runs use a scripted model. They prove the pipeline, not model behaviour.
- **Admin key recovery.** If admin.json and admin.rotated are both deleted, the old file key works again. Keep the data folder private.

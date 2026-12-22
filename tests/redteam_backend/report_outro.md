## What the builder's fixes closed (verified by the probes, not by reading the commit)

- W1: a disabled or deleted user's queued task no longer runs, the folder no longer comes back,
  `bg_tasks` rows are purged, and approvals given before a disable are revoked (A15, M4, M5).
- W2: two processes and eight threads keep `auth.jsonl` and `journal.jsonl` verifiable; a torn last
  line is moved to `.torn` and the server starts; a missing head file now fails `verify()` (A29-A32).
- W4: a stolen session token alone cannot approve a tier-3 action (needs the key again), the task
  route approval expires, pending approvals are capped at 50 (X3, A39, X4 task route).
- W5: GET or DELETE with a body, chunked, CL+TE and two Content-Length no longer smuggle a second
  request; two X-Forwarded-For lines no longer let the client pick the address (A37, M6).
- Should-fix: auth.jsonl growth is capped per minute, `models.json` is 0600, a non-loopback
  `MAHIKI_LOCAL_URL` stops the server (A08, A36, A35 second half).

## What I could not run

- **Windows**: paths, device names (A19), ACLs on the admin key file, `rmtree` of open SQLite files.
- **Real TLS behind a real reverse proxy** on a real network: TLS was real (self-signed, loopback and
  the container's own address), the proxy was simulated with `--trusted-proxy 127.0.0.1` and hand-made
  `X-Forwarded-For` lines.
- **Real Ollama**: a stub model played it. Stored prompt injection (A27) shows the gateway holds a
  hostile tool request at approval; whether a real model obeys stored text was not tested.
- **A26** is not reachable over the API on this commit (only the user's own `remember` writes memory);
  the unit-level result is in its row.
- PySide6 desktop showing the approval text; a slow disk or a full disk; more than 4 CPU cores.

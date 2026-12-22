# MAHIKI backend

Local backend for MAHIKI. A desktop app (Windows, Linux, macOS) talks to it over HTTP with JSON.
There is no web UI. The API contract is in [docs/API.md](docs/API.md). Read that first.

## Run

Python 3.11+ and the standard library only. No install step.

```
python3 -m mahiki adduser "Your Name"   # prints a key once. Keep it.
python3 -m mahiki serve                  # http://127.0.0.1:8765/api/v1 (another machine: docs/SERVER.md)
python3 -m mahiki chat --user "Your Name"  # terminal chat (key from MAHIKI_KEY, or a prompt)
python3 -m unittest                      # run the tests from the repo root
```

Data lives in `MAHIKI_HOME` (default `~/.mahiki`). Each user has a folder under `users/<id>/`
with their own memory, tasks, settings, skills, sandbox and audit log.

## Users

- Login needs the name and the key. The name alone does not identify a user.
- Keys are random. Only a SHA-256 hash is stored on disk.
- Sessions end after 30 minutes idle, or 12 hours after login. Logout ends one at once.
- 5 wrong logins in 10 minutes lock a name for 15 minutes (HTTP 429).
- Lost key: `python -m mahiki reset-key NAME` on the server machine. New key, shown once.
- Check the setup: `python -m mahiki doctor` (read-only, no network; each FAIL says the fix). See docs/SERVER.md.
- Wrong name and wrong key get the same answer.
- Every user action is written to an append-only journal (see docs/API.md, Journal).

## Layout

| File | Role |
|---|---|
| `mahiki/api.py` | HTTP routes, host check, CSRF header, bearer token check |
| `mahiki/service.py` | every API call; takes the acting user first; one lock |
| `mahiki/users.py` | named users, hashed keys, tokens |
| `mahiki/workspace.py` | per-user folder: memory, tasks, settings, skills, sandbox, approvals |
| `mahiki/core.py`, `gateway.py`, `memory.py`, ... | the pipeline, unchanged in this round |
| `mahiki/notify.py`, `notify_store.py`, `notify_summary.py` | family alerts: SMS/WhatsApp senders, outbox, quiet hours, rate limits (off by default; docs/NOTIFY.md) |

## Safety rules (kept from the blueprint)

- Deny by default. Tier-3 actions need an explicit approval for that exact action, once.
- Model text is data. It cannot change rules, allow-lists or approvals.
- No OS-specific paths or shell calls. Paths use `pathlib`. Checks run with `sys.executable`.
- Files are replaced with `os.replace`, which works on every OS.

## Tests

`python3 -m mahiki task selftest` runs the queue under load (100 tasks, 3 users, a stop and the kill switch) in a temp folder and prints PASS or FAIL. Known weaknesses are listed in docs/KNOWN_WEAKNESSES.md.

`python3 -m unittest`: all offline (real-display tests skip without wmctrl, or off their OS). Background queue rules: `tests/test_background.py`. Tests with a scripted model prove the pipeline,
not model quality. See TESTING.md.

Tests that prove per-user isolation: `tests/test_isolation.py`. Login and key rules:
`tests/test_users.py`. HTTP contract and security checks: `tests/test_api.py`.

---

## What was tested

Each item names the test file that checks it. Run `python3 -m unittest` for all of them.

- **Background queue rules:** dry run writes nothing; grants cannot widen; tier-3 waits for one exact
  approval; kill switch cancels and refuses; restart recovery; step, time and retry limits; another
  user cannot see or stop a task. `tests/test_background.py`
- **Lease and recovery:** a live process's task is never reclaimed; an expired lease is; the owner
  renews its own lease. `tests/test_review_round3.py`
- **Stops inside a write:** a stop before the file is replaced leaves the old file and no temp file.
  `tests/test_review_round3.py`
- **Time limit:** counts failed tries too; a stuck step fails at the limit and is not retried.
  `tests/test_review_round3.py`, `tests/test_background.py`
- **Chat and background share one file lock:** neither write gets in while the other holds it.
  `tests/test_round4.py`
- **Mixed load:** 50 tasks (writes, reads, dry runs, stops, a kill switch) run in parallel with the
  worker. Completed writes are exact, no file is half-written, no temp files are left, and each
  user's journal chain verifies. `tests/test_round4.py`
- **Admin key and login locks:** wrong guesses are refused per address and per name, and the right
  key always gets in, including the kill switch. `tests/test_review_round3.py`,
  `tests/test_second_review.py`, `tests/test_hardening.py`
- **Owner-only data:** new files are 0600 and folders 0700; the startup check fixes loose modes and
  reports symlinks. POSIX only. `tests/test_review_round3.py`
- **Caps:** active and stored tasks per user, memory facts per user. `tests/test_review_round3.py`
- **Journal:** a dropped last line or a rewritten line is detected. `tests/test_review_round3.py`
- **Desktop tools:** deny by default, grant and app scope, dry run by default, no backend refuses,
  kill switch and stop block an open, each open journaled. Fake backend only. `tests/test_desktop.py`
- **Red team of the desktop tools:** injection through app names (options, shell characters, long and
  non-ASCII names) and window titles (control characters, instructions); a step changed to an app
  outside scope; an open after the kill switch; desktop.json edited mid-run. Each one is refused or
  treated as data. Also the task templates and the `task new` command. `tests/test_red_team_desktop.py`
- **X11 backend:** argument lists only, safe app names, output and time caps, a fixed app map,
  off by default, bad config refuses to start. Fake runner, plus a real-subprocess cap and time-limit
  test, plus a real `wmctrl` smoke test that skips where the tool is missing. `tests/test_desktop_x11.py`

---

## NOT_BUILT

Known test gaps and weaknesses are in [docs/KNOWN_WEAKNESSES.md](docs/KNOWN_WEAKNESSES.md).

Things this round does not do, and what would be needed.

- **Interactive web (clicks, forms, logins, POST).** Not built. `web.browse` (tier 1, auto-approved)
  is a plain GET of a public https page: no headers, cookies, body or login. Clicking and filling forms
  needs a real browser engine and a one-tap approval on every send, because a form submit can be
  irreversible. Until both exist, interactions are refused rather than opened.
- **Interactive app use beyond opening listed apps.** Not built. `app.open` stays tier 2 with one-tap
  approval. Typing, clicking and reading other apps' screens need the desktop backend on Windows and
  macOS and a gate per action.
- **Entry passphrase is per server, not per user.** `MAHIKI_ENTRY_PASSPHRASE` is one value for all
  users, supplied by the owner at deploy. Rotating it needs a restart. Not built: a passphrase per user.
- **Desktop control.** Off by default. `screen.list_windows` and `app.open` exist, with a Linux X11
  backend (`wmctrl`) that is off until `desktop.json` enables it. See docs/DESKTOP_CONTROL.md for
  tiers, setup and what is not built. Not built: app opening on Windows and macOS, Wayland, typing and
  clicks, screenshots. Windows and macOS have read-only app or window listing. `python -m mahiki desktop
  doctor` shows the active backend and runs a dry-run self-test. Read-only tools: foreground window, and on X11 an
  accessibility tree (off until `desktop.json` sets `accessibility`). Wayland is designed in docs/BACKENDS.md.
- **Task planning.** Not built. Steps are written by the signed-in user when the task is created.
  Models do not plan or create tasks.
- **Background notifications.** Not built. A task's result is read through `GET /tasks/{id}`.
  No push, email or desktop alert.
- **Background restart.** A running task is owned by one process through a 30-second lease,
  renewed every 10 seconds while its step runs. The server reclaims a task only after its lease has run out, so a
  crash is recovered at the next `serve`. A reclaimed step counts as one failed attempt and may run
  again. Writes in the sandbox overwrite, so a repeat is harmless; any future step with an outside
  effect needs its own idempotency key first.
- **Stops take effect after the current step.** A cancel or the kill switch is checked before each
  action, so a step already past that check finishes. A step holding its approval finishes too.
  A step that outlives `max_seconds` is marked failed but cannot be stopped part-way, so it may
  finish in the background.
- **Multi-process use.** The lease is in place, but the server is still meant to run as one process
  on one data folder. Two servers on one folder are not tested.
- **Background approvals.** An approval covers one exact action and is spent once it runs. Pending
  approvals and given approvals are stored in the database and survive a restart. An approval is
  dropped if its step was in flight at a crash, so that action must be approved again.
- **Background worker.** One worker thread per server process, started by `serve`. Not a separate
  service. Tasks do not run while the server is off. Only `serve` recovers tasks.
- **Desktop app.** Built by another thread against docs/API.md.
- **Real-network TLS.** TLS is built and tested with a throwaway certificate (tests/test_tls.py).
  Not yet tried from a phone or another computer on a home network. Self-signed only: no
  certificate renewal, no client certificates, no HSTS. See docs/SERVER.md.
- **Lockouts refuse wrong keys only.** A name is locked after 5 wrong logins and an address after 20,
  both for 15 minutes. A correct key always gets in, so the lock slows guessing without locking the
  owner out. Records are swept when stale and capped at 10,000. Needs a network-level limit as well
  for an attacker spread across many addresses.
- **Shared sandbox.** Background steps and chat write the same user sandbox folder without a shared
  lock, so two writes to one file at the same moment can race. The chat's own tools already have
  this window.
- **Stops inside a write.** `fs.write` and `fs.delete` honour a stop until the moment the file is
  replaced or removed. Writes go to a temporary file first, so a stopped write leaves the old file
  in place. Any future tool with a long outside effect (network, shell) needs its own stop point.
- **File permissions on Windows.** Modes are not enforced there, so the startup check only warns.
  Keep the data folder private yourself.
- **Caps.** Per user: 20 active background tasks, 500 stored tasks (oldest finished are dropped),
  2,000 memory facts. Other limits are not set yet.
- **Journal truncation.** The head (last sequence number and hash) is in its own file, so a dropped
  last line is found. Someone who deletes both files and rewrites the journal is not found.
- **Lockout records.** A locked name keeps its lock: a flood of other names cannot clear it. When
  every record slot holds a locked name, new names are refused with 429 until a lock expires.
- **Policy hooks.** Two default guardrails run on every call: an argument size cap, and a block on
  hidden paths. Richer policy (per-tool rules, per-user limits) needs the owner's rules.
- **One server process.** Per-user locks and the session check assume one server process. Two
  server processes on the same data folder are not supported.
- **Guardrail hooks against the model.** Specialists still have no tools. Their only route to a tool
  is a `tool_request`, checked by the gateway. Nothing checks the content of a model's reply.
- **Journal signing.** The journal chain shows edits and deletions, but someone who rewrites the
  whole file can hide them. Needs a signature or an off-machine copy of the last hash.
- **Conversation encryption.** Chat history is plain text in each user's `conversations.db`. Needs
  encryption at rest with a key the user holds.
- **Conversation search.** Not built. History is listed and opened by id only. Per-user export
  exists (`POST /export` with the key again, one per 10 minutes; `python -m mahiki export`).
- **Backup limits.** Each backup is a full copy: no incremental or deduplicated backups yet. The
  copy is not atomic across files (each file is copied at its own moment). Without `--encrypt` the
  backup holds the data in plain text. Encryption needs the optional `cryptography` package.
  Restore does not stop a running server first.
- **Offsite copies.** `backup --offsite DIR` copies a finished backup into a folder you name (a
  mounted drive, a synced folder) and checks it by SHA-256 and verification. The folder must already
  exist. There is no network upload, no cloud target and no retry queue. A copy that fails is
  removed; the local backup stays.
- **Scheduled backups.** `schedule-backup` prints cron, launchd and Windows Task Scheduler entries.
  Nothing is installed or run. Scheduled backups are not encrypted. The Windows entry was written
  but not run on Windows.
- **Export scope.** The export leaves out sandbox files, the skills folder and login keys. It is
  capped at 128 MiB of data.
- **Redaction is pattern-based.** It catches key-shaped tokens, and words such as password, pin,
  code, otp, cvv, token or key followed by "is", "=" or ":". Other secrets are stored as typed. A
  plain word like "code" in ordinary text is also redacted, so some normal text is over-redacted.
- **Status for cloud routes.** `GET /status` checks Ollama only. It does not test the cloud route's key or reachability.
- **Model pulls.** `/status` gives the `ollama pull` command. The server does not run pulls itself.
- **Token persistence.** Sessions end on restart. Needs hashed tokens in SQLite if wanted.
- **Key reset over the network.** Only on the server machine, by design. A remote admin path needs
  its own login and its own limits. HTTP user creation needs the admin key. It can be rotated on the
  server machine (`rotate-admin-key`), but it is still one shared secret. Behind a reverse proxy,
  set `--trusted-proxy` so the real client address is used (see docs/SERVER.md).
- **Backups.** The server has no backup command. A copy of the data folder made by hand still holds a
  deleted user's data until that copy is deleted too.
- **Migration.** The old single-user data at the top of `MAHIKI_HOME` (`memory.db`, `tasks.db`,
  `RULES.md`, `sandbox/`) is not moved into a user folder. Re-add facts after `adduser`.
- **Real local model.** Not run here: no Ollama in this container. Run `python3 scripts/check_models.py`
  on a machine with Ollama and the models pulled.
- **Windows and macOS runs.** Only tested on Linux (Python 3.13). The desktop backends for Windows and
  macOS are tested with fake calls; nothing has run on a real Windows or macOS machine yet.
- **Installers and autostart.** No packaging, no service setup for Windows, Linux or macOS.
- **Skills from `skills/`.** Not wired in. The backend reads only the per-user `skills/` folder.
- **Blueprint gates.** Only the parts listed in TESTING.md are covered. Real-model quality is not.
- **Rust gateway.** Not started. Python only.
- **CI run.** The GitHub workflow runs `python -m unittest`. It has not run on GitHub from here.
- **Old test warnings.** Some older tests leave SQLite connections open (ResourceWarning). They
  pass; the connections are not closed yet.
- **Spend cap counts the cloud route only.** Local model calls are free and are not counted. Token
  counts come from the provider's `usage` field. Before each call the estimate is rough, about three
  characters per token, so a cap can be hit a little early or late.
- **Pinned connections ignore proxies.** A request dials the checked address directly and does not use
  `HTTPS_PROXY`. A machine that can only reach the internet through a proxy cannot use remote calls yet.
- **Skill scanner is pattern-based.** It catches the listed patterns, not every hostile text. It is a
  gate before the owner's review, not a boundary. Any link in a skill is flagged, so a skill with a
  reference link must have the link removed before approval. There is no override.
- **Policy file has no editor.** `policy.json` is written by hand on the server. The CLI only checks it.
  Edits apply on the next call, with no restart.
- **Quiet hours pause new steps only.** A step already running finishes. A step that runs for longer than its
  time limit is still marked failed, as before.
- **Safe mode is all-or-nothing.** `python -m mahiki safe-mode on` limits every user to reads and pauses background tasks; there is no per-user safe mode and no timer. See docs/API.md.
- **Policy approvals use the tier-3 queue.** `ask` rules add no separate approval screen. The desktop app
  shows them with the other pending approvals.
- **Limit counters across processes.** Counters are in each user's `limits.db` (SQLite). Each check and
  count runs in one `BEGIN IMMEDIATE` transaction, so two processes on one data folder cannot both pass
  the same count. Tests cover two real processes (tests/test_limits_processes.py). Users still have
  one `MAHIKI_HOME` shared by every process; a network filesystem is not supported for it.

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

## Safety rules (kept from the blueprint)

- Deny by default. Tier-3 actions need an explicit approval for that exact action, once.
- Model text is data. It cannot change rules, allow-lists or approvals.
- No OS-specific paths or shell calls. Paths use `pathlib`. Checks run with `sys.executable`.
- Files are replaced with `os.replace`, which works on every OS.

## Tests

`python3 -m unittest`: 297 tests, all offline. Background queue rules: `tests/test_background.py`. Tests with a scripted model prove the pipeline,
not model quality. See TESTING.md.

Tests that prove per-user isolation: `tests/test_isolation.py`. Login and key rules:
`tests/test_users.py`. HTTP contract and security checks: `tests/test_api.py`.

---

## NOT_BUILT

Things this round does not do, and what would be needed.

- **Desktop control.** Not built. The background queue has no desktop tools: the only tools are
  `fs.read`, `fs.write` and `fs.delete` inside each user's sandbox. Screen, mouse, keyboard and app
  control need their own tools, each at its tier, and an owner decision on what they may touch.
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
- **Rate limits by address.** The lockout is per name. Many names from one address are not limited.
  Needs a per-address limit at the server. Failed-login records are capped at 10,000, oldest first.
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
- **Conversation search and export.** Not built. History is listed and opened by id only.
- **Redaction is pattern-based.** It catches key-shaped tokens, and words such as password, pin,
  code, otp, cvv, token or key followed by "is", "=" or ":". Other secrets are stored as typed. A
  plain word like "code" in ordinary text is also redacted, so some normal text is over-redacted.
- **Status for cloud routes.** `GET /status` checks Ollama only. It does not test the cloud route's key or reachability.
- **Model pulls.** `/status` gives the `ollama pull` command. The server does not run pulls itself.
- **Token persistence.** Sessions end on restart. Needs hashed tokens in SQLite if wanted.
- **Key reset over the network.** Only on the server machine, by design. A remote admin path needs
  its own login and its own limits. HTTP user creation needs the admin key, and that key is one
  shared secret with no rotation yet.
- **Migration.** The old single-user data at the top of `MAHIKI_HOME` (`memory.db`, `tasks.db`,
  `RULES.md`, `sandbox/`) is not moved into a user folder. Re-add facts after `adduser`.
- **Real local model.** Not run here: no Ollama in this container. Run `python3 scripts/check_models.py`
  on a machine with Ollama and the models pulled.
- **Windows and macOS runs.** Only tested on Linux (Python 3.13). The code avoids OS-specific
  calls, but nothing has run on Windows or macOS yet.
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
- **Policy approvals use the tier-3 queue.** `ask` rules add no separate approval screen. The desktop app
  shows them with the other pending approvals.
- **Limit counters across processes.** Counters are in each user's `limits.db` (SQLite). Each check and
  count runs in one `BEGIN IMMEDIATE` transaction, so two processes on one data folder cannot both pass
  the same count. Tests cover two real processes (tests/test_limits_processes.py). Users still have
  one `MAHIKI_HOME` shared by every process; a network filesystem is not supported for it.

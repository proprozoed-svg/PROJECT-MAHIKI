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

## Safety rules (kept from the blueprint)

- Deny by default. Tier-3 actions need an explicit approval for that exact action, once.
- Model text is data. It cannot change rules, allow-lists or approvals.
- No OS-specific paths or shell calls. Paths use `pathlib`. Checks run with `sys.executable`.
- Files are replaced with `os.replace`, which works on every OS.

## Tests

`python3 -m unittest`: 384 tests, all offline. Tests with a scripted model prove the pipeline,
not model quality. See TESTING.md.

Tests that prove per-user isolation: `tests/test_isolation.py`. Login and key rules:
`tests/test_users.py`. HTTP contract and security checks: `tests/test_api.py`.

---

## NOT_BUILT

Things this round does not do, and what would be needed.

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
  its own login and its own limits. HTTP user creation needs the admin key. It can be rotated on the
  server machine (`rotate-admin-key`), but it is still one shared secret. Behind a reverse proxy,
  set `--trusted-proxy` so the real client address is used (see docs/SERVER.md).
- **Backups.** The server has no backup command. A copy of the data folder made by hand still holds a
  deleted user's data until that copy is deleted too.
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

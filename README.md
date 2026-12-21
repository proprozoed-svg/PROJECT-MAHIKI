# MAHIKI backend

Local backend for MAHIKI. A desktop app (Windows, Linux, macOS) talks to it over HTTP with JSON.
There is no web UI. The API contract is in [docs/API.md](docs/API.md). Read that first.

## Run

Python 3.11+ and the standard library only. No install step.

```
python3 -m mahiki adduser "Your Name"   # prints a key once. Keep it.
python3 -m mahiki serve                  # http://127.0.0.1:8765/api/v1
python3 -m mahiki chat --user "Your Name"  # terminal chat (key from MAHIKI_KEY, or a prompt)
python3 -m unittest                      # run the tests from the repo root
```

Data lives in `MAHIKI_HOME` (default `~/.mahiki`). Each user has a folder under `users/<id>/`
with their own memory, tasks, settings, skills, sandbox and audit log.

## Users

- Login needs the name and the key. The name alone does not identify a user.
- Keys are random. Only a SHA-256 hash is stored on disk.
- Tokens last 12 hours and live in server memory, so a restart means logging in again.
- Wrong name and wrong key get the same answer.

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

`python3 -m unittest`: 154 tests, all offline. Tests with a scripted model prove the pipeline,
not model quality. See TESTING.md.

Tests that prove per-user isolation: `tests/test_isolation.py`. Login and key rules:
`tests/test_users.py`. HTTP contract and security checks: `tests/test_api.py`.

---

## NOT_BUILT

Things this round does not do, and what would be needed.

- **Desktop app.** Built by another thread against docs/API.md.
- **Remote access on a server PC.** `--allow-remote` exists, but there is no TLS, no login
  rate limit, and tokens only live in memory. Needs TLS (or a tunnel) and rate limiting first.
- **Lost key recovery.** A lost key cannot be reset yet. Needs an admin reset command.
- **Token persistence.** Tokens end on restart. Needs hashed tokens in SQLite if wanted.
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

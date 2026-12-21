# Smoke test: claude/backend-init-on-tasks

> **Note:** this run was made before the device allow-list. Every HTTP step now needs an `X-Device-Key`
> header (add a device with `mahiki device add --user NAME --name "..."`). Re-run the driver pass with the
> key before relying on these results.

Run on this machine (Linux, Python 3.13), loopback only, TLS off, in a fresh data folder.
Two passes:

- **Driver pass:** one server in one process on `127.0.0.1:8802`, with a scripted (fake) model
  (`ScriptedModel` with the test responder). The HTTP steps ran against it.
- **Command pass:** `mahiki` commands run as separate processes against the same data folder while
  that server was running, so changes from one process are checked in another.
- **Real stack pass:** `python -m mahiki serve` with the real model stack. Ollama is not installed
  here, so chat and status were checked for how they fail, not for model quality.

A scripted model proves the pipeline, not model quality. No real model was run.

## Results

| # | Step | Result |
|---|---|---|
| 1 | Health (`GET /health`) | 200 |
| 2 | Create two users (`adduser`) | ok, keys shown once |
| 3 | Log in both users | 200, 200 |
| 4 | Chat, Ann and Ben (scripted model) | 200, task done |
| 5 | Ann's and Ben's conversations | 200; each sees only their own (none kept for one-off chats) |
| 6 | Create a background task (dry run) | 201, state queued |
| 7 | Ben reads Ann's task | 404 (not found, no leak) |
| 8 | Ann cancels her task, then reads it | 200 ok, then state `cancelled` |
| 9 | Kill switch on, with the admin key only | 200, engaged |
| 10 | New task while the switch is on | 409 `kill switch is on; no new tasks` |
| 11 | Kill switch off without the admin key | 403 |
| 12 | Kill switch off with the admin key | 200 |
| 13 | Admin lists users | 200, Ann and Ben |
| 14 | Admin disables Ben, then Ben's old session | disable 200; session 401 |
| 15 | Ben logs in with the right key while disabled | 403 `this account is disabled` |
| 16 | Admin enables Ben, then Ben logs in | 200, 200 |
| 17 | Status (`GET /status`) with the scripted model | 200 (Ollama fields empty: no Ollama client in use) |
| 18 | Rotate the admin key (CLI) while the server runs | ok; old key 403, new key 200 |
| 19 | Disable Ann from the CLI while the server runs | Ann's session 401 at once; login 403 |
| 20 | Enable Ann from the CLI | login 200 |
| 21 | Delete Ben from the CLI: wrong typed name | `Not deleted.`, exit 1 |
| 22 | Delete Ben from the CLI: right typed name | `Deleted Ben and 5 file(s).`, exit 0; Ben gone |
| 23 | `doctor` | 0 failed, 1 warning (PySide6 not installed, optional) |
| 24 | `doctor --check-ollama` | Ollama not answering here: WARN with the start fix |
| 25 | `models`, `models set chat X`, bad name | list ok; saved, shown with source; bad name refused, exit 1 |
| 26 | `task templates`, `kill status/on/off` (CLI) | ok |
| 27 | Backup command | **not present on this branch** (no `backup` command or code) |
| 28 | Real `serve`, chat with no Ollama | 200, task `failed` with reason `model error`; no crash |
| 29 | Real `serve`, status with no Ollama | 200, `reachable: false`, pull lines shown |

## Bugs found and fixed in this pass

1. **Kill switch needed a session before the admin key (step 9).** `PUT /kill-switch` was marked as
   needing a signed-in user, so an admin without a session got `401 log in first`. The admin key is
   the gate for this route, as the API doc says. The route now checks only the admin key. A signed-in
   user without the key still gets `403`. Tests: `tests/test_smoke_fixes.py`, class
   `KillSwitchNeedsOnlyTheAdminKey` (5 tests).
2. **Audit journal chain broke with two processes (found by `doctor`).** The server and each CLI
   command kept their own chain position for `auth.jsonl`, so the records they wrote broke the
   chain. `doctor` reported `chain broken after record 12`. Each append now reads the end of the
   file first. Tests: `tests/test_smoke_fixes.py`, class `TwoProcessesOneJournal` (2 tests).
   Known limit: two processes writing in the same instant can still race between reading the end
   and writing. `doctor` would show it as a broken chain. A file lock would close that.

## Not checked here

- A real model (Ollama is not installed on this machine). Chat quality was not tested.
- Windows and macOS. Permission checks on Windows are not done by `doctor`.
- A backup command. None exists on this branch.
- TLS and other devices on a network. Loopback only.

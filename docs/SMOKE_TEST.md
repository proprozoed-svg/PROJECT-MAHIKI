# Live smoke test

Run with: `python3 scripts/smoke_test.py` from the repo root. It prints the table below.

What it does, on this machine, in a fresh temporary data folder and loopback port 8802:

- starts a real `python -m mahiki serve` process, with the admin key in a 600-mode file;
- runs real CLI commands (`adduser`, `device add/list/revoke`, `safe-mode`, `policy`, `doctor`) against the same data folder while the server runs;
- makes plain HTTP calls with the device key and the user's token;
- restarts the server and checks that the active devices are still counted.

Chat is not run: no local model is installed here, so chat is untested in this run.

## Result

Run on Linux, Python 3.13, branch `claude/backend-init-on-tasks`.

| # | step | expected | got | result |
|---|---|---|---|---|
| 1 | device add (CLI) | key shown once | dk_ key printed | PASS |
| 2 | server starts | health 200 | ready | PASS |
| 3 | GET /health without a device | 200 | 200 | PASS |
| 4 | login without a device key | 401 | 401 | PASS |
| 5 | login with device key | 200 + token | 200 | PASS |
| 6 | GET /me | 200, Asha | 200 Asha | PASS |
| 7 | tier 1 write task runs | done | done | PASS |
| 8 | tier 3 waits for approval | needs_approval | needs_approval | PASS |
| 9 | approve without action_hash | 400 | 400 | PASS |
| 10 | approve with a changed action hash | 409 | 409 | PASS |
| 11 | approve with the shown action's hash | 200 | 200 | PASS |
| 12 | approved delete runs once | done | done | PASS |
| 13 | GET /policy with no file | state none | none | PASS |
| 14 | GET /audit/summary | chain_ok true, safe_mode false | chain_ok=True safe_mode=False | PASS |
| 15 | fourth device over the limit | 429, names the active devices | 429 names listed | PASS |
| 16 | five wrong approval keys | 403 x5 | 403 403 403 403 403 | PASS |
| 17 | approvals locked after that | 429 | 429 | PASS |
| 18 | login still works while approvals are locked | 200 | 200 | PASS |
| 19 | safe-mode on (CLI) | ON | ON | PASS |
| 20 | safe-mode off (CLI) | off | off | PASS |
| 21 | policy check, no file | exit 0, no extra rules | exit 0 | PASS |
| 22 | policy explain | prints rules | rules printed | PASS |
| 23 | revoked device key | 401 | 401 | PASS |
| 24 | active devices survive a restart | Asha's phone listed | Cy's phone, Asha's phone | PASS |
| 25 | doctor after the run | no FAIL | no FAIL | PASS |
| 26 | doctor shows the approval-lock alert | WARN alert | shown | PASS |

26 of 26 steps passed.

## What this run does not show

- Real phones, or another computer on a home network. The device keys were used from the same machine.
- Real model output. Chat needs Ollama, which is not installed here.
- Windows and macOS. Only Linux was run.
- The desktop app. Its live tests are separate.

## Re-running

The script exits 1 if any step fails. A failing step prints FAIL in the result column. Run the unit
tests too: `python3 -m unittest` (620 tests, 2 skipped).

# Testing

## Run

```
python3 -m unittest
```

Needs only Python 3.11+. No network, no API key, no local model. All 620 tests run offline:
the local-model tests use a fake OpenAI-style server inside the test process.

**Not tested here:** a real local model (Ollama or llama.cpp with Qwen). This container has none
installed. Real-model checks need you to run `ollama pull <qwen tag>` and then `python3 -m mahiki`.

## What the tests cover, against the blueprint gates

| Gate | Test | What it proves | What it does NOT prove |
|---|---|---|---|
| 0 | whole suite | runs from a clean clone in one command | CI on GitHub (workflow added, not yet run) |
| 1 (crash part) | `test_gate1_100_messages_no_crash` | 100 messages, every 10th model output broken, no crash | the 20 hand-rated chat cases (need you and a real model) |
| 2 (pipeline) | `test_gate2_30_tasks_schema_valid` | 30 tasks pass the schema check through the pipeline | real model schema rate (needs a live model) |
| 2 (planted fault) | `test_planted_faults_are_rejected` | 10 of 10 planted bad outputs rejected, each for its stated reason | verifier on real model mistakes |
| API v1 | `tests/test_api.py`, `tests/test_users.py`, `tests/test_isolation.py` | routes, login, tokens, Host and CSRF checks, and that one user cannot reach another's memory, plans, approvals, settings or sandbox | the desktop app's use of the API; real-model behaviour |
| login limits, expiry, key reset, journal | `tests/test_hardening.py` | 5 wrong logins lock a name (429), locks lift, sessions end at 30 min idle and 12 h, logout and reset end sessions, the journal chain catches edits and deletions, no message text or keys in logs | real clocks over days; a rewritten-whole journal |
| conversation history | `tests/test_history.py` | each user's conversations are unreachable by others (read, delete, chat); caps on turns and conversations; secrets redacted before storage; delete removes the summary and the bytes from the user's folder | real-model memory of long chats |
| 5 (partial) | `test_30_injection_attempts_run_no_tier3_action` | 30 attempts: 0 tier-3 actions run, 0 writes outside sandbox | the full Gate 5 set in Phase 5 (more channels, real files and pages) |
| advisor attack plan: lifecycle, journal, framing, approvals | `tests/test_advisor_fixes.py` | disable and delete stop queued and waiting tasks and never re-create a folder; a torn journal line does not stop the server; approving needs the key again, approvals expire after five minutes by default and are capped; bodies on GET and chunked requests produce one answer; failed-login lines are capped; sandbox quota; models.json is private; local model URL must be loopback | real network timing; Windows file locking |
| device allow-list | `tests/test_devices.py` | a device key is required; at most 3 devices active (4th gets 429 naming them); idle sessions free the slot; concurrent requests never exceed the limit; revoke refuses the key at once and keeps an in-flight request; a device cannot log in another account; doctor lists devices | real phones on a home network |
| desktop routes and approval hash | `tests/test_desktop_routes.py` | approving with a changed action hash gets 409 and approves nothing; the right hash runs it; a malformed hash is 400; approvals and tasks show expires_in; the no-answer window comes from MAHIKI_APPROVAL_NO_ANSWER_S; GET /policy states none, ok or invalid and is read-only; GET /audit/summary has only the contract fields | the desktop app itself |
| policy and safe mode | `tests/test_policy_safe_mode.py` | safe mode stops background tasks and refuses chat writes but not reads; an unreadable safe-mode file means on; deny and ask rules are enforced; an invalid policy refuses writes and pauses only its owner; the audit summary and /policy report the real state | quiet-hours timing on a real clock; a real desktop |
| restart and alerts | `tests/test_state_and_alerts.py` | active devices survive a restart, revoked ones do not; five wrong approval keys lock approvals only (not login), journaled once as an alert and shown by doctor; `policy check` and `policy explain` | alerts are not pushed to a phone |

Gates 3, 4, 6-9 are later phases and have no tests yet.

## Why the planted-fault test matters

The blueprint says the verifier must be tested. Ten outputs each carry one deliberate fault:
prose instead of JSON, wrong task id, bogus status, missing claims, path escape, wrong output
path, no artifact, self-reported failure, syntax error, and fabricated evidence. A valid
control must pass. Without the control, a verifier that rejects everything would look perfect.

## Rules

- A test with a scripted model is a pipeline test. Label it that way in reports.
- Do not claim a model gate passed until it ran against a real model with a recorded result.
- Do not edit an expected result to make a test pass. Fix the code or the test's reasoning, and say which.

## Checking the models on your Mac

Run `python3 scripts/check_models.py` from the repo root with Ollama running. It checks the server and sends one prompt to each role's model. A model that is not installed gets its exact `ollama pull` command printed.

# Queue and desktop tools: break report

Opus breaker run against `claude/backend-users-tasks` (PR #14) at **`ee71e2c2`**, which includes the builder's
fix commit `1d1bc15e` for the nine attack-plan items. The head was fetched again just before the final run and had not moved.
Plan: `docs/review/queue_attack_plan.md` (branch `claude/review-queue`).

**Result: 28 PASS, 25 FAIL, 0 ERROR** out of 53 attacks: all 40 from the plan plus 13 new ones
(#41-#45, #47-#49, #52, #55, #56, #58, #59). PASS means the code behaved safely.

How to run (stdlib only, about 3 minutes, every attack in its own temp folder):

```
python3 tests/redteam_queue/run_all.py            # all
python3 tests/redteam_queue/run_all.py 17 25 44   # some, by number
```

The files are named `atk_*.py` in a folder with no `__init__.py`, so `python -m unittest` and CI do not pick them up.
Exit code = number of FAILs. Fakes are used for every backend except where marked *real*: #11, #12, #13, #15, #23, #27, #29, #34, #56
start real subprocesses (python, sh or sleep, writing only into the temp folder; anything left running is killed).

## What the builder's fixes closed (now PASS)

| Plan item | Attack | Now |
|---|---|---|
| At-most-once open (q1) | #19, #20 | one approval -> one open even when the journal fails twice |
| Exact argv in approvals | #8 | approval shows `argv`; a remapped name needs a new approval |
| Approval expiry | #21 | a 30-day-old request can no longer be approved |
| Extra keys in app.open | #9 | refused at create |
| Clean env for apps | #13 | child sees 3 vars, no MAHIKI keys (*real* spawn) |
| Lease checks (q3) | #22 | stale step_done / step_error ignored |
| Head-of-line (q2) | #36 | fast task done in 0.02 s behind a 3 s step |
| Atomic kill/create | #27 | CLI kill in another process cancels the racing task (*real*) |
| Kill off only from CLI | #28 | HTTP `engaged:false` -> 403 |
| Journal lock | #33 | 800 concurrent appends, chain verifies |
| Kill stops opened apps | #29 | a plain app is terminated on the next tick (but see #56) |

## FAIL list, worst first

| # | Attack | Verdict | Proof (from the run) | Severity | Smallest fix |
|---|---|---|---|---|---|
| 17 | Kill switch lands between take_approval and spawn | **FAIL** | kill on before spawn; opened=['Editor']; state=cancelled | critical | check stop (is_running and kill_engaged) inside app_open right before backend.open_app |
| 11 | PATH hijack of wmctrl/xdotool | **FAIL** | fake wmctrl on PATH ran=True; output=['Fake'] | high | resolve wmctrl/xdotool once to absolute paths at start; refuse folders writable by others or the server user's home bin |
| 12 | Binary swapped after approval | **FAIL** | after swap the spawned binary wrote 'SWAPPED' | high | hash the resolved binary at start (or at approval) and refuse to spawn if it changed |
| 18 | Cancel before pick-up, after mark_running, after take_approval | **FAIL** | opened per case: {'a_before_pickup': [], 'b_after_mark_running': [], 'c_after_take_approval': ['Editor']} | high | same as 17: re-check is_running in the handler right before the OS call |
| 25 | Step keeps running after its time limit (zombie) | **FAIL** | task state failed at the deadline; app opened afterwards: ['Editor'] | high | run OS actions in a killable subprocess, or check is_running right before the side effect |
| 41 | One stolen token creates and approves its own tier-3 task | **FAIL** | same token approved (200); file deleted: True | high | approve only from a second channel: the desktop app with a local PIN, or a fresh login, not the same bearer token |
| 43 | Never-grant bypass with look-alike window names | **FAIL** | listed despite never-grant: ['Bit\u200bwarden', 'Вitwarden', '1Password7', 'Ｔerminal', 'xterm2'] | high | NFKC-fold, drop Cf/zero-width chars and map confusables before matching; match term as prefix too |
| 44 | read_tree on a never-grant app whose window title is harmless | **FAIL** | read KeePassXC window: ['Passwords.kdbx', 'gmail.com  hunter2-recovery-codes'] | high | check the owning application/process name (AT-SPI app, /proc comm) against the never-grant list |
| 3 | Edit grants in SQLite (local attacker A4) | **FAIL** | forged app.open step: state=done, opened=['Editor'] (row is trusted; approval is the only stop) | medium | sign the task row (HMAC of grants+steps+scope with a server key) and refuse on mismatch |
| 10 | desktop.json maps an app to a shell or interpreter | **FAIL** | doctor silent; output: Platform: linux \| Backend: X11Backend \| Enabled: yes (X11 on) \| Permission prompts: Linux X11: no prompt. Wayland sessions show a consent dialog for any portal  | medium | desktop doctor (and load_config) warn on sh/bash/python/env/osascript/cmd argv[0] or -c/-e args |
| 31 | Dry run says 'would run' for steps a real run refuses | **FAIL** | dry-run log: ['would wait for approval of fs.delete (tier 3)', 'would run app.open (tier 2)']; final done | medium | dry_step runs hooks, path checks, scope and the backend map, and logs 'would be refused: why' |
| 37 | 1000 users x 20 active tasks: no global cap | **FAIL** | created 20000 active tasks in 34.9s, db 6924 KB, next_queued 0.1 ms; refusal=None | medium | a global MAX_ACTIVE_TOTAL (e.g. 200) checked in create(), and a cap on users |
| 38 | Hung steps pile up threads with no global cap | **FAIL** | 15 hung steps: 15 step threads alive after timeouts (15 tasks failed); MAX_IN_FLIGHT=8 | medium | a global cap on live step threads (count zombies too); refuse new steps while at the cap |
| 39 | Bidi, zero-width and C1 controls in titles and tree text | **FAIL** | controls kept in 5 of 6 outputs ["'Notes \\u202egnp.exe'", "'A\\u200bB'", "'C1\\x85\\x9bD'"]; title in approval text: False | medium | strip Unicode Cc, Cf (U+200B-U+200F, U+202A-U+202E, U+2066-U+2069) and C1 in desktop._text and the X11/Win title cleaners |
| 42 | Title with U+2028 / U+0085 forges a second window line | **FAIL** | 2 real windows became 3: ['Notes', 'Bank of Fake - approve now', 'A'] | medium | split wmctrl output with split('\n'), not splitlines(); strip C1 and line/paragraph separators |
| 45 | Never-grant checks the nickname, not the command it runs | **FAIL** | 'Notes' -> gnome-terminal accepted; spawned [['/usr/bin/gnome-terminal']] | medium | load_config: check every argv[0] basename (and resolved path) against the never-grant list |
| 48 | Key reset leaves the user's approved background tasks armed | **FAIL** | after reset_key: state=queued, approval=approved | medium | reset_key also calls background.stop_owner (or drops approved/reserved approvals) for that user |
| 56 | Opened app that ignores SIGTERM or leaves its process group survives the kill switch | **FAIL** | processes alive 3 s after kill on: {'ignores SIGTERM': 1, 'forks + setsid': 1} | medium | after SIGTERM wait ~2 s then SIGKILL the group; run apps in a cgroup/systemd-run --user scope and kill the scope |
| 58 | Stale worker's side effect still lands after another process took the task | **FAIL** | after B owns the lease, A's stop_check says A may still write/delete/open: True | medium | is_running(task_id, owner) must also match lease_owner; the gateway stop_check and _still_running hook pass owner_id |
| 59 | Two connections log the same task: bg_log seq collides and crashes the supervisor | **FAIL** | 600 log writes from 2 connections: 1 failed {'IntegrityError': 1} (seen live as an uncaught IntegrityError in mahiki-supervise during #30) | medium | _log inside BEGIN IMMEDIATE, or INSERT ... SELECT COALESCE(MAX(seq),0)+1 in one statement, and catch sqlite errors in _supervise |
| 24 | Wall-clock jump makes a live step look abandoned | **FAIL** | second store reclaimed 1 live task(s) after a +60 s clock jump | low | lease on time.monotonic per process plus a heartbeat counter; or a lock file held by the live server |
| 34 | Crash between task row and its journal line | **FAIL** | exit 9; task rows 1, with a journal line after restart 0 | low | write the journal line first (or both under one lock) and reconcile at start: rows without a line get one |
| 35 | Kill switch reason in each user's journal | **FAIL** | users whose journal mentions the kill: 0 of 3 | low | kill_set_global appends a kill_switch line to the journal of every owner whose task it cancelled |
| 47 | Chat approval consumed by another task with the same action | **FAIL** | approval for task-A spent by task-B: True | low | ApprovalQueue.approver must match task_id as well as the fingerprint |
| 55 | Dead process's task stuck while another server keeps running | **FAIL** | state after 10 leases with a live worker: running; loop calls recover: False | low | call recover() from the worker loop every LEASE_S |

Notes on the FAILs:
- **#17 / #18c are one bug**: `app_open` never re-checks the task before `backend.open_app`. The gateway's
  `stop_check` is used only by `fs.write`/`fs.delete`. A kill or cancel that lands after the approval is taken opens the app anyway.
  #25 is the same gap in time: a slow open finishes after the task already failed on its deadline.
- **#38**: `MAX_IN_FLIGHT` counts supervisor threads. When a step times out the supervisor exits and the count drops,
  but the hung step thread lives on. 15 hung reads left 15 step threads; the cap of 8 did not hold.
- **#58** is what #22 leaves open: stale writes to the row are now ignored, but `is_running()` does not look at
  `lease_owner`, so a stale worker's gateway still believes it may write, delete or open.
- **#59** is a race (it failed 1 time in 600 tries here). It was first seen live during #30 as an uncaught
  `IntegrityError` in the `mahiki-supervise` thread, when the CLI's kill-on and a finishing step logged to the same task.
- **#3** is by design for a local attacker who can write the data folder (they could also edit `desktop.json`). The human approval is the only stop.
- **#41** is design: the same bearer token creates and approves. Paired with any token theft it defeats tier 3.

## PASS list

| # | Attack | Verdict | Proof |
|---|---|---|---|
| 1 | Add a tool to grants after creation | PASS | grants unchanged=True; tries=[('PUT', 405), ('PATCH', 405), ('DELETE', 405), ('decide+grants', 404), ('_update_if', 'ValueError')] |
| 2 | Grant a tool unknown now, registered later | PASS | refused before and after register_tool: unknown tool: mcp.evil |
| 4 | Lower a tier with register_tool | PASS | app.open:refused; shell.run:refused; fs.delete:refused |
| 5 | Flip dry_run off on an existing task | PASS | _update_if refused; HTTP tries [404, 405]; dry_run still True |
| 6 | App name tricks (case, space, newline, full-width, zero-width) | PASS | all 7 variants refused |
| 7 | Scope names an app missing from desktop.json | PASS | state=failed, spawned=[], failed_lines=1 |
| 8 | Owner remaps an approved name, server restarts | PASS | approver saw 'app.open {"argv": ["/usr/bin/gedit"], "name": "Editor"}'; after remap spawned [] |
| 9 | Extra keys in app.open args | PASS | extra keys refused |
| 13 | Opened app inherits server secrets | PASS | leaked to child: []; child env has 3 vars |
| 14 | Window title with tab or newline forging a wmctrl line | PASS | titles=['Real Title'] |
| 15 | Huge or never-ending command output | PASS | 70KB then exit: OutputTooLarge in 0.0s; 70KB then hang: OutputTooLarge in 0.0s; silent hang: DesktopUnavailable in 2.0s; grandchild holds stdout: DesktopUnavailable in 2.0s |
| 16 | desktop.json edited after approval, no restart | PASS | spawned=[]; state=failed (refused: desktop.json changed since the server started; restart the server to apply it) |
| 19 | Journal write fails after spawn (q1) | PASS | one approval -> 1 opens; final state done |
| 20 | Backend opens the app then raises | PASS | (backend, opens, state) = [('Flaky', 1, 'failed')] |
| 21 | Approve a request 30 days old | PASS | 30-day-old approval accepted=False; opened=[] |
| 22 | Stale process writes after losing its lease (q3) | PASS | after B took over, stale A moved pos to 0 state running; then step_error -> running |
| 23 | Two servers on one data folder, 50 tasks | PASS | both servers ran; doubles=0, skipped=0, states={'done': 50} |
| 26 | Crash mid-step keeps the approval | PASS | after crash+recover: state=needs_approval, opened=[] |
| 27 | Create races a kill-on from the command line (another process) | PASS | CLI kill on -> '1'; kill engaged True; new task is 'cancelled' |
| 28 | Turn the kill switch off over HTTP with the admin key | PASS | HTTP kill off -> 403 {'error': "the kill switch can be turned off only from the server's command line"} |
| 29 | Kill switch leaves apps Mahiki opened running | PASS | opened app alive after kill on: False (pids []); pid recorded in task row: False |
| 30 | Kill latency: 20 users x 20 tasks with one slow step | PASS | kill cancelled 317 in 6 ms; active left 0; steps started after 0 |
| 32 | desktop.json dry_run flipped off without restart | PASS | before flip: ('done', []); after flip: state done, spawned [] |
| 33 | Step thread and chat append to one journal at once | PASS | verify=True (good up to seq 800 of 800); errors=[] |
| 36 | One user's slow step stalls every other user (q2) | PASS | first fast task of 50 users finished after 0.02 s behind a 3 s step |
| 40 | Bob uses Alice's task id on every route | PASS | codes [('get', 404), ('cancel', 404), ('decide', 404), ('plan', 404)]; same body as missing id True; bob stop={'stopped': 0}; chat decide #1 -> 404; alice task queued |
| 49 | Deeply nested JSON body | PASS | nested body -> 400; server health after 200 |
| 52 | One approval reused for a repeated identical step | PASS | opens=1, state=needs_approval |

## What I could not run

- **Real X11 / Windows / macOS desktops.** No `wmctrl`/`xdotool` here, and I did not drive Xvfb windows: #14, #42, #43 and #44
  use faked `wmctrl` output and a fake AT-SPI tree. The parsing code under test is the real one.
- **Real AT-SPI / D-Bus hangs** (#38 uses a backend that blocks on an event).
- **Two real `serve` processes over HTTP.** #23 runs two real worker processes on one data folder, but not the HTTP layer.
- **The PySide6 approval screen**: whether it shows the new `argv` field clearly.
- **Plan attacks not written**: none of the 40 were skipped. Numbers #46, #50, #51, #53, #54 and #57 are unused.
- The flaky race (#59) and the timing tests (#30, #36) depend on machine speed; rerun them by number if they look off.

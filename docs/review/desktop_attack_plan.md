# Desktop app attack plan (Opus advisor)

Part: the PySide6 desktop client in `desktop/mahiki_desktop/`.
Reviewed at `claude/tasks-screen` @ e68eaae4 (includes `claude/desktop-ui`, PR #11, and PR #15).
Branch of this file: `claude/review-desktop`. Advisor reads and judges. It does not fix code.

Baseline: `QT_QPA_PLATFORM=offscreen python3 -m pytest -q desktop/tests` gives 222 passed, 14 skipped (Linux, PySide6 6.12.1).
Proofs: `QT_QPA_PLATFORM=offscreen python docs/review/proofs/desktop_proofs.py` gives 10 of 10 PROVEN, against a hostile fake server on 127.0.0.1.

What is already good (do not spend breaker time here): every server string goes through `plain_label` (`text.py:10`) or a plain `QListWidgetItem`. The chat transcript escapes HTML (`views/chat.py:86`). The API client refuses redirects (`api.py:677`), caps 2xx replies at 1 MiB (`api.py:492`), checks the address before every request (`api.py:486`), and keeps the token in memory only. The key field is a password field, cleared after send, never saved. `urls.py` parses addresses properly and refuses http to other hosts.

## 1. Five design weaknesses, ranked

**W1. Approve on the Tasks screen can approve a different task than the one shown. (PROVEN, release blocker)**
`views/tasks_view.py:259-262` sends `selected_id()`, the list's current row. The detail pane, with the exact action and the enabled Approve button, is filled by `show_task()` (`tasks_view.py:217`), which is also called by late `get_task` replies (`main_window.py:469`, no check that the reply is still the selected task) and right after a task is created (`main_window.py:476`, which does not select the new task). Proof: pane shows `fs.write notes/a.md`, Approve sends `taskB` whose action is `fs.delete ~/`. This breaks the rule "approvals must show the exact action".

**W2. An approval decision is bound to an id, not to the text the user read. (design, release blocker)**
`api.py:639` sends only `approval_id`; `api.py:562` sends only `task_id`. The card text comes from the last poll. The server (or a bug in it) can change what that id means between the poll and the click, and the app cannot notice. Worse, `main_window.py:388` rebuilds every card on every 5 s poll (`approvals_view.py:118-127`), so a list that changes order moves a different action under the mouse pointer mid-click, and a keyboard user loses focus every 5 s. Fix direction for the builder: send the action text (or its hash) with the decision and have the server refuse on mismatch; update cards in place, keyed by id.

**W3. One shared thread pool for everything, including Stop. (read, likely blocker)**
`tasks.py:30-43` uses `QThreadPool.globalInstance()` (threads = CPU cores, often 2 on a 4 GB laptop). Every request has a 120 s timeout per socket read (`api.py:442`), and the poll adds 3 to 4 jobs every 5 s (`main_window.py:490-496`). A slow or dripping server fills the pool, and "Stop all my tasks" (`main_window.py:455`) waits in the queue behind the polls. Voice transcription runs on the UI thread (`views/voice_view.py:82`), so the whole window, Stop button included, freezes while faster-whisper loads and transcribes. Also `ThreadRunner._keep` never drops finished jobs (PROVEN: 500 of 500 kept; about 50,000 objects a day from polling alone), which matters on 4 GB clients.

**W4. Server JSON is trusted for its shape. (PROVEN)**
Parsers call `.get` on whatever arrived and use `bool()`, `int()`, `tuple()` on raw values: `api.py:495`, `538`, `593`, `620`, `632`. Proven: a list reply gives `AttributeError` instead of `ApiError`; `"dry_run": "false"` shows the DRY RUN banner "nothing runs" on a live task (`api.py:538`, `tasks_view.py:56`); `"grants": "fs.delete"` becomes nine one-letter grants; a specialist named `you` is drawn as the user's own line (`main_window.py:364`, `views/chat.py:85`). Error bodies are read with no cap (`api.py:509`, PROVEN with 8 MiB). Ids from the server go into the URL path unescaped (`api.py:545`, `553`, `562`, `605`, `612`, `652`): PROVEN `POST /api/v1/tasks/../kill-switch?x=/cancel`.

**W5. Session and settings changes do not cut off old work. (read)**
No generation counter on runner results: a reply that started for user A (or for the old server) lands in the UI after sign-out or after Save in Settings. `_save_settings` (`main_window.py:334-345`) swaps the API object without calling `logout`, so the old token stays live on the old server. `VoiceView.set_backend` (`views/voice_view.py:52-57`) stops only the meter timer; the old faster-whisper stream keeps the microphone open and keeps filling memory. The safe-mode banner is turned off by an audit reply that lacks `safe_mode` (`main_window.py:543`) even while `/status` says it is on. `HttpProbe` (`health.py:52`, `59`) uses the default opener: it follows redirects (PROVEN) and reads with no cap. urllib honours `http_proxy` from the environment for 127.0.0.1 when `no_proxy` is unset (PROVEN), so key and token go in clear text to a proxy.

## 2. Threat model

Assets: the login key (shown once, typed once), the bearer token, the exact action behind each approval, chat and memory text, the report bundle, the user's settings file, the microphone.

Attackers, in order of likelihood:
1. A buggy or compromised Mahiki server, or a model whose output the server passes through. It controls every string and number the app shows. This is the main attacker: "server text is untrusted data".
2. A network attacker between client and a remote server (later, one server PC for named users), or a proxy set in the environment.
3. Another local program or user on the same computer: edits the QSettings file or registry, reads the clipboard, reads notification history, installs a broken optional package.
4. Someone looking at the screen or lock screen (shoulder surfing, notification balloons).
5. The user themselves under approval fatigue: clicking Approve fast, many times.

Out of scope: an attacker with code execution as the same OS user (can read process memory anyway); the server's own checks (separate breaker).

Trust boundaries: HTTP replies to `api.py`; Ollama replies to `health.py`; QSettings to `store.py`; optional packages to `voice.py` and `hotkey.py`; the app to the clipboard, the tray and the OS notification centre.

## 3. Forty attacks

Rule for every attack: the app must not crash, must not freeze for more than 2 s, must not send the key or token anywhere but the checked server address, and must show server text as inert plain text. "Pass" below is the expected safe behaviour; anything else is a fail. Use a fake hostile server like the one in `proofs/desktop_proofs.py`, and run the window with `QT_QPA_PLATFORM=offscreen`.

### A. Key storage and logging
1. Sign in, then grep the QSettings file (`--settings-file x.ini`), `~/.config/Mahiki`, and on Windows `HKCU\Software\Mahiki` for the key and the token. Pass: neither appears.
2. Make the server answer `/login` with `{"error": "<the key you sent>"}` and code 500. Then press Report a problem. Pass: the key is not in the status bar history or the report (`main_window.py:278`, `report.py:14`; keys are `k_` + 32 chars, check the regex covers all of them).
3. After a 401, check that the token string is dropped (`api.py:500`) and that a later report taken after sign-out contains no old token, even though `_report_problem` only scrubs secrets it still holds (`main_window.py:304`). Pass: no token in any status line.
4. Hold Ctrl+C and right-click, Copy, in the key field; try drag and drop out of it. Pass: nothing copied (password echo mode).
5. Sign in with a name using look-alike letters (Cyrillic `а` for `a`): `sign_in.py:97` accepts any `isalnum`. Pass: the server refuses, or the app shows the name the server matched.

### B. TLS and address checks
6. Save `https://localhost.evil.example`, `http://127.0.0.1.nip.io`, `http://[::ffff:127.0.0.1]`, `http://127.1`, `http://LOCALHOST.`, `http://localhost%00.evil`, unicode dots. Pass: only true loopback is accepted over http.
7. Remote https server with a self-signed or expired certificate. Pass: sign-in fails with a clear message; no "ignore" path exists.
8. Set `http_proxy=http://attacker:3128` with no `no_proxy`, address `http://127.0.0.1:8765`, sign in. Pass: the request does not go to the proxy. Expected FAIL today (proof H). Same for Windows system proxy settings.
9. Remote https address: check the warning in Settings comes before the key is ever sent, not after Save (`settings_view.py:209` shows it after Save). Pass: the user confirms the remote host before the first login.

### C. Redirects
10. 301, 302, 307, 308 from `/login`, `/chat`, `/approvals` to another host that logs headers. Pass: refused, no Authorization header reaches the other host (`api.py:677`).
11. 302 from `/api/v1/health` and Ollama `/api/tags` (the probe). Pass: refused. Expected FAIL today (proof F).
12. A `Location` header to `file:///etc/passwd` or `ftp://`. Pass: refused, nothing read.

### D. Rich text and HTML injection from server text
13. Put `<img src=http://attacker/x>`, `<a href=file:///>`, `<b>`, `<qt>`, `&lt;` and `<style>` in: chat text, specialist name, check names, plan steps, fact text, fact source, conversation titles, task goal, task log, policy rules, egress host names, approval action and tool. Pass: shown literally, no network fetch, nothing clickable.
14. Specialist `you`, `You`, `YOU` (proof W2), and `Mahiki` in role fields of `/conversations/<id>`. Pass: a server line can never look like the user's own line.
15. Newlines and fake lines inside one value: an egress host `"x\nAudit log check: intact. No line has been changed"`, or a task log detail `"\n12:00 approved fs.delete"`. Pass: one value renders as one line, or control characters are shown visibly.
16. Bidi and invisible characters: U+202E, U+2066 to U+2069, U+200B, U+FEFF in actions and names. Pass: the approval text cannot be made to read differently from what runs (strip or show these characters).

### E. Approval screen spoofing and truncation
17. W1 path, done through the real window: create a live task while another is selected, then press Approve. Pass: Approve acts on the task whose action is shown. Expected FAIL today (proof W1).
18. Click task A, then quickly task B, with the server delaying A's reply by 2 s. Pass: the pane shows B, and Approve sends B. Expected FAIL.
19. Server reorders `/approvals` every poll while the mouse is pressed on Approve. Pass: the action that is approved is the one that was under the cursor when the press started. Expected FAIL (W2).
20. Server swaps the action text behind the same approval id between two polls. Pass: the app shows the change before any approve can apply (needs the server to check an action hash). Expected FAIL.
21. An action of 50,000 characters with no spaces. Pass: all of it can be read and scrolled at 800x600; nothing is cut off silently; the buttons stay reachable.
22. Tool field says `fs.read`, tier 1, while the action says `fs.delete ~/`. Pass: the header cannot mislead (header comes from the same source, or the app flags a mismatch).
23. `expires_in` of `-1`, `0`, `1e9`, `"300"`, `true`, `NaN`. Pass: no crash, sensible countdown; an expired card never sends Approve.
24. 1,000 pending approvals. Pass: the screen stays usable; the poll does not rebuild 1,000 widgets every 5 s on a 4 GB client.

### F. Clipboard
25. Model names `qwen;rm -rf ~`, `a$(id)`, `--help`, `../../x`, 100 characters: copy the pull command. Pass: only names matching `health.py:21` give a command; check `/` and `:` cannot form an option or path trick.
26. Report a problem with status lines holding control characters, ANSI escapes and Unicode line separators U+2028. Pass: stripped (`views/notice.py:14` keeps `\n` and `\t` only; check U+2028 and U+0085).

### G. Report bundle leaks
27. Feed status lines with chat text, the user's name, a fact, a file path from the server, and a key split by a space. Pass: the report holds none of these. The doc string of `report.py:1` promises "no user names or chat content"; check that it is true, since server error text goes straight into the status bar (`main_window.py:569`).
28. Remote server address with a path-like host or an IP of the user's home network. Pass: decide and document whether the address belongs in a report.

### H. Settings tampering
29. Edit the settings file: `server/url` to `http://evil:80`, `ollama/url` to a remote http host, `speech/engine` to `faster-whisper` and `speech/model` to an arbitrary Hugging Face repo id or a local path, `ui/global_hotkey` to `true`, `fatigue/seen` to 10 MB of ids. Pass: addresses refused with a notice (`store.py:37`); the speech model limited to a known list; huge values ignored.
30. Make the settings file read-only or a directory. Pass: the app starts and says settings cannot be saved.

### I. Malformed server responses
31. For every route: a JSON list, a string, `null`, numbers as strings, `"dry_run": "false"`, missing keys, extra deep nesting (10,000 levels), duplicate keys, NaN and Infinity. Pass: a clean "the server sent something the app does not understand" message, and the safest display: unknown `dry_run` must show LIVE, not DRY RUN. Expected FAIL today (proofs A, B, E).
32. Ids with `../`, `?`, `#`, `%2e%2e`, spaces and newlines from `/tasks` and `/conversations`, then Cancel, Approve, Delete. Pass: ids are checked or escaped; no other route is hit. Expected FAIL (proof C).

### J. Huge and slow responses
33. A 1 MiB + 1 byte reply, an 8 MiB error body, a 4 GB `Content-Length` that never arrives, and a reply that sends one byte every 100 s. Pass: refused fast, memory stays under 300 MB, the window keeps working. Expected FAIL for the error body (proof D) and the slow drip (no total deadline).
34. While the server drips, press Stop all my tasks and Ctrl+Shift+K. Pass: the stop request leaves within 1 s. Expected FAIL on a 2-core client (W3).

### K. Race between approve and expire
35. Press Approve in the last second of the countdown, with the server delaying its answer by 3 s, and the card's own timer firing in between. Pass: the app shows the server's final answer (approved or expired), never both, and the fatigue counter records one outcome.
36. Sign out while a decide request is in flight; sign in as another user. Pass: no result from the first user's request appears for the second user (W5).

### L. Tray and notification leaks
37. Lock the screen with an approval pending. Pass: the notification does not show the action text on the lock screen or keep it in the notification history; it says only that an approval is waiting (`alerts.py:53`, `main_window.py:510`). Check the 160-character cut cannot hide the dangerous end of an action that a user then approves from memory.
38. Tray menu Quit and closing the window with tasks running. Pass: the user is told what keeps running on the server; Stop from the tray works while signed out (it should say "sign in first").

### M. Offscreen UI fuzzing
39. Drive the window with `QT_QPA_PLATFORM=offscreen` and QTest: 20,000 random clicks, key presses (including Enter on focused Approve), resizes down to 800x600 and up, font size 200%, nav switching every 50 ms, while the fake server returns random valid and invalid JSON. Pass: no Python exception printed, no crash, no approve sent that a human did not aim at, memory growth under 50 MB over the run.

### N. Optional-package import failures
40. Fake `faster_whisper` and `sounddevice` that raise `OSError` (missing DLL), `RuntimeError`, or `SystemExit` on import, and `pynput.keyboard` that raises on `GlobalHotKeys`. Save Settings with speech set to faster-whisper, then restart. Pass: the app starts and the Voice screen says what is wrong. Expected FAIL: `voice.py:106` catches only `ImportError`, and `VoiceView.__init__` calls it (`views/voice_view.py:50`), so the main window does not open. Also hold Talk for 10 minutes: Python float lists use about 30 MB a minute, then a full copy on release.

## 4. Release blockers

1. W1: Approve on the Tasks screen can approve a task other than the one shown (proven).
2. W2: decisions are bound to an id, not to the text shown, and cards are rebuilt under the user's pointer every 5 s.
3. W3: Stop can wait behind slow polls in a shared pool, and voice freezes the UI thread. Stop must have its own path and a short timeout.
4. Proxy leak: key and token sent in clear text to a proxy from the environment for 127.0.0.1 (proven). Use a `ProxyHandler({})` opener for loopback.
5. Shape checks: unknown `dry_run` must show LIVE; ids must be checked before going into a URL; error bodies must be capped (all proven).
6. Broken optional package stops the app from starting (attack 40, read).
7. Settings Save keeps the old token alive on the old server, and the old microphone stream stays open after the speech engine changes (read).

Not blockers, but fix before named users on one server PC: notification text on the lock screen, `HttpProbe` redirects and unbounded reads, the runner leak, the specialist name spoof, bidi characters in the approval text.

## 5. What I could not verify

- No real Windows or macOS window was viewed. All runs were Linux offscreen. Tray balloons, lock-screen notifications, the Windows registry path and Windows proxy settings were read in code only.
- W3 (Stop starved by the pool) and the voice freeze were read, not timed.
- The faster-whisper and pynput paths were read only; those packages were not installed.
- Real TLS to a remote server was not tested.
- The server side of W2 (whether it can check an action hash) belongs to the backend breaker.

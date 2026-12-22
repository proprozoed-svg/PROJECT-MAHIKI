# Known weaknesses (background queue, kill switch, desktop tools)

Written before the outside review of PR #14. Each item says what is wrong, where, and what is or is not
done about it. Line numbers are from the branch at commit 2e1d2cdc and will drift.

## Queue and worker

1. **A timed-out step keeps running.** (Now only holds its own user's lane; other users are not blocked. See docs/review/queue_attack_plan.md.) Python cannot stop a thread. When a step passes its time limit,
   the task is marked failed (`mahiki/background.py:661-665`), but the helper thread keeps going. Its
   per-user lock is held until it really ends, so that user's later background steps wait. A write it
   has already passed the stop check for still lands.
2. **Stops only take effect between actions.** `stop_owner` and `set_kill` change the database. A
   running step notices only at its next gateway check (`gateway.stop_check`, `background.py` `_run_step`).
   A single long action, such as a desktop command already started, runs to its own end.
3. **Create and journal are two writes, not one.** (Still open: the kill check and the insert are now one transaction, but the journal line is still a separate write.) `Service.create_task` writes the task row
   (`mahiki/background.py:256`), then the journal line (`mahiki/service.py:246`). A crash between them
   leaves a task with no journal entry.
4. **Lease renewal only while a step is being waited on.** The lease is renewed in the wait loop
   (`background.py:661-662`). If the server dies, its tasks stay "running" until a restart sees the
   lease has expired (30 s, `LEASE_S`). Recovery runs only in `serve` (`__main__.py`).
5. **Cross-process kill is polled.** (The worker now also stops apps it opened on every pass while the switch is on.) `kill on` from the command line writes the database. The running
   server sees it on its next tick (`TICK_S`, 0.5 s) or at the next stop check. Nothing wakes it sooner.
6. **One database connection behind one lock.** Every store call in `BackgroundStore` serializes
   (`background.py`, `self._lock`). Fine for the self-test load; not measured beyond it.
7. **Per-user lock table only grows.** One lock per user ever seen (`background.py:542`, `677-678`).
   Small, but unbounded.
8. **Step results are stored as text and can carry file or web content.** Results are capped
   (`MAX_RESULT_CHARS`, `background.py:392`) but not checked. A later model reading a task's results
   reads untrusted text. Results are meant to be data; nothing enforces that a reader treats them so.

## Kill switch and stops

9. **Kill switch and stop are not authenticated per call from the command line.** The local command line
   is trusted by design (the server's own folder). Anyone who can run `python -m mahiki kill on` on the
   server machine can stop everything. That is intended, but it is a full trust boundary.

## Journal and files

10. **Deleting the head file weakens the journal check.** `verify()` falls back to the chain alone when
    the `.head` file is missing (`mahiki/journal.py:88-92`). Someone who can write the data folder can
    delete the head, then rewrite the journal and its chain. Known since the review; needs a signature or
    an off-machine copy of the last hash to close.
11. **Windows does not enforce file modes.** `mahiki/perms.py:17` and `:28`: `secure_tree()` only warns,
    and `os.umask(0o077)` (`perms.py:22`) has no effect there. The data folder must be kept private by the
    owner.
12. **Writes are atomic but not durable.** The temp-file-then-replace write (`mahiki/gateway.py:181-183`)
    does not fsync, so a power cut can lose the last write.

## Login and admin gate

13. **Failure records are in memory and capped.** `MAX_TRACKED = 10_000` (`mahiki/users.py:33`). A flood
    from many sources can push out records (`users.py:173-175`), and a restart clears all lockout state.
    Wrong guesses are slowed, not stopped, by this.
14. **The admin key has no global limit.** The admin gate is per source address (`mahiki/api.py`). Many
    addresses can each try a few times. The key needs to be long; there is no lockout across addresses.

## Desktop tools (fake backend tested; real backends partly tested)

15. **X11 titles reach the model as data.** `wmctrl -l` titles (`mahiki/desktop_x11.py:133`) are cleaned of
    control characters and capped, but they are still window titles the owner did not write. They are
    returned as data and can hold anything.
16. **App opening runs with the server's full rights.** `open_app` spawns the command from `desktop.json`
    (`desktop_x11.py:142-148`) detached, with no sandbox. A started app keeps running after a kill switch.
    The map is the only control; a wrong entry in it is not caught.
17. **macOS parsing is unverified.** `mahiki/desktop_mac.py:23-42` assumes the `lsappinfo visibleProcessList`
    layout (first quoted name per line). If the format changes, the list comes back empty without an error.
    Checked with fake output only.
18. **Windows and macOS have no real-machine run.** The Windows listing is tested with a fake user32; the
    macOS listing with a fake runner. Permission prompts are described from the docs, not seen.

## Read-only screen tools (new)

21. **The accessibility tree can hold private text.** `screen.read_tree` returns names of buttons, fields and
    labels from the chosen window, which may include what the user has typed or is reading. It is off
    unless `desktop.json` sets `accessibility` to true, and the grant decides which task can use it. Nothing
    else limits it.
22. **Focus checks are a snapshot.** `focus_matches` (`mahiki/desktop.py`) can be true and then false before
    an action runs. Any future click or type tool must check again at the moment it acts, and that is not
    possible from a check alone. The helper has no action to guard yet.

23. **The never-grant list matches names only.** A password manager renamed, or a bank in a window titled
    "Notes", is not caught. Redaction is by AT-SPI role, so a secret shown in a field with an unusual role
    is returned. Both are guards, not a sandbox.
24. **The repeat check covers plans, not retries.** `validate_new_task` refuses three identical steps in a row.
    Retries of one step are bounded by `max_retries`, and total successful steps by `max_steps`. A step that
    keeps failing in a new way is not detected as a loop.

## Fixed in the attack-plan round (see docs/review/queue_attack_plan.md)

- One approval opening an app twice after a journal error: fixed, `tests/test_attack_plan.py`, proof q1.
- One user's slow step blocking all users: fixed, proof q2.
- A stale worker advancing a task: fixed, proof q3.
- Opened apps inheriting secrets: fixed (allow-listed environment, own folder); stopped on kill switch.
- Approvals not showing the command, never expiring: fixed (argv shown and pinned; expiry).
- Kill switch off over HTTP: refused with 403.
- Create slipping in during a kill: fixed (one write transaction).
- Journal writes without a lock: fixed (cross-process lock, ported from the backend branch).

## Breaker round (docs/review/queue_break_report.md)

Fixed in this round, each with a red-team regression (tests/test_redteam_regressions.py):
#11 tools used by absolute path, from folders no other user writes; #12 the program's digest is part of the
approval, so a swap needs a new one; #17/#18/#25 each desktop handler re-checks the task (running, this lease,
no kill) right before acting; #37 global active-task cap (500); #38 step threads, zombies included, are capped
(8); #39 format and control characters removed from names and text; #42 only real newlines split window lines;
#43 names folded (NFKC, zero-width removed, look-alike letters) before the never-grant check, prefix match;
#44 the owning application is checked before its tree is read; #45 the program's name is checked too; #58 the
lease owner is checked by the stop check; #59 log sequence numbers are written in one statement; #10 doctor
warns about shells and interpreters; #31 a dry run reports what a real run would refuse; #35 each user's
journal says why their tasks stopped; #48 a key reset stops the user's background tasks.

Fixed in the second-factor round:
- **#41** approving a tier-3 action needs the user's key again (403 without it). A session token alone cannot.
- **#3** task rows carry an HMAC over their decisive fields. The key is in its own file, not the database. A
  row edited in the database is refused before any step runs.
- **#56** an app's whole process tree is found by a token in its environment and stopped (SIGTERM, then SIGKILL
  after the grace period). Linux. On Windows each app goes in a Job Object that is killed as one tree
  (`mahiki/winjob.py`). The Windows path is written but NOT RUN: it was built on Linux.
- **#55** a dead owner's task is reclaimed on every pass (`run_once` calls `recover`), without waiting for the
  lease. Owners are `pid-boot-uuid`, so a pid reused after a reboot does not count as alive.
- **#34** the journal line is written before the task row. A crash leaves a journal line for a task that does
  not exist, never a task without a line.

- **#25** `app.open` runs the backend call in a forked child; the parent stops it at the step's deadline, so a
  hung open is killed and its late side effects never reach the server. The app's process group and token are
  returned to the parent, so the kill switch still finds it. Windows has no fork: the call runs in a thread the
  parent stops waiting for, and that thread cannot be killed. Not run on Windows here.
- **#47** a chat approval only matches inside the conversation that asked for it (action hash plus conversation
  id). One-off chat messages (no conversation) get a fresh scope, so their approvals can never be used again.

Still open (expectedFailure in the regression file):
- **#24** a wall-clock jump can reclaim a step whose owner name has no process id (the attack's names). The
  worker always writes pid and boot, so this only matters for rows made by other code. A live pid is never reclaimed.
  The DB lease stamp is wall-clock because it must survive a restart; the in-process timers use the monotonic clock.
- No cgroup scope is used. The tree is found by token, so a process that clears its environment escapes.

## Tests and what they do not prove

19. **The self-test is a load check, not a proof.** `python -m mahiki task selftest` covers the queue with
    `fs.write` steps, a stop, the kill switch, journal chains and a restart-free run. It does not cover
    step timeouts (item 1), approvals, the desktop tools, a server crash, recovery, or two processes
    sharing the database. It uses no model.
20. **Scripted tests only.** Nothing here tests a real model choosing tasks. The queue's behaviour under
    a wrong model output is not covered.


## Backend, login and admin (from the backend red-team run)

- **A19, Windows device names (CON, NUL, aux.txt).** Not run: no Windows machine in the test environment. Linux treats these as plain names.
- **A26, promotion of a memory fact by two source types.** Not reachable over the API yet: only the user's own "remember" writes memory. Two sites, or the same site twice, never confirm each other, and the words must match (case and spacing aside) in any script. A web page and a specialist still count as two sources, even if the specialist only read that page. Fix that when candidate writers arrive.
- **Windows permissions.** File modes and owners are not enforced on Windows; the server warns instead.
- **Model quality.** All red-team and regression runs use a scripted model. They prove the pipeline, not model behaviour.
- **Admin key recovery.** If admin.json and admin.rotated are both deleted, the old file key works again. Keep the data folder private.

## Combined backend

- **Logs are recorded in the key folder by path.** A deleted or swapped log is found there, but only from the first start
  after the upgrade. The records follow a moved folder, known by `home.id` or by its accounts. Someone who can write
  the data folder and changes both `home.id` and every account before the move can still hide a deletion.
- **A text can come up to three times, an attack alert up to five,** when the gateway sends it and then answers with an
  error. Nobody has confirmed a way to ask the gateway whether it was sent, and an alert that comes twice is better than one
  that is lost. An alert that is given up is reported on the console, in the login log and as `alerts.undelivered` in
  `/status`. The desktop app does not show that yet.
- **The keys are on the same machine.** Whoever can read the key folder can sign anything. The keys stop edits by
  someone who has only the data folder or a backup.
- **Installs from before journal heads** need `sign-journals --without-head`, which trusts the journal's current end.
- **The joined code was attacked in rounds** (docs/review/defence_break_report.md). It has not been tried on Windows or
  macOS, behind a real proxy, or with real texts and calls.
- **A large flood still slows newcomers.** Idle and slow connections give way to new ones, but an attacker with many
  addresses can open new ones as fast. A firewall or a proxy in front is the fix.
- **The bridge trusts whoever holds the family token** to register agents and hand out their tokens, so an agent must
  never get it. Messages are not signed.

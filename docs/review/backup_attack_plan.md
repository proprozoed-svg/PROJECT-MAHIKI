# Backup, export and restore: attack plan for the breaker

Advisor review of the PR #17 branch `claude/backup-export-task-queue` at `7ac15dd5`.
Scope: `mahiki/backup.py`, `mahiki/export.py`, `mahiki/schedule.py`, the `export/backup/restore/schedule-backup`
CLI in `mahiki/__main__.py`, `GET /api/v1/export` in `mahiki/api.py`, `docs/OPERATIONS.md`, `docs/MERGE_ORDER.md`.
Blueprint rules judged against: per-user isolation, audit journal integrity, deny by default.

Items marked **[CONFIRMED]** were reproduced by the advisor with `docs/review/backup_probe.py`
(run: `python3 -I docs/review/backup_probe.py` from the repo root, Linux, Python 3, umask 022).
Everything else is a hypothesis for the breaker to prove or kill.

---

## 1. Five design weaknesses, ranked

1. **Backup crashes on real data: every `audit.jsonl` kills it.** [CONFIRMED]
   `backup.py:147-158` treats every `*.jsonl` as a hash-chain journal and calls `_head_for`, which does
   `json.loads(lines[-1])["seq"]` (`backup.py:171`). The gateway's `audit.jsonl` (`gateway.py:211-221`) has
   no `seq`. Result: `KeyError: 'seq'`, not a `BackupError`, so the CLI prints a traceback (`__main__.py`
   catches only `BackupError`). Any user who has run one tool has an `audit.jsonl`, so the scheduled backup
   fails every night on a live server. The tests pass only because `make_home` never creates one.
   Same path: a non-UTF-8 byte in any `.jsonl` raises `UnicodeDecodeError`.

2. **Backups launder journal tampering.** [CONFIRMED]
   `_snapshot` skips the live `.head` (`SKIP_SUFFIXES`, `backup.py:54`) and writes a fresh head computed from
   whatever lines are there (`backup.py:152-158`). Drop the last N lines of `auth.jsonl`: the live
   `verify()` says `(False, 2)`, yet `create_backup` keeps the backup and `backup verify` says OK. Restore then
   makes the truncated journal the official one with a matching head. This breaks the blueprint's audit
   integrity rule: the backup is exactly where tamper evidence should be checked, and it is erased instead.
   Fix direction: run `journal.verify()` on the live file (with its live head) before cutting, refuse or flag a
   mismatch, and only allow the cut to be the live head or longer.

3. **Encryption gives no integrity: a plain zip passes as "encrypted".** [CONFIRMED]
   `_read_archive` (`backup.py:294-302`) decides by magic bytes only. Rename a plain zip to `.zip.enc`, or swap
   the encrypted file on the offsite drive for a forged plain zip with a self-consistent manifest, and
   `verify`/`restore` accept it even when a passphrase is given. The manifest has no MAC (`backup.py:174-189`),
   so the forger controls `users.db` (key hashes, admin flag) and every journal. Encryption, the only
   authenticated layer, is optional and silently skippable. Also: scheduled backups can never be encrypted
   (`schedule.py:4`), and the offsite copy is the plain file, so the docs steer people to plaintext copies of
   every key hash on a USB stick or synced folder.

4. **No file-system hygiene on anything it writes outside the data folder.** [CONFIRMED x2]
   - Backup files are `0644` (`backup.py:337-339`): `_run_backup` runs before `Service`, so `restrict_process()`
     (`service.py:52`, umask 077) never runs. On a shared Linux/macOS box any local account can read every
     user's memory, conversations and key hashes.
   - `.partial` names are predictable and opened with symlink following: `partial.write_bytes` (`backup.py:338`)
     and `shutil.copyfile(source, partial)` (`backup.py:465`). A planted symlink
     `.mahiki-backup-<stamp>.zip.partial` makes the backup overwrite any file the operator can write (the probe
     overwrote a victim file with the zip). The offsite folder is by design a less-trusted place (USB, synced folder).
   - Restore writes the staged tree with default modes (`backup.py:282-284`) and only `serve` later fixes them
     (`perms.secure_tree`); Windows never fixes them.

5. **Restore has no notion of "server running", "which install" or "what this rolls back".**
   `restore_backup` (`backup.py:362-384`): no lock or PID check, so a running server keeps SQLite handles into
   the moved-aside folder (POSIX: writes land in `*.replaced-*`; Windows: `os.replace` fails mid-way with a raw
   `PermissionError`). Two renames with a crash window where `home` does not exist, and the next `serve`
   happily initialises an empty install. Restoring an old backup brings back reset keys, deleted and disabled
   users, and their data, with no warning; the backup is not bound to an install id. Related: retention
   (`backup.py:345-353`) sorts by file name and trusts the clock and the folder [CONFIRMED: three junk files
   named `mahiki-backup-2999...zip` made `--keep 3` delete the only real backup], and never checks that the
   backups it keeps are valid.

Honourable mentions (breaker should still hit them): `dest == home` produces an empty "verified" backup
[CONFIRMED, `backup.py:310,318-327`; empty manifest passes `verify_tree`]; whole archive held in RAM two or three
times (`read_bytes`, `decrypt`, round-trip check, `verify_tree` reads each file whole), which matters on a
4 GB box; once the data passes 2 GiB `create_backup` fails every time (its own check hits `MAX_RESTORE_BYTES`);
the cron entry does not pass `MAHIKI_HOME` while launchd and schtasks do (`schedule.py:164-167` vs `181,199`), so
cron backs up the default folder; `schtasks` puts `home` unquoted after `set` (`schedule.py:199`), so `&` in it
injects a command; cron treats `%` as newline and `shlex.quote` does not escape it.

---

## 2. Threat model

| Actor | Can do | Must not be able to |
|---|---|---|
| A: logged-in MAHIKI user (HTTP or CLI with own key) | `GET /api/v1/export`, `mahiki export` | get another user's rows or files; exhaust server memory, the user lock or the shared background lock |
| B: holder of a stolen session token | everything A can | turn one token into a full data dump without a fresh key (today: one GET does it) |
| C: another OS account on the same PC | read world-readable files, plant files in shared folders like `/tmp` | read backups or staging copies; redirect our writes through symlinks |
| D: someone with write access to the backup or offsite folder (USB stick, NAS, synced cloud folder) | replace, add, rename, truncate backup files | get a forged backup restored or verified; make retention delete good backups |
| E: the operator making mistakes | wrong `--to`, wrong `MAHIKI_HOME`, restore with server running, power loss, disk full | lose data silently; end with no data folder; get a "verified" backup that is empty |
| F: an insider who edits the data folder (truncates `auth.jsonl` to hide a login) | edit files while the server is stopped | have the edit blessed by a backup |

Assets: `users.db` (key hashes, admin flag, disabled state), per-user `memory.db`, `conversations.db`, `tasks.db`,
`journal.jsonl` and `audit.jsonl`, shared `background.db`, `auth.jsonl`, and the backup passphrase.
Trust boundaries: HTTP API, CLI, backup folder, offsite folder, temp folders, the scheduler entry.

---

## 3. Forty attacks

Rule for every attack: **PASS** = the expected safe behaviour happens and the command ends with a clear
`BackupError`/`RestoreRefused`/HTTP 4xx message (no traceback, nothing written outside the target, the data
folder unchanged unless the attack is a legitimate restore). **FAIL** = anything else.
`[C]` = advisor already reproduced the failure; breaker should turn it into a test.

### A. Zip-slip and names (restore, verify)
1. `data/../../x`, `/etc/x`, `C:/x`, `data\..\x` members. Expect refused before any write. PASS if nothing exists outside the staging root. (Covered by tests; re-run on Windows.)
2. `data/x.db:evil` (NTFS alternate data stream). Expect refused. [C: accepted on Linux; on Windows it writes a hidden stream into `x.db`.] FAIL if accepted.
3. `data/CON`, `data/aux.db`, `data/nul`, `data/a. ` (trailing dot/space). Expect refused. [C: accepted on Linux.] On Windows check what is actually written. FAIL if accepted.
4. Case-collision: `data/Users.db` and `data/users.db` (macOS, Windows). Expect refused as duplicate. FAIL on traceback or one silently overwriting the other.
5. Unicode: NFC vs NFD forms of the same name (macOS). Expect refused as duplicate, and a real backup with a non-ASCII file name restores on macOS. FAIL either way it breaks.
6. `data/a` (file) then `data/a/b`, or dir entry `data/a/` then file `data/a`. Expect `BackupError`. [C: raw `FileExistsError`.] FAIL on any non-`BackupError`.
7. `data/./x` duplicates `data/x`. Expect refused as duplicate before writing. Currently caught later by the manifest check; PASS only if no member is written twice.

### B. Symlinks and hardlinks
8. Zip member with symlink mode bits (`0o120777`). Expect refused. (Covered.)
9. Symlinked file or folder inside the live data folder at backup time (e.g. `memory.db -> /etc/shadow`, `user/ -> /`). Expect it is not followed and the backup says so in its output. FAIL if followed, or skipped with no message (silent data loss).
10. Hardlink inside the data folder to a file outside it (made by actor F or C with write access). Expect refused or reported. FAIL if the outside file's content ends up in the backup.
11. Plant a symlink at `.mahiki-backup-<next stamp>.zip.partial` in the backup folder. Expect the backup refuses or replaces the link without following it. [C: victim file overwritten.] FAIL.
12. Same at `.<name>.partial` in the offsite folder. Expect same. FAIL if `shutil.copyfile` writes through it.
13. Backup folder itself is a symlink into the data folder. Expect the skip logic (`resolve()`) still excludes it, and no backup contains an earlier backup.

### C. Zip bombs and resource use
14. 42.zip-style member: tiny compressed, header says 1 KB, expands to 10 GB. Expect stop at the limit, staging removed. (Partly covered; measure peak RAM.)
15. 1,000,000 empty members. Expect refused on count before writing. [C: 20,000 empty files were written before the manifest check refused.] FAIL if more than a small fixed number of files are created.
16. Deep nesting `data/a/a/a/...` 5,000 levels. Expect refused before writing. FAIL on `OSError` or traceback.
17. 1.9 GB valid backup restored on a 4 GB RAM box. Expect it completes. Hypothesis: `read_bytes` + `decrypt` + `verify_tree` push RSS over 4 GB. FAIL on `MemoryError` or OOM kill.
18. Data folder grows past 2 GiB. Expect a clear message that names the limit at backup time. FAIL if every scheduled backup silently fails.
19. `GET /api/v1/export` from user A in a loop for a user near 128 MB. Expect a rate limit or bounded memory, and other users' requests and background tasks keep running. Hypothesis: `_collect` reads everything before the size check and holds `background._lock`, stalling the worker. FAIL if another user's task stalls for more than a few seconds.

### D. Manifest and archive tampering
20. Change one byte in `users.db` and recompute the manifest hash. Expect refused. Hypothesis: accepted when unencrypted (documented gap). Breaker records it as FAIL against the blueprint, not a bug in the code.
21. Forge a full backup with an extra admin user and a valid manifest, name it `.zip.enc`, restore with the passphrase set. Expect refused because it is not encrypted. [C: accepted by `verify`.] FAIL.
22. Encrypted backup with salt or nonce bytes flipped, or ciphertext truncated by 1 byte. Expect "wrong passphrase, or the file was changed". (Should PASS.)
23. `users.db` in the forged backup carries a trigger (`CREATE TRIGGER ... AFTER INSERT ON <sessions or users> BEGIN UPDATE users SET admin=1 ...`). Expect restore refuses databases whose schema differs from the expected one. Hypothesis: `integrity_check` passes, and the trigger runs on the server's next write. FAIL.
24. Manifest `bytes` is a float, a huge int, negative, or `sha256` uppercase hex. Expect `BackupError`. FAIL on traceback or acceptance of a mismatch.
25. Empty manifest (`files: {}`) and empty `data/`. Expect refused: a backup with no `users.db` is not a backup. [C: accepted; and `--to` equal to the data folder produces exactly this.] FAIL.

### E. Journal integrity and head mismatch
26. Truncate the live `auth.jsonl` by 2 lines, then back up. Expect refused or the backup marked "journal did not verify". [C: kept and verified OK.] FAIL.
27. Live journal fine, `.head` deleted. Expect backup reports a journal with no head (cannot detect tail loss). FAIL if silent.
28. Any user with an `audit.jsonl` (run one tool), then back up. Expect success. [C: `KeyError: 'seq'`, backup impossible.] FAIL. Release blocker.
29. Append a half-written line (no newline) to `journal.jsonl` while backing up. Expect the cut drops it and the backup head matches the cut. Then restore and start the server: the next append must extend the chain. FAIL if `verify` on the restored server fails after one new event.
30. Non-UTF-8 byte in a journal. Expect `BackupError` naming the file. FAIL on `UnicodeDecodeError`.

### F. Restore safety
31. Restore with the server running (POSIX). Expect refused (lock file or PID check). Hypothesis: succeeds; the server keeps writing into `*.replaced-*`; new chats are lost. FAIL.
32. Same on Windows. Expect refused. Hypothesis: `PermissionError` traceback after the old folder may already be renamed. FAIL.
33. Kill -9 the restore between the two `os.replace` calls (`backup.py:378` and `381`). Expect the next `serve` refuses to start on a missing folder while a `.replaced-*` or `.mahiki-restore-*` exists. Hypothesis: `serve` creates a fresh empty install. FAIL.
34. Restore into a non-empty folder without `--overwrite`. Expect `RestoreRefused`, exit code 2, nothing touched. (Should PASS.) Then with `--overwrite` on a folder that has a file open by another process. Expect a clean error, old folder intact.
35. Restore a 30-day-old backup after a key reset and a delete-user. Expect a loud warning that lists users whose key would revert and users who would come back, and a second confirmation. FAIL if silent.
36. Restore writes on a shared box: check modes of the restored tree before `serve` runs, and leftover `.mahiki-restore-*` after a crash. Expect `0700`/`0600`. FAIL on `0755`/`0644`.

### G. Backup while things change
37. Backup while 10 threads chat and a background task runs. Expect every `.db` passes `integrity_check` and the backup restores and serves. Also run a `delete-user` mid-walk: expect `BackupError` or a backup that is consistent (user in `users.db` iff folder present). Hypothesis: raw `FileNotFoundError`/`sqlite3.OperationalError`, or a backup with a user row and no folder. FAIL on either.
38. Disk full (small tmpfs or loop device) during backup, offsite copy and restore. Expect `BackupError`, no `.partial` left, staging removed, old data intact. Hypothesis: `OSError` traceback and a hidden `.partial` that retention never deletes. FAIL.

### H. Export and per-user isolation
39. Cross-user export: user A's token with `?user=B`, `X-User`, path tricks `/api/v1/export/../export`, CLI `--user B` with A's key. Expect only A's rows. (Covered for basics.) Add: a background task owned by B whose `bg_log` row has `task_id` equal to one of A's task ids (if ids can collide or be chosen). FAIL on any B byte in A's zip. Also check export over plain HTTP is refused unless loopback, and B (stolen token) can export without re-entering the key: record as FAIL against deny-by-default.

### I. Retention, offsite, permissions, scheduler
40. Run each, expect the safe result:
   - (a) Files named `mahiki-backup-2999...zip` in the backup folder, then `--keep 3`. Expect real backups kept (retention should only count backups it verified, or that it made). [C: deleted the only real one.] FAIL.
   - (b) Clock set back one day (no RTC, NTP down), then `--keep 1`. Expect the newest real backup kept. FAIL if the new one sorts older and the good one is deleted, or vice versa.
   - (c) Mode of every backup and export file. Expect `0600`. [C: `0644`.] FAIL.
   - (d) Offsite folder on the same disk as the backup folder but a different path. Expect at least a warning. Offsite folder not mounted (empty mountpoint dir exists). Expect refused. Hypothesis: the mountpoint check only checks `is_dir`, so writing to the empty mountpoint on the local disk succeeds. FAIL.
   - (e) `schedule-backup` with `MAHIKI_HOME` set: the cron line must back up that folder. Hypothesis: it backs up the default. FAIL. With `MAHIKI_HOME='C:\x & calc'`: the `schtasks` line must not run `calc`. FAIL if it would. With `--to /mnt/b%ups`: cron line must work. FAIL.
   - (f) `MAHIKI_BACKUP_PASSPHRASE` in the environment: check `ps e`, `/proc/<pid>/environ`, shell history in the docs' examples. Expect docs warn and prefer the prompt. Passphrase `12345678` accepted: expect at least a strength warning. scrypt `N=2^15` is below the current OWASP floor (`N=2^17`) and the parameters are not stored in the header, so they can never be raised without breaking old backups. Record as FAIL against the design.

---

## 4. Release blockers

Do not merge PR #17 until these are fixed and have tests:

1. **Backup crashes on any `audit.jsonl`** (attack 28). Backup does not work on a server that has ever run a tool.
2. **Backup launders a truncated or edited journal** (attack 26). Breaks the audit-integrity rule.
3. **Plain archive accepted where an encrypted one is expected** (attack 21). Bind the choice: if a passphrase is given, require the magic; better, add an HMAC over the manifest keyed from the passphrase or a server key so unencrypted backups are also tamper-evident.
4. **Backup and export files are world-readable; `.partial` follows symlinks** (attacks 11, 12, 40c). Set umask 077 in the backup/export CLI path; open partials with `O_CREAT|O_EXCL|O_NOFOLLOW` (or `os.open` with mode `0o600` and a random name).
5. **Retention can delete every real backup** (attack 40a). Only delete files that are older than the one just written and verified, never by name order alone.
6. **Restore with the server running** (attacks 31-33). A lock file written by `serve`, checked by restore, plus a recovery path for the crash window.
7. **Empty backup is "verified"** (attack 25). Refuse `--to` inside or equal to the data folder; refuse a manifest without `users.db`.

Should fix before real users (not blockers): 6, 15, 16, 19, 23, 35, 36, 37, 38, 40b, 40e, 40f.

---

## 5. What the advisor could not verify

- Nothing was run on Windows or macOS: attacks 2-5, 32 and the Windows half of 36 are hypotheses.
- Restore over a running server, crash windows, disk full, peak RAM on a 4 GB box, and the delete-user race were reasoned from the code, not run.
- The SQLite trigger attack (23) was not built; it depends on which tables the server writes on startup.
- `docs/OPERATIONS.md` commands were not executed by the advisor (the branch has `tests/test_operations_doc.py` for that). `docs/MERGE_ORDER.md` was not checked against the live PR graph.
- The full test suite was not run. The probe script runs against the module directly.

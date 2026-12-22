# MAHIKI operations: home server PC

For the server PC that holds the data for the household. Plain steps, one job per step.

Every command below is checked by `tests/test_operations_doc.py`: each one runs with `--help` and must parse.
Things with no command on any PR are marked **Not built**. Those are real gaps, not steps you can skip. Commands that exist only on another PR are marked with that PR.

Use `python3`. Run commands from the MAHIKI code folder unless a step says otherwise.

## Stack map: which PR gives which command

The commands in code blocks below come from PRs #12, #14 and #17 (one stack: #12, then #14, then #17). Each PR is listed with the branch it comes from. Until the stacks merge, a command from another PR does not exist on the branch you run.

| PR | Branch | Base | Commands it provides |
|---|---|---|---|
| #12 | `claude/backend-users` | `claude/web-ui` | `adduser`, `reset-key`, `serve` (with TLS flags), `chat` |
| #13 | `claude/backend-init` | `claude/backend-users` | `users`, `disable`, `enable`, `delete-user`, `rotate-admin-key`, `init`. Not in the stack below |
| #14 | `claude/backend-users-tasks` | `claude/backend-users` | `kill`, `task`, `templates`, `new` |
| #16 | `claude/project-thread-ehthjd` | `claude/backend-users-tasks` | `egress`, `list`, `skill`, `review`, `approve`, `audit` |
| #17 | `claude/backup-export-task-queue` | `claude/backend-users-tasks` | `export`, `backup` (with `verify`, `--offsite`, `--encrypt`), `restore` (with `--check`), `schedule-backup` |

The `backup` and `restore` commands in this guide need PR #17. PR #16's commands are not used here.



## 1. First install

1. Install Python 3.11 or newer. Check it:
   ```
   python3 --version
   ```
2. Copy the MAHIKI code folder to the server PC. Run the tests once. Expect `OK`:
   ```
   python3 -m unittest
   ```
3. Choose the data folder and set it for every command. The default is `~/.mahiki`. Example for Linux:
   ```
   export MAHIKI_HOME=/srv/mahiki-data
   ```
   On Windows, set `MAHIKI_HOME` as a user environment variable so the scheduler and the service see it too.
4. Optional, for the local model: see `scripts/check_models.py` and docs/SERVER.md.

## 2. Create users

Each person gets a name and a key. The key is shown once. Give it to them in person, and do not store it in plain text next to the backups.

```
python3 -m mahiki adduser Asha
```

Creating users over the network is off unless the server starts with `MAHIKI_ADMIN_KEY`. See docs/SERVER.md. Leave it off unless you need it.

## 3. TLS for other devices on the home network

Make a certificate once (openssl command in docs/SERVER.md). Put the server's LAN address in it. Then start the server with the certificate and key, using the server's own LAN address:

```
python3 -m mahiki serve --host 192.168.1.20 --tls-cert /srv/mahiki/mahiki-cert.pem --tls-key /srv/mahiki/mahiki-key.pem
```

- Before the family uses it for real, serve on the Tailscale address, not on a Wi-Fi one like in these examples ("Condition for going live" in docs/SECURITY.md).
- Without `--host`, the server listens on `127.0.0.1` only (this PC). That is the safe default.
- A network address without TLS is refused. `--accept-plain-http` overrides that. Do not use it for real data.
- Each phone or computer must be given `mahiki-cert.pem` to trust.

## 4. Run it as a service

**Not built:** MAHIKI has no installer and no service setup. The command to run is the `serve` line above, with your flags. To keep it running after a restart, wrap that command with the system's own tool. Example for Linux systemd (this file is an example you write yourself; it is not generated or tested here):

```
[Service]
WorkingDirectory=/srv/mahiki-code
Environment=MAHIKI_HOME=/srv/mahiki-data
ExecStart=/usr/bin/python3 -m mahiki serve --host 192.168.1.20 --tls-cert /srv/mahiki/mahiki-cert.pem --tls-key /srv/mahiki/mahiki-key.pem
Restart=on-failure
```

Check that it answers. This uses the health route, which needs no key:

```
curl -k https://192.168.1.20:8765/api/v1/health
```

`-k` is needed only because the certificate is self-signed.

## 5. Backups

Keep backups on a different disk from the data. A backup on the same disk does not protect against a dead disk.

**Daily, by the scheduler:** print the entry for your system, then paste it into cron, launchd or Task Scheduler yourself. MAHIKI installs nothing:

```
python3 -m mahiki schedule-backup --to /mnt/backups --keep 14 --time 02:30
```

Scheduled backups are not encrypted. A scheduler cannot ask for a passphrase.

**Manual local backup:**

```
python3 -m mahiki backup --to /mnt/backups --keep 14
```

Each backup is copied, unpacked into a temp folder, and checked before it is kept. A failed check keeps nothing.

**Offsite copy:** a second folder, such as a drive you plug in or a synced folder. The folder must already exist. If the drive is not mounted, the command refuses instead of writing to the local disk:

```
python3 -m mahiki backup --to /mnt/backups --keep 14 --offsite /mnt/usb-drive
```

The copy is compared by SHA-256 and verified. A failed copy is removed. The local backup stays.

**Encrypted backup (for copies that leave the house):** needs `pip install cryptography`. The passphrase comes from `MAHIKI_BACKUP_PASSPHRASE` or a prompt. Keep the passphrase somewhere other than the backup disk. A lost passphrase means lost backups.

```
python3 -m mahiki backup --to /mnt/backups --keep 14 --encrypt
```

**Not built:** no network or cloud upload, no incremental backups (each backup is a full copy), and no alert when a scheduled backup fails.

## 6. Restore drill (once a month)

Practise the restore before you need it. Use a second data folder, not the real one.

1. Check every backup in the folder:
   ```
   python3 -m mahiki backup verify /mnt/backups
   ```
2. Dry run on the newest backup. It lists what would change and writes nothing:
   ```
   python3 -m mahiki restore /mnt/backups/mahiki-backup-20261221-023000.zip --check
   ```
3. Restore into a test folder and start a server on it:
   ```
   export MAHIKI_HOME=/tmp/restore-test
   python3 -m mahiki restore /mnt/backups/mahiki-backup-20261221-023000.zip --key-file /secure/backup.key
   python3 -m mahiki serve
   ```
   The empty test folder has no `backup.key`, so `--key-file` (the server's key file, kept outside the data folder) is required. Log in with a real user's key. Check their memory and conversations look right. Then stop that server and set `MAHIKI_HOME` back to the real folder.

**Passphrase:** `MAHIKI_BACKUP_PASSPHRASE` can supply it, but an environment variable is visible to other users on the machine and can end up in shell history. Prefer the prompt. The server key itself is never in the data folder.

**Server key:** `python3 -m mahiki doctor` checks the data folder, the key and restore state (writes nothing). `python3 -m mahiki backup key export` prints the signing key as a recovery copy. Store it away from the backups.

**Service account:** the account that runs the server must own the data folder and its key folder. An account with no home folder needs `XDG_CONFIG_HOME` set to a folder it owns.

**Moving to a new machine:** copy the whole key folder (`~/.config/mahiki`, on Windows `%APPDATA%\mahiki`, on macOS `~/Library/Application Support/mahiki`), not only `backup.key`. It holds what the restored data needs: `backup.key` (journals and backups), `audit.key` (audit logs), `credit.key` (credit ledgers) and `key-resets.log` (key resets, revoked devices and disabled accounts that a restore must not undo). It also holds `log-heads/`, the record of where each log ended (`MAHIKI_LOG_REGISTER` names another folder); the server's account must be able to write there. Copy it together with the data, with the server stopped. Without `audit.key` and `credit.key` the server refuses the restored audit logs and ledgers.

**For a real restore:** stop the server first. A running server holds the data folder lock, so restore refuses to run while it is up; it never stops the server for you. Then:

```
python3 -m mahiki restore /mnt/backups/mahiki-backup-20261221-023000.zip --overwrite
```

Without `--overwrite`, restore refuses when the data folder already has data. With it, the old folder is moved aside to a name ending in `.replaced-<time>`. Nothing is deleted. Delete that folder by hand only after you have checked the restored server.

## 7. Upgrade (with a backup first)

1. Make and check a backup:
   ```
   python3 -m mahiki backup --to /mnt/backups/pre-upgrade --keep 30
   python3 -m mahiki backup verify /mnt/backups/pre-upgrade
   ```
2. Stop the server. Keep the old code folder as it is.
3. Copy the new code over a new folder. Run the tests there:
   ```
   python3 -m unittest
   ```
4. Start the new server, then check the kill switch is off:
   ```
   python3 -m mahiki serve --host 192.168.1.20 --tls-cert /srv/mahiki/mahiki-cert.pem --tls-key /srv/mahiki/mahiki-key.pem
   python3 -m mahiki kill status
   ```

The accounts database (`users.db`) is upgraded when the server starts. There is no separate migration command.

**Rollback:** stop the server, start the old code folder, and restore the pre-upgrade backup with `--overwrite` (see section 6).

## 8. Rotate a user's key

Use this when a key may have leaked or the person lost theirs. It creates a new key, shows it once, and ends that user's sessions at once:

```
python3 -m mahiki reset-key Asha
```

This only works on the server PC, by design. Give the new key to the person in person.

## 9. Disable, enable or delete a user

**Built on PR #13's branch (`claude/backend-init`), which lands when the stacks merge.** It is not in the stack this guide's commands come from, so none of these work on PR #17's branch yet. Once PR #13 is in:

- `users` lists everyone and whether each is disabled.
- `disable NAME` stops that person logging in. Their sessions end at once. Their data is kept.
- `enable NAME` lets a disabled person log in again.
- `delete-user NAME` deletes the user and every file they have. It asks you to type the exact name again. This cannot be undone.

Before any `delete-user`, export their data while you still have their key (see the export command below). Do not delete a user's folder by hand. That is not tested, and the shared task database keeps rows for them.

Until PR #13 is in, the closest step is to reset their key (section 8) and not give them the new one. Their old key stops working at once, but their data stays on disk.

Export, which needs their key and never overwrites an existing file:

```
python3 -m mahiki export --user Asha --out /mnt/exports/asha-export.zip
```

## 10. Kill switch

Stops every background task on the server, and refuses new ones, until you turn it off. Use it if a task misbehaves. It works from this PC's command line only.

```
python3 -m mahiki kill status
python3 -m mahiki kill on
python3 -m mahiki kill off
```

Turning it off does not restart cancelled tasks. Turning it on cancels active tasks at their next check, so a step already running may finish.

## 11. Weekly checks

Once a week, check these in order:

1. The newest backup verifies:
   ```
   python3 -m mahiki backup verify /mnt/backups
   ```
2. The kill switch is off, unless you turned it on on purpose:
   ```
   python3 -m mahiki kill status
   ```
3. The server answers the health route (section 4).
4. The backup folder and the offsite drive have free space. Look at the disk with your system's tool, for example `df -h /mnt/backups`.
5. The newest backup date matches the schedule. A missing file means the scheduled job is not running.

**Not built:** there is no alert. These checks are manual.

## Where things are

- Data folder: `MAHIKI_HOME` (default `~/.mahiki`).
- Each user's data: `users/<user id>/`. Accounts and sessions: `users.db`. Auth events: `auth.jsonl`.
- Known gaps: README, NOT_BUILT list.

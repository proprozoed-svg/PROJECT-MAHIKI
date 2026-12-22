# Running the MAHIKI server

The server runs on the machine that holds the data. The desktop app connects to it.

## Quick start (this machine only)

```
python3 -m mahiki serve                     # http://127.0.0.1:8765/api/v1
```

Loopback (`127.0.0.1`, `localhost`, `::1`) needs nothing else.

## Another machine on the network

Use TLS. It is the default you should choose.

1. Make a certificate and key (once). This is a self-signed certificate, so each app needs to
   trust this one file:

   ```
   openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
     -keyout mahiki-key.pem -out mahiki-cert.pem \
     -subj "/CN=mahiki" -addext "subjectAltName=IP:192.168.1.20,DNS:mahiki.local"
   ```

   Put the server's real LAN address in `IP:` and its name in `DNS:`.

2. Start the server with both files. Before the family uses it for real, serve on the Tailscale address, not on a Wi-Fi
   one like in these examples ("Condition for going live" in docs/SECURITY.md):

   ```
   python3 -m mahiki serve --host 192.168.1.20 --tls-cert mahiki-cert.pem --tls-key mahiki-key.pem
   ```

   Or set `MAHIKI_TLS_CERT` and `MAHIKI_TLS_KEY` instead of the flags.

Give both `--tls-cert` and `--tls-key`, or neither. TLS 1.2 is the minimum.

## Plain HTTP on a network (not recommended)

Another address without TLS is refused, unless you say so:

```
python3 -m mahiki serve --host 192.168.1.20 --accept-plain-http
```

This prints a loud warning at startup. Anyone on that network can read passwords, keys and chat
text in transit. Only use it on a network you trust. The server writes a `server_started` line
to `auth.jsonl` with the reason, so the choice is on record.

## Binding rules

| Address | TLS given | `--accept-plain-http` | Result |
|---|---|---|---|
| loopback | no | no | starts, no warning |
| loopback | yes | no | starts, HTTPS |
| other | yes | no | starts, HTTPS |
| other | no | yes | starts, HTTP, loud warning |
| other | no | no | refused, exit code 2 |

A TLS file that does not exist refuses to start, with the path in the message.

## Creating users over HTTP

Off by default. To allow it, keep the admin key in a file and point the server at it:

```
MAHIKI_ADMIN_KEY_FILE=/etc/mahiki/admin.key python3 -m mahiki serve
```

The file holds only the key (one line, at least 20 characters). The server refuses to start unless
the file is readable by its owner alone (`chmod 600`) and owned by the user running the server. On
Windows those checks are not possible with the standard library, so restrict the file with the
file's permissions. Setting both `MAHIKI_ADMIN_KEY` and `MAHIKI_ADMIN_KEY_FILE` is refused.

A request to `POST /api/v1/users` then needs the header `X-Admin-Key` with that key. Without it,
every request gets the same `403`. The key must be at least 20 characters, or the server will not
start. Five wrong keys within 10 minutes from one address lock that address for 15 minutes. Other
addresses are not affected, and the right key always works.

To rotate the admin key, run `python3 -m mahiki rotate-admin-key` on the server machine. It prints a
new key once. The old key (stored, or from the key file) stops working at once, with no restart.
The stored key is kept as a SHA-256 digest in `admin.json` under `MAHIKI_HOME`, and the stored key
wins over the environment variable. Users can always be made on the machine with `adduser`.

## Behind a reverse proxy

If a proxy sits in front of the server, the admin limit would see only the proxy's address. List
the proxy's IP so the server reads the real client from `X-Forwarded-For`:

```
python3 -m mahiki serve --host 192.168.1.20 --tls-cert ... --tls-key ... --trusted-proxy 192.168.1.5
```

or set `MAHIKI_TRUSTED_PROXIES=192.168.1.5` (comma-separated for more). The header is read only
when the connection comes from a listed address. From any other address it is ignored, so a client
cannot pick its own address to dodge the admin limit.

## Running on the home server PC

This section is instructions only. Nothing here is installed by the project, and none of it has
been run on a real machine yet. Check each step on the machine you use.

Before any of these, do the TLS steps above once, and put the certificate and key in a folder only
the service user can read. Put the admin key in its own file, readable by the service user alone,
and point `MAHIKI_ADMIN_KEY_FILE` at it. The key is then never in a service definition, a shell
history or a process list.

### Linux (systemd)

Create `/etc/systemd/system/mahiki.service`:

```
[Unit]
Description=MAHIKI server
After=network-online.target
Wants=network-online.target

[Service]
User=mahiki
WorkingDirectory=/opt/mahiki
Environment=MAHIKI_HOME=/var/lib/mahiki
Environment=MAHIKI_ADMIN_KEY_FILE=/etc/mahiki/admin.key
ExecStart=/usr/bin/python3 -m mahiki serve --host 192.168.1.20 --tls-cert /etc/mahiki/cert.pem --tls-key /etc/mahiki/key.pem
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

`/etc/mahiki/admin.key` holds only the key, on one line. Make it owned by `mahiki` and mode 600:

```
sudo install -o mahiki -g mahiki -m 600 /dev/null /etc/mahiki/admin.key
sudo editor /etc/mahiki/admin.key      # paste the key, save
```

Then:

```
sudo systemctl daemon-reload
sudo systemctl enable --now mahiki
systemctl status mahiki
```

### macOS (launchd)

Create `/Library/LaunchDaemons/com.mahiki.server.plist` (owner root, mode 644). It holds no secret.
The server runs as root here, so put the admin key in `/etc/mahiki/admin.key`, owned by root with
mode 600:

```
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.mahiki.server</string>
  <key>WorkingDirectory</key><string>/opt/mahiki</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>-m</string><string>mahiki</string><string>serve</string>
    <string>--host</string><string>192.168.1.20</string>
    <string>--tls-cert</string><string>/etc/mahiki/cert.pem</string>
    <string>--tls-key</string><string>/etc/mahiki/key.pem</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>MAHIKI_HOME</key><string>/var/lib/mahiki</string>
    <key>MAHIKI_ADMIN_KEY_FILE</key><string>/etc/mahiki/admin.key</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>/var/log/mahiki.err</string>
</dict>
</plist>
```

Load it with `sudo launchctl bootstrap system /Library/LaunchDaemons/com.mahiki.server.plist`.
To stop it, use `sudo launchctl bootout system/com.mahiki.server`.

### Windows (service with NSSM)

NSSM ("Non-Sucking Service Manager") runs any program as a Windows service. Install it from
nssm.cc, then run these in an administrator prompt. Paths are examples:

```
nssm install Mahiki "C:\Python313\python.exe" "-m mahiki serve --host 192.168.1.20 --tls-cert C:\mahiki\cert.pem --tls-key C:\mahiki\key.pem"
nssm set Mahiki AppDirectory C:\mahiki\app
nssm set Mahiki AppEnvironmentExtra MAHIKI_HOME=D:\mahiki-data MAHIKI_ADMIN_KEY_FILE=C:\mahiki\admin.key
nssm set Mahiki Start SERVICE_AUTO_START
nssm set Mahiki AppStdout C:\mahiki\logs\out.log
nssm set Mahiki AppStderr C:\mahiki\logs\err.log
nssm start Mahiki
```

Save the admin key in `C:\mahiki\admin.key` (one line). Restrict that file in its Properties,
Security tab, to the service account and Administrators. The key file's permissions are not checked
on Windows, so this step is yours to do. NSSM keeps its environment in the registry; it now holds
only the file's path, not the key. Restrict the `D:\mahiki-data` folder to the service account too.

### TLS certificate steps (summary)

1. Find the server's LAN address (for example `192.168.1.20`) and keep it fixed. Use a DHCP
   reservation on the router.
2. Run the `openssl req` command in "Another machine on the network" with that address in `IP:`.
3. Copy `cert.pem` to each app that connects, so the app trusts this one certificate.
4. Keep `key.pem` on the server only. Restrict it to the service user.
5. When the certificate expires (365 days in the example), make a new one, then restart the service.
   Apps must trust the new file too.

### After it starts

- Check from another machine: `curl --cacert cert.pem https://192.168.1.20:8765/api/v1/health`.
- `GET /api/v1/status` (with a login) shows whether Ollama and the installed models are reachable.
- To rotate the admin key, run `python3 -m mahiki rotate-admin-key` on the server machine. Save the
  new key into the key file, replacing the old line. The stored key wins over the file, so the old key
  stops working at once. Keep the file up to date, or the next start will still work only with the
  stored key.

## Checking the setup: `doctor`

`python3 -m mahiki doctor` checks this machine without changing anything and without the network.
It prints PASS, WARN or FAIL for each check, with the fix for anything that is not PASS, and exits 1
on any FAIL. It checks:

- Python version
- the data folder: exists, writable, not readable by other users (POSIX)
- the admin key file and the stored admin key
- TLS: both settings, the files exist, the certificate and key match (expiry is not checked; use
  `openssl x509 -noout -enddate -in CERT`)
- the bind address and port: a network address needs TLS or an explicit choice of plain HTTP; the
  port is in range and free
- trusted proxies: valid addresses
- optional packages (the desktop app's PySide6)
- disk space
- the databases (`PRAGMA integrity_check`, opened read-only) and the audit journals (hash chain)

Pass `--host`, `--port` and `--accept-plain-http` to check the address you plan to use.

Ollama is not asked by default. `doctor --check-ollama` asks it once, on this machine only (the
address must be loopback, such as `http://127.0.0.1:11434`; any other address is refused without
being asked). It waits 3 seconds at most. It reports whether Ollama answers, and for each recommended
model (`qwen3.5:9b`, `qwen2.5-coder:7b`, `phi4-mini`) whether it is pulled. Each missing model gets its
exact `ollama pull` line. Nothing is pulled automatically.

## First setup in plain questions: `init --guided`

`python3 -m mahiki init --guided` asks for the data folder, whether you want an admin key file (and
where), the first user's name, and how other computers will connect (only this computer, or other
computers with a certificate you already have, or other computers with one you will make later). It
creates the folder (private to you) and the admin key file (readable by you only, never overwritten),
and it prints each key once. At the end it prints the exact environment lines and the serve command.

`--dry-run` asks the same questions and prints what it would do. It creates nothing: no folder, no
file, no database, and no key.

## Local models: `mahiki models`

`python3 -m mahiki models` shows the three task types, the model each uses, where that comes from
(environment, saved, or default), and which specialist uses it. Below that it lists each route with
its circuit state (closed, open or half-open), its failure count and the kind of its last error
(for example `ValueError`; the message itself is never stored).

`python3 -m mahiki models set TASK MODEL` saves a model for `chat`, `code` or `small-fast`. The name
must be letters, digits, dot, dash, underscore or slash, with an optional `:tag`, up to 64 characters.
Anything else is refused and nothing is written. The choice is stored in `models.json` in the data
folder. An environment variable for that task still wins, and the command says so when one is set.
The server reads the choice when it starts, so restart it after a change.

The circuit states that `models` prints are from a fresh start. The live state of a running server is
in `GET /api/v1/status` (after you log in), which also shows the last error per route.

## Safe mode and policy

Approval lock: five wrong approval keys for one user lock approvals for that user for 15 minutes.
Logins are not affected. `mahiki doctor` shows a WARN for any such lock in the last 24 hours.


- `mahiki safe-mode on|off|status`: server-wide safe mode. On: only read tools (tier 0) run for every
  user, and background tasks do not start. It survives restarts and is journaled. A missing file means
  off; an unreadable file means on, so a damaged file fails closed.
- Each user's `policy.json` (in their folder on the server) is enforced on every tool call, chat and
  background alike, before the tier check. The `/policy` route shows the rules in force. A quiet-hours
  window or an invalid file pauses that user's background tasks only; other users are not affected.
- `mahiki policy check --user NAME` says whether a user's `policy.json` is valid (exit 1 and the
  reason when it is not). `mahiki policy explain --user NAME` prints the rules in plain words. Both are
  read-only.

## Devices and the device limit

Every client needs a device key (see API.md, "Devices"):

    mahiki device add --user Prozoe --name "Mom's phone"   # key shown once
    mahiki device list
    mahiki device revoke 3ad32202e5f5                       # id or its first 6+ characters

Up to 3 devices are active at once. A device's last request is saved in the database, so a restart
keeps the slots of devices seen in the last 30 minutes (saved at most once a minute per device). Change it with `mahiki serve --max-devices 5` or
`MAHIKI_MAX_DEVICES=5`. `mahiki doctor` lists the registered devices and how many slots were used
recently. Doctor reads the database, so it shows "seen in the last 30 minutes", not the live state;
the live state is in `GET /status` with the admin key.

Journal and log limits: failed logins and lockouts are written at most 30 times a minute to
`auth.jsonl`; the rest are counted and written as one `auth_lines_suppressed` line at the next failure.
A cut-off last line in a journal (power loss mid-write) is moved to `<journal>.torn` on the next
write, so the server still starts. `doctor` reports the chain, and the moved line stays on disk for
a person to read.

Sandbox quota: each user's sandbox holds at most 50 MB in total. A write past that is refused
with a message to delete files first.

## Backup and restore

Run these on the machine that holds the data. They do not need the server to be off.

```
python -m mahiki backup --to /path/to/backups --keep 14
python -m mahiki backup --to /path/to/backups --encrypt   # passphrase from MAHIKI_BACKUP_PASSPHRASE or a prompt
python -m mahiki restore /path/to/backups/mahiki-backup-YYYYMMDD-HHMMSS.zip
python -m mahiki restore FILE --overwrite                  # only when the data folder already has data
```

- A backup copies each database with SQLite's backup API, so it is consistent while the server
  writes. Each backup is extracted into a temp folder and checked (database integrity, journal hash
  chains, every file against the manifest) before it is kept. A failed check keeps nothing.
- `--keep N` keeps the newest N backups with this file name pattern. Other files in the folder are
  never touched.
- Restore checks the archive first. It refuses to overwrite data unless `--overwrite` is given, and
  then moves the old folder aside (named `...replaced-<time>`); it never deletes it.
- Encryption: scrypt and AES-256-GCM, with the optional `cryptography` package (`pip install
  cryptography`). Without it, `--encrypt` says so and stops. A lost passphrase means lost backups.
- `backup --to DIR --offsite OTHER` also copies the finished backup into OTHER, a folder that must
  already exist (a mounted drive, a synced folder). The copy is checked by SHA-256 and by
  verification; a failed copy is removed and the local backup kept. No network code is involved.
  OTHER must be on a different disk: an unmounted drive leaves an empty folder on the local disk, so
  a copy there is refused unless you add `--offsite-same-disk`.
- `restore FILE --check` is a dry run: it lists what would be added, replaced, unchanged, or moved
  aside, and writes nothing. The archive is still fully verified.
- `backup verify FILE_OR_FOLDER` checks every backup with this name pattern in a folder, or one file.
  It writes nothing into the folder. Exit 0 only when all pass.
- `schedule-backup --to FOLDER [--time HH:MM] [--every daily|weekly] [--keep N]` prints a cron line,
  a launchd plist and a Windows `schtasks` command. It installs nothing and runs nothing. The
  Windows line was written, not run on Windows.
- Every backup is signed with the server key: 32 bytes, mode 0600, in the OS config folder
  (`~/.config/mahiki/backup.key` on Linux, `~/Library/Application Support/mahiki/` on macOS, `%APPDATA%\mahiki\`
  on Windows), or at the path in `MAHIKI_BACKUP_KEY`. It is never in the data folder and never in a backup,
  so someone who can only write the data folder cannot sign a backup. A backup that was changed, or made
  by another server, is refused by restore and reported by `backup verify`.
- Keep a recovery copy: `python -m mahiki backup key export` prints the key. Without it, old backups
  cannot be checked. `python -m mahiki doctor` warns when the key is missing. Restoring on a machine
  without the key needs `--key-file PATH`.
- Journal heads are signed with the same server key. The server refuses to open a journal whose head is
  unsigned or does not match, and backups refuse one too. After upgrading an install, stop the server
  and run `python -m mahiki sign-journals` once. It signs only the journals whose chains check out, and
  reports any it refuses. An install from before heads existed needs `sign-journals --without-head` once.
  Use it only for that: if a head is missing on an install that had one, someone may have cut the journal.
- The passphrase can come from `MAHIKI_BACKUP_PASSPHRASE`, but an environment variable is visible to
  other users on the machine and can end up in shell history. Prefer the prompt for anything real.
- Admin changes are logged next to the key, in `key-resets.log` (ids and key hashes only). After a restore,
  every change made after the backup's date is applied again: new keys, a new admin key, disabled accounts,
  revoked devices. An account deleted since then comes back disabled, so you can decide. All sessions end.
- Tasks that were active in the backup are cancelled, because they may have finished since then. Safe mode
  and the kill switch stay on if they were on in the folder being replaced.
- A restore also puts the credit ledger back to the backup's date, so anything spent since then shows as unspent.
- `serve` takes a lock on the data folder. A restore is refused while a server is running, and a server
  is refused while a restore holds the lock. If a restore crashes between its two renames, a marker file
  stays and `serve` will not start until the folder is checked by hand.
- Backups contain everything else in the data folder, including key hashes (not keys). Store them as
  you would the data itself. Use `--encrypt` for copies that leave the machine.

## Limits

- Self-signed certificates only. Each app must be given the certificate file to trust.
- No client certificates, no certificate renewal, no HSTS.
- Login rate limits are per name, not per address (see README, NOT_BUILT).
- Not yet tested on a real phone or another computer on a home network.

## Breaker fixes (docs/review/backend_break_report.md)

- **Sessions.** A user keeps at most 20 live sessions. A new login ends only that user's oldest session, never another user's.
- **Admin key guesses.** Wrong admin keys are limited per socket address (never per X-Forwarded-For), and also globally: 30 wrong keys from any addresses in 10 minutes locks admin for 15 minutes. The right key always works.
- **Rotation.** Every rotation leaves a marker file (`admin.rotated`). If `admin.json` is then deleted, admin fails closed. Only a new rotation fixes it. Deleting both files brings back the old file key, so keep the data folder private.
- **Admin key file.** Must be a plain file (not a link, pipe or folder), owner-only, at most 4 KB, and text.
- **Data folder.** The server refuses to start if the folder is a symlink, the filesystem root, your home folder, writable by other accounts, or holds files owned by another account.
- **Sandbox.** A running total of bytes and files is kept, so writes no longer scan the whole sandbox. Limits: 50 MB and 10,000 files (empty files count).
- **Scheduling.** Queued tasks run round-robin by owner, so one user's queue cannot hold up others.
- **Devices.** A device key alone holds no slot. A slot is taken only after the session token checks out, or for a login attempt (freed again if the login fails). A device revoked from the command line drops its slot and its sessions at the next request. A device key for one account gets the same 401 as a wrong key when used to log in to another account.
- **Chat approvals.** An approved action that is not used within the no-answer window expires.
- **Names.** Full-width forms fold to ASCII, accents do not make a second name, and letters must be Latin (Cyrillic look-alikes are refused).
- **Logins.** One attempt at a time per name, delay included, so parallel connections do not multiply the guess rate.
- **Requests.** Two Host headers get 400. A Host with user-info or a path gets 403. A stalled request gets 408 and is closed. Memory forget ids are capped at 12 digits.
- **Accounts deleted from the command line** lose their queued tasks and memory in the running server at its next tick.

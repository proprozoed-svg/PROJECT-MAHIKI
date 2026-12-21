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

2. Start the server with both files:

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

Off by default. To allow it, start the server with an admin key in the environment:

```
MAHIKI_ADMIN_KEY=<a long random string> python3 -m mahiki serve
```

A request to `POST /api/v1/users` then needs the header `X-Admin-Key` with that value. Without it,
every request gets the same `403`. The key must be at least 20 characters, or the server will not
start. Five wrong keys within 10 minutes lock this route for 15 minutes, for every caller. Users can
always be made on the machine with `adduser`.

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
  reports any it refuses.
- The passphrase can come from `MAHIKI_BACKUP_PASSPHRASE`, but an environment variable is visible to
  other users on the machine and can end up in shell history. Prefer the prompt for anything real.
- Key resets are logged next to the key (hashes only, not keys). A restore re-applies every reset made
  after the backup's date, then ends all sessions, so an old key does not come back.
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

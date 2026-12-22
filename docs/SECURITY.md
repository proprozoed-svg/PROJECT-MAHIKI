# Security notes for the owner

## What is protected

- **Intrusion defence:** addresses that send too many refused requests are banned for 15 minutes, then 1, 6 and 24 hours.
  Each ban is written to the auth log and sent to the owner's alert hook. Localhost is never banned.
- **Entry passphrase:** when `MAHIKI_ENTRY_PASSPHRASE` is set, every request needs it. Wrong guesses are limited per
  address (20 in 10 minutes locks guesses from that address for 15 minutes), with a global alert on spikes.
- **Approvals:** approving an action needs the user's key again and the hash of the exact action shown.
  Chat approvals lapse after 5 minutes. Five wrong keys lock approvals for 15 minutes; logins still work.
- **Tamper evidence:** the auth log and each user's journal are hash-chained, and their heads are signed with a key
  kept in the OS config folder (not beside the data). Edits, cuts, deletions and re-chaining are detected.
- **Connections:** at most 20 per address (200 for localhost). 200 in total, of which 180 at most come from outside, so
  the owner's machine always has 20 slots. Idle connections are closed after 5 seconds. When a cap is full, a new arrival
  closes the oldest connection that has not yet sent its request, so idle sockets cannot lock anyone out. A whole request
  must arrive within 30 seconds.
- **Child processes** (apps and commands) get a short list of environment variables. API keys and Mahiki secrets are not passed on.

## Fail-closed behaviour (accepted, owner-recoverable)

If the auth log cannot be verified against its signed heads, Mahiki **pauses sign-in** (answers 503 with
"sign-in is paused: the owner must recover the auth log"). It does not guess. Causes:

- The log was edited, cut, or deleted.
- The data folder was renamed or moved, or restored on a new computer without its signing key (the key is in the OS config folder).
- The head file is damaged (for example, a power cut before it was flushed; heads are now flushed first, so this is rare).

This is deliberate: a log that cannot be checked must not be trusted, and no one can switch the check off remotely.

### Recovery (owner, on the server machine)

1. Run, in the Mahiki folder on the server machine:
   `python -m mahiki quarantine-auth-log`
2. It checks the auth log, every user's journal and every user's audit log. Only the ones that fail are touched.
   Each failing file, with its head and pending head, is renamed `<name>.quarantined-<time>` (never deleted or overwritten),
   its journal key is retired, and a fresh signed log starts. The first record of each fresh log, `log_quarantined`,
   holds the SHA-256 of the set-aside file. The command prints a JSON report of what it checked and moved.
3. Credit is never reset by this command. Each user's credit ledger is checked against its signed head and reported.
   If one fails, read `python -m mahiki credit verify --user <name>` and decide yourself.
4. Keep the `quarantined-` files as evidence. Sign-in and chat work again at once for logs that now verify.

Over the network the same recovery is `POST /api/v1/admin/quarantine-auth-log` with the admin key (see docs/API.md).
Without the admin key that route refuses. The command line needs access to the server machine itself.

While a log is broken, sign-in and chat answer 503 with "paused: the owner must recover it". Right and wrong
guesses give the same answer, so a broken log does not reveal which passwords are right.

### Restoring a backup on a new computer

Copy the data folder and the signing key from the OS config folder (`mahiki/journals/` and `mahiki/audit.key`) together.
If the key is missing, run the recovery above. The old files stay on disk as evidence.

## Residual limits (known, not fixed)

- Whoever can read the server's config folder can forge a head. Protect that folder as you would a password file.
- A trusted proxy: set `MAHIKI_TRUSTED_PROXIES` only to the proxy's own address. Otherwise every visitor shares one address.
- Approvals for background tasks do not expire after 5 minutes (chat approvals do).
- Alerts print to the server's console until the notify system is connected.

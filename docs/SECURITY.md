# Security notes for the owner

## What is protected

- **Intrusion defence:** addresses that send too many refused requests are banned for 15 minutes, then 1, 6 and 24 hours.
  Each ban is written to the auth log and sent to the owner's alert hook. Localhost is never banned.
- **Entry passphrase:** when `MAHIKI_ENTRY_PASSPHRASE` is set, every request needs it. Wrong guesses are limited per
  address (20 in 10 minutes locks guesses from that address for 15 minutes), with a global alert on spikes.
- **Approvals:** approving an action needs the user's key again and the hash of the exact action shown.
  Chat approvals lapse after 5 minutes. Five wrong keys lock approvals for 15 minutes; logins still work.
- **Tamper evidence:** the auth log and each user's journal are hash-chained, and their heads are signed with a key
  kept in the OS config folder (not beside the data). Edits, cuts, deletions and re-chaining are detected. The same
  folder records where every log and credit ledger ended (`log-heads/`), so one that is deleted, swapped or put back to
  an older copy together with its signature is refused too. The records follow a data folder that is moved or renamed.
- **Log first:** a file change, delete, payment, text or web request writes an `attempt` line before it runs. If that
  line cannot be written, the action does not run. A second line says how it ended. The same goes for a new account, key
  or device, turning an account on, and turning the kill switch or safe mode off. Turning things off never waits for a log.
  `kill on` and `safe-mode on` throw the switch first, by themselves, so they work beside a busy server and also when a
  log, a config file or a key is damaged. They always end with ON, or with a line that says it is not confirmed.
  They name the data folder, and refuse one without Mahiki data, so a mistyped `MAHIKI_HOME` cannot look like a stop.
  When an action has run and only its second line fails, the caller still gets the result, so nobody pays twice.
- **Texts and calls:** hard hourly limits per user, per phone number and in total. A text that may have arrived is tried
  three times at most, an attack alert five times over 19 hours, so in the worst case the same text comes that often. An
  alert that is given up is reported on the console, in the login log and in `/status`. Attack alerts have their own
  small limit and go first. If the alert log fails its check, the
  sender pauses, and the server's console, the login log and `/status` say so.
- **Registered devices:** a stranger's bans and wrong passphrases on the same network do not lock them out. Without a
  login they have the same request and guess limits as an address, counted per device.
- **Connections:** at most 20 per address (200 for this machine or a trusted proxy). 200 in total, of which 180 at most
  come from outside, so the owner's machine always has 20 slots. A connection must send its headers within 5 seconds and
  its whole request within 30. When a cap is full, a new arrival takes the place of the oldest connection whose request
  has not fully arrived, so idle or slow connections cannot lock anyone out.
- **Child processes** (apps and commands) get a short list of environment variables. API keys and Mahiki secrets are not passed on.

## Fail-closed behaviour (accepted, owner-recoverable)

If a log does not match its signed head, Mahiki does not add to it. While the server runs, sign-in (auth log), or that
user's chat and tools (their own logs), answer 503. When it starts, it refuses with a message. Causes:

- The log was edited, cut, deleted, or replaced with an older copy. This includes putting an old data folder back by hand:
  use `python -m mahiki restore`, which records the restored logs.
- The data was restored on a new computer without its key folder. Renaming or moving the data folder is fine
  (the logs are recorded again at the new place).
- The head file is damaged.

This is deliberate: a log that cannot be checked must not be trusted, and no one can switch the check off remotely.
Right and wrong keys get the same answer, so a broken log does not show which keys are right.

### Recovery (owner, on the server machine)

1. Run `python -m mahiki quarantine-auth-log`. It works while the server runs or while it is stopped.
2. It checks the auth log, the alert sender's log, and every user's journal and audit log. Only the ones that fail are
   touched. Each failing file and its head are renamed `<name>.quarantined-<time>` (never deleted or overwritten), and a
   fresh signed log starts. Its first line, `log_quarantined`, holds the SHA-256 of the file set aside. The command
   prints a report of what it checked and moved. For a log that was deleted, the first line and the report say how many
   lines are gone.
3. Credit is never reset. Each ledger is checked and reported. If one fails, read the output of
   `python -m mahiki credit verify` and decide yourself: restore a backup, or accept the ledger as it is by moving
   `credit.head.json` away and running `python -m mahiki credit adopt-head --user NAME`.
4. Logs listed under `unsigned` are from before heads were signed. They are not damaged: run
   `python -m mahiki sign-journals` once.
5. Keep the `quarantined-` files as evidence.

Over the network the same recovery is `POST /api/v1/admin/quarantine-auth-log` with the admin key (see docs/API.md).
Without the admin key that route refuses. The command line needs access to the server machine itself.

### Restoring a backup on a new computer

Copy the data folder and the whole key folder together (docs/OPERATIONS.md). If the keys are lost, run the recovery
above. The old files stay on disk as evidence.

## Residual limits (known, not fixed)

- Whoever can read the server's config folder can forge a head. Protect that folder as you would a password file.
- A trusted proxy: set `MAHIKI_TRUSTED_PROXIES` only to the proxy's own address. Otherwise every visitor shares one address.
- A log that was deleted before this server first recorded it (before the upgrade) looks like a new log.
- Alerts reach the owner's phone only when family alerts are set up (docs/NOTIFY.md). Otherwise they print to the
  server's console.
- The server holds at most 180 connections from outside at once, and makes room by dropping one, never one that is being
  answered: first one that was answered and is only held open, then one from an address with 20 or more connections in
  the last minute that never sent a whole request, then from one with 10 or more unfinished requests, then the oldest.
  A flood from so many addresses that each stays below 20 a minute (more than a thousand of them), or one on an
  overloaded computer, can still cut off slow visitors. So can any flood for a home where many slow phones try again at
  once without a pause: its own losses count against it. Only a proxy or VPN in front stops that.
  During a flood, an app that keeps its connection open also loses it, often in the middle of its next request, and has to
  connect again. Clients that ask for many answers and never read them can do the same harm on an overloaded computer.
- **Condition for going live:** because of the limit above, strangers must not be able to reach the server at all. Serve
  only on the computer's Tailscale address (`--host 100.x.y.z`), with only the family's devices in that tailnet. Do not
  forward a port on the router and do not turn on Tailscale Funnel. On a Wi-Fi address, every device on that Wi-Fi can
  reach the server. This arrangement has not been tested yet.
- More limits: docs/KNOWN_WEAKNESSES.md.

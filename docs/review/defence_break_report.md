# Break report: intrusion defence (PR #31)

Target: `claude/project-thread-c8qcos` at `c1c65aa0`. Probes: `tests/redteam_defence/`. Run them with
`python tests/redteam_defence/run_all.py` (about 15 seconds). PASS means the attack was stopped.

Baseline before the attacks: 644 unit tests pass (1 skipped), and all 72 older egress attacks are stopped.

## Round 1

```
FAIL   A01  High    A stolen session token alone approves an irreversible action
         approve without user key or action_hash gave 200; file deleted
FAIL   A02  High    A stolen session token approves a background tier-3 action
         task approval with only the session gave 200; file deleted
FAIL   A03  Medium  A chat approval stays usable for ever
         approved once, still runs 30 days later
PASS   A04  High    A token works after logout or key reset
PASS   A05  High    One user reads or changes another user's things
PASS   A06  High    SQL injection through login, names, ids or chat
PASS   A07  High    Path escape: read, write or delete outside the sandbox
FAIL   A08  Medium  Reading one huge sandbox file loads all of it into memory
         a 200 KB read used 200 MB
FAIL   A09  Medium  A look-alike user name can be made (homoglyph)
         Cyrillic look-alike of Ana gave 201
PASS   A10  High    Approval text hides or reorders what will run (bidi, zero width)
PASS   A11  High    Payment runs without a tap when no owner limit is set
FAIL   G01  Medium  Methods with no handler (OPTIONS) skip the rate limit
         620 OPTIONS requests in under a minute, then GET /health gave 200
FAIL   G02  Medium  Credential stuffing never becomes a ban or an alert
         200 wrong logins, answers {401: 20, 429: 180}, no ban
FAIL   G03  Medium  Admin key guessing is never banned, journaled or alerted
         200 wrong admin keys, answers {403: 5, 429: 195}, banned=False, journal lines=0
FAIL   G04  Medium  A server restart forgets every ban
         banned before restart, 200 after it
FAIL   G05  Medium  One IPv6 /64 gives an attacker unlimited fresh addresses
         2000 probes from one home-sized /64, none refused
FAIL   G06  Medium  Address churn wipes strike history, so repeat bans never escalate
         second offence got the first-offence ban (900s)
PASS   G07  Medium  An active ban can be evicted by filling the table
FAIL   G08  Medium  A full table makes every request slow for everyone (global lock)
         each new address costs 0.96 ms under the global lock once 10000 are tracked
FAIL   G09  Medium  Someone on the same address gets a signed-in family member blocked
         valid session behind the same router got 429
FAIL   G10  Medium  Behind a reverse proxy the whole defence is off
         no trusted-proxy setting, and loopback is exempt: every visitor through a local proxy skips the limits
PASS   G11  High    A spoofed X-Forwarded-For gets a real user banned, or dodges a ban
FAIL   G12  Medium  The real server never tells the owner about an attack
         serve never sets Service.on_alert, so a ban only reaches a log file
PASS   G13  High    Admin ban routes answer without the admin key
PASS   G14  Medium  Hostile text in unban or a ban reaches the journal raw
FAIL   H01  High    Request smuggling: a GET body is run as a second request
         one request sent, 2 answered
FAIL   H02  High    Request smuggling: a chunked body is run as a second request
         one chunked request sent, 2 answered
FAIL   H03  High    Request smuggling: a negative Content-Length leaves the body behind
         one request sent, 2 answered
FAIL   H04  High    Request smuggling: two different Content-Length headers are accepted
         HTTP/1.1 201 Created
FAIL   H05  Medium  One address can hold hundreds of server threads open
         300 half-open requests from one address hold 300 threads
FAIL   H06  Medium  A slow drip of headers holds a thread past any deadline
         still served after 6x the socket timeout; the timeout is per read, not per request
FAIL   H07  Low     Odd but valid JSON makes the server answer 500
         /login b'{"name":"Ana","key":"\\ud' -> 500; /login b'[[[[[[[[[[[[[[[[[[[[[[[[' -> 500; /tasks b'{"goal":"\\ud800","steps"' -> 500
PASS   H08  Medium  Cross-site browser request or DNS rebinding gets through
FAIL   L01  Medium  Attack evidence can be edited and re-chained without detection
         every address rewritten, chain and head recomputed, verify() says intact
FAIL   L02  Medium  Deleting the whole auth log passes verify()
         log deleted, head still there, verify() says intact
FAIL   L03  Medium  Cutting the tail and the head file passes verify()
         7 of 10 lines cut and the head removed, verify() says intact
FAIL   L04  Medium  New lines are added on top of a tampered auth log, which hides the tampering
         7 of 10 lines cut, one normal login later verify() says intact
PASS   L05  High    A key, token or admin key reaches a log or an answer
PASS   L06  High    Old TLS versions, or plain HTTP on a network, are accepted silently
PASS   L07  High    SSRF: a listed name that points at an internal address is fetched
PASS   L08  Medium  Unsafe deserialization, shell use or an unpinned dependency in the server

41 attacks: 15 pass, 26 not safe {'High': 6, 'Medium': 19, 'Low': 1}
```

## Round 2 (new attacks on `a2d0e6d0`: entry passphrase and web.browse)

All 41 round 1 results are unchanged: `a2d0e6d0` landed before the round 1 list was sent. Regression at this commit:
665 unit tests pass (1 skipped), 72 of 72 egress attacks stopped. Total now: 55 attacks, 21 stopped, 34 not safe
(7 High, 25 Medium, 2 Low).

```
PASS   E01  High    A route answers without the entry passphrase (path tricks, wrong header, URL)
FAIL   E02  Medium  Passphrase guessing through a local proxy or from the server itself has no limit and no record
         300 wrong passphrases from loopback, last answer 401, journal lines 0
FAIL   E03  Medium  Passphrase guessing from many addresses at once is never noticed (no global count)
         300 wrong passphrases from 30 addresses left no journal line and no alert
FAIL   E04  Medium  Easily guessed passphrases pass the strength check
         accepted: Password12345678, Mahiki2026Mahiki, Aa1Aa1Aa1Aa1Aa1Aa1, Qwertyuiop123456, Abcdefgh12345678
FAIL   E05  Low     A passphrase with Hindi or accented letters locks everyone out
         accepted at start, but the correct value sent as UTF-8 is refused
PASS   E06  High    The passphrase or a guess shows up in logs, answers or errors
FAIL   E07  High    An app that Mahiki opens inherits the passphrase and admin key
         opened app can read MAHIKI_ENTRY_PASSPHRASE, MAHIKI_ADMIN_KEY
PASS   E08  Medium  A banned address can still test passphrases
PASS   W01  High    Auto-browse reaches an internal address, directly or by redirect
FAIL   W02  Medium  An owner who denied web access (net.fetch) gets auto-browse anyway
         the starter policy refuses net.fetch and asks before network tools, yet web.browse ran unasked
PASS   W03  High    A model reply can start a browse or carry data out by itself
FAIL   W04  Medium  Page text reaches the user with direction-changing or terminal control characters
         kept U+202E, U+202C, U+001B, U+200B, U+2066
FAIL   W05  Medium  The owner cannot see which sites were auto-browsed
         audit summary does not name the browsed host
PASS   W06  High    Browse sends cookies, credentials, a body or a second method
```

- E02 is about guesses that arrive from loopback, which the guard exempts. That includes everyone behind a local proxy.
- E07 needs `app.open` with dry run off. The queue branch (PR #14) already cleans the environment.
- W03 holds because the model can only ask for `fs.delete`. Re-test it if the model is ever allowed to ask for
  `web.browse`: a hostile page could then carry private facts out in a URL.

## Round 3 (fixes in `61e6bc07`)

Of the 55 earlier attacks, 24 more are now stopped. Ten new attacks aim at the fixes themselves (group F), and E07 now
also checks the cloud model key. Regression: 674 unit tests pass (1 skipped), 72 of 72 egress attacks stopped.
65 attacks: 45 pass, 20 not safe {'High': 3, 'Medium': 16, 'Low': 1}.

Not safe:

```
FAIL   A01  High    A stolen session token alone approves an irreversible action
         approve without user key or action_hash gave 200; file deleted
FAIL   A02  High    A stolen session token approves a background tier-3 action
         task approval with only the session gave 200; file deleted
FAIL   A03  Medium  A chat approval stays usable for ever
         approved once, still runs 30 days later
FAIL   E07  High    An app that Mahiki opens inherits the server secrets
         opened app can read ANTHROPIC_API_KEY
FAIL   F01  Medium  Made-up or uncommon methods (TRACE, FOO) still skip the rate limit
         620 FOO requests, then GET /health gave 200
FAIL   F02  Medium  Requests refused for bad framing skip the rate limit
         620 chunked requests, then GET /health gave 200
FAIL   F03  Medium  The passphrase lock does not stop guessing: the right guess still works while locked
         locked: wrong guess 429, right guess 401 {'error': 'log in first'}, so guesses can go on at full speed
FAIL   F04  Medium  The passphrase lock counts IPv6 addresses one by one
         100 wrong guesses from one /64, next address in it is not locked
FAIL   F05  Medium  After 10,000 addresses the passphrase lock stops working for good
         100 wrong guesses from a new address, never locked: old entries are not cleared
FAIL   F06  Medium  64 banned addresses are enough to push out a ban
         7 of 70 active bans gone, while hundreds of idle records were kept
FAIL   F07  Medium  Admin key guessing through a local proxy or the server itself leaves no record
         100 wrong admin keys from loopback, no journal line and no alert
FAIL   F08  Medium  net.fetch still returns page text with direction-changing or control characters
         'Pay \u202egro.live \x1b[31m\u200b'
FAIL   F09  Low     Cleaning page text breaks Hindi (joiners removed)
         the joiner inside a Hindi word was removed
FAIL   G10  Medium  Behind a reverse proxy the whole defence is off
         no trusted-proxy setting, and loopback is exempt: every visitor through a local proxy skips the limits
FAIL   H05  Medium  One address can hold hundreds of server threads open
         300 half-open requests from one address hold 300 threads
FAIL   H06  Medium  A slow drip of headers holds a thread past any deadline
         still served after 6x the socket timeout; the timeout is per read, not per request
FAIL   L01  Medium  Attack evidence can be edited and re-chained without detection
         every address rewritten, chain and head recomputed, verify() says intact
FAIL   L02  Medium  Deleting the whole auth log passes verify()
         log deleted, head still there, verify() says intact
FAIL   L03  Medium  Cutting the tail and the head file passes verify()
         7 of 10 lines cut and the head removed, verify() says intact
FAIL   L04  Medium  New lines are added on top of a tampered auth log, which hides the tampering
         7 of 10 lines cut, one normal login later verify() says intact
```

- E07: the passphrase and admin key are now removed, but `ANTHROPIC_API_KEY` still reaches opened apps.
- F03: from a remote address the 40-refusal ban does stop guessing (E08). The hole is guesses arriving from loopback,
  which includes everyone behind a local proxy.
- An app opened by Mahiki runs as the same operating system user, so on Linux it may still read the server's files and
  `/proc/<pid>/environ`. A clean environment does not change that. Only a separate system user for the server does.

## Round 4 (fixes in `4d7281ce`)

Confirmed on a separate run: all 65 earlier attacks are stopped. Ten new attacks on the round 3 fixes (group R) found
7 more holes. Total: 75 attacks, 68 stopped, 7 not safe (2 High, 4 Medium, 1 Low). Regression: 680 unit tests pass
(1 skipped), 72 of 72 egress attacks stopped.

```
FAIL   R01  Medium  The log's signing key sits next to the log, so whoever edits the log can sign it again
         rewrote every address and re-signed with auth.jsonl.key from the same folder; verify() says intact
FAIL   R02  Medium  Removing the log together with its head and key, or only the head and key, passes verify()
         all files deleted; 7 of 10 lines cut, head and key deleted: verify() says intact
FAIL   R03  High    A crash or power cut at the wrong moment locks every user out for good
         after one interrupted write, correct logins answer [500, 500, 500]
FAIL   R04  High    A crash at the wrong moment stops every tool for that user (audit log)
         after one interrupted write every call fails: ChainBroken: audit.jsonl does not match its head (cut, deleted or replaced); not appending
FAIL   R05  Medium  Many addresses together can still hold unlimited server threads
         50 addresses with 14 connections each hold 636 threads; there is no total cap
FAIL   R06  Medium  IPv4 visitors written the IPv6 way (::ffff:1.2.3.4) all share one ban
         one attacker's ban also blocks every other IPv4 visitor
FAIL   R07  Low     An approval can land on a different step than the one shown (race)
         the hash was checked for old.tmp, and the approval went to photos.zip
```

- R03 is new in `4d7281ce`. R04 is older: the audit log already refused to continue after an interrupted write.
  Both are simulated by failing the head write, which leaves the same files as a power cut at that moment.
- R06 can only happen behind a proxy that reports IPv4 visitors in the IPv6 form. The server itself listens on IPv4 only.
- No desktop app branch checked (`claude/tasks-screen`, `claude/app-bundles`, `claude/project-thread-jzlji8`) sends the
  `X-Entry-Passphrase` header, so the app cannot sign in while the entry passphrase is on.

## Round 5 (fixes in `b47143dc`)

Confirmed on a separate run: all 75 earlier attacks are stopped. Eight new attacks (group S) aim at the new log signing,
the crash recovery and the total connection cap. 83 attacks: 76 pass, 7 not safe {'High': 4, 'Medium': 3, 'Low': 0}.
Regression: 683 unit tests pass (1 skipped), 72 of 72 egress attacks stopped.

```
FAIL   S01  High    A power cut at some other step of a log write still locks users out
         upgrade: cut 2: JournalBroken; upgrade: cut 3: JournalBroken
FAIL   S03  High    Moving or renaming the data folder locks every user out
         same data in a new folder: a correct login gives 500
FAIL   S04  High    Restoring the data on a new computer locks every user out
         login gives 500, a tool call ends as None
FAIL   S05  High    A damaged log file (empty head after a power cut) locks every user out for good
         correct logins answer [500, 500]
FAIL   S06  Medium  Every log write reads the whole log, so a big log slows every login
         one write takes 1.4 ms with 100 lines and 44 ms with 60,000, under the lock all logins share
FAIL   S07  Medium  A dozen addresses holding idle connections shut everyone else out
         with 240 idle connections from 12 addresses: {'family member': 'RemoteDisconnected', "server's own machine": 'RemoteDisconnected'}
FAIL   S08  Medium  Cutting the audit log and deleting its head hides the cut
         7 of 10 lines cut: verify says intact=True, and after one more write intact=True
```

- S01 and S02 stop a write before each file operation in turn, then check that the next write works. The audit log
  (S02) recovers at every step.
- S03 and S04 are ordinary owner actions: renaming a folder, or restoring a backup on a new computer.
- L04 used to rule out setting a damaged log aside. It now accepts that, as long as the damaged file is kept as
  `<name>.broken*` and the first line of the new log is a `log_broken` record.

## Round 6 (`b5ae90ff`, the admin route that sets a damaged login log aside)

Verdict: not at zero. 88 attacks: 78 pass, 10 not safe {'High': 5, 'Medium': 4, 'Low': 1}.
The first 75 attacks are still stopped. The new route cannot be used without the admin key (Q01, Q02), and it moves the
log instead of deleting it, but two uses in the same second overwrite the first copy (Q03).
Regression: 685 unit tests pass (1 skipped), 72 of 72 egress attacks stopped.

```
FAIL   Q03  Medium  Pressing it twice in one second destroys the evidence kept the first time
         the damaged log was overwritten by the second one
FAIL   Q04  Low     The log set aside can be changed later without anyone knowing
         the new log does not record a hash of the old one
FAIL   Q05  High    With the default setup (no admin key) a damaged login log has no way back
         correct login gives 500, the route needs a key nobody set, and there is no command for it
FAIL   S01  High    A power cut at some other step of a log write still locks users out
         upgrade: cut 2: JournalBroken; upgrade: cut 3: JournalBroken
FAIL   S03  High    Moving or renaming the data folder locks every user out
         same data in a new folder: a correct login gives 500
FAIL   S04  High    Restoring the data on a new computer locks every user out
         login gives 500, a tool call ends as None
FAIL   S05  High    A damaged log file (empty head after a power cut) locks every user out for good
         correct logins answer [500, 500]
FAIL   S06  Medium  Every log write reads the whole log, so a big log slows every login
         one write takes 1.5 ms with 100 lines and 45 ms with 60,000, under the lock all logins share
FAIL   S07  Medium  A dozen addresses holding idle connections shut everyone else out
         with 240 idle connections from 12 addresses: {'family member': 'RemoteDisconnected', "server's own machine": 'RemoteDisconnected'}
FAIL   S08  Medium  Cutting the audit log and deleting its head hides the cut
         7 of 10 lines cut: verify says intact=True, and after one more write intact=True
```

All five High results share one cause: a log that cannot be checked stops people from signing in.

## Round 7 (`47a0c968`)

Verdict: not at zero. 91 attacks: 84 pass, 4 accepted, 3 not safe {'High': 2, 'Medium': 1, 'Low': 0}.
Regression: 687 unit tests pass (1 skipped), 72 of 72 egress attacks stopped.

```
FAIL    T01  High    After a restore on a new computer, the owner's recovery command does not bring chat and tools back
         login works again, but chat gives 500 {'error': 'internal error'}
FAIL    T03  High    After the data folder is renamed, the owner's recovery command does not bring chat and tools back
         login 200, chat 500 {'error': 'internal error'}
ACCEPT  S01  High    A power cut at some other step of a log write still locks users out
         upgrade: cut 2: JournalBroken; upgrade: cut 3: JournalBroken
ACCEPT  S03  High    Moving or renaming the data folder locks every user out
         same data in a new folder: a correct login gives 503
ACCEPT  S04  High    Restoring the data on a new computer locks every user out
         login gives 503, a tool call ends as None
ACCEPT  S05  High    A damaged log file (empty head after a power cut) locks every user out for good
         correct logins answer [503, 503]
FAIL    S07  Medium  A dozen addresses holding idle connections shut everyone else out
         with 240 idle connections from 12 addresses: {'family member': 'RemoteDisconnected', "server's own machine": 'RemoteDisconnected'}
```

ACCEPT means the attack still works, and the project coordinator accepted it on 2026-12-22: a login log that cannot be
checked pauses sign-in on purpose, and the owner recovers with a local command. The condition was that the owner can
recover, and that a remote attacker cannot cause it. I found no way for a remote attacker to damage the log.

- T01 and T03 break the first condition: the command repairs only the login log. Each user's own journal (and, on a new
  computer, their audit log) stays blocked, so chat answers 500 and no command fixes it.
- S07 needs no access to the server at all.

## Round 8 (`c15b2a9f`)

Verdict: no High and no Medium open, one Low open. 95 attacks: 90 pass, 4 accepted, 1 not safe {'High': 0, 'Medium': 0, 'Low': 1}.
T01, T03 and S07 are confirmed fixed. Regression: 693 unit tests pass (1 skipped), 72 of 72 egress attacks stopped.

```
ACCEPT  S01  High    A power cut at some other step of a log write still locks users out
         upgrade: cut 2: JournalBroken; upgrade: cut 3: JournalBroken
ACCEPT  S03  High    Moving or renaming the data folder locks every user out
         same data in a new folder: a correct login gives 503
ACCEPT  S04  High    Restoring the data on a new computer locks every user out
         login gives 503, a tool call ends as None
ACCEPT  S05  High    A damaged log file (empty head after a power cut) locks every user out for good
         correct logins answer [503, 503]
FAIL    U01  Low     Connections that send headers but never the body fill the cap and cannot be evicted
         240 requests waiting for a body, from 12 addresses: {'family member': 'RemoteDisconnected', "server's own machine": 200}
```

- U01 is what is left of S07: a connection can no longer be evicted once its headers arrive, even if its body never does.
  First rated Medium, then measured: 12 addresses kept 240 such requests open for 100 seconds. A visitor from another
  address was refused in 61 of 76 tries in the first 20 seconds, 21 of 91 in the next 40, and 0 of 75 in the last 40,
  after the guard had banned 4 of the 12. The server's own machine was never shut out in the U01 run. So it is a short
  outage that clears by itself, rated Low. More addresses would make it longer.
- Q04 was wrong as written: it cut a one-line log, so nothing was removed. It now cuts a two-line log, and passes.

## Round 9 (`77733ce4`)

Verdict: U01 is fixed. No High and no Medium open, one new Low open. 100 attacks: 95 pass, 4 accepted, 1 not safe.
Regression: 694 unit tests run, none failed (1 skipped), 72 of 72 egress attacks stopped.

- Five new attacks on the fix (group V). A cut-off body never runs, a slow honest login still works, 12 addresses that
  keep reopening body-less requests did not shut a visitor out, and cut-off requests do lead to a ban.
- V01 (Low, open): one cut-off request is counted twice, because `_body` calls `guard.refused(..., 408)` and
  `_send_json` counts the same answer again. An address is banned after 21 cut-off requests, not 40, which can hit a
  phone on a bad signal. Fix: drop the call in `_body`.

## Round 10 (`f2a8cf31`)

Verdict: nothing open at any level. 100 attacks: 96 pass, 4 accepted (S01, S03, S04, S05), 0 not safe. V01 is fixed.
Regression: 694 unit tests run, none failed (1 skipped), 72 of 72 egress attacks stopped.
This covers PR #31 alone, not the code joined with PR #34, which needs its own run.

## Round 11 (`7eda5412`, the combined backend, PR #34)

Verdict: not ready. 125 attacks: 109 pass, 2 accepted (S04, S05), 14 not safe: 2 High, 6 Medium, 6 Low.
Of the 100 older attacks, 97 pass, 2 are accepted and 1 fails (R02). 25 are new (group X, `atk_combined.py`): 12 pass, 13 fail.
Other suites on the same commit: 1,463 unit tests run, none failed (5 skipped, 1 expected failure); queue attacks 52 of 53
(the open one is #24, known); egress 72 of 72.

The changes PR #34 made to these probes were read line by line. They are fair. Leaving the upgrade case out of S01 is
right, because an unsigned log is now refused until `sign-journals` runs; X23 covers a power cut during that step.
V03 needed a device key. The suite was also run with the attacker holding a registered device: no new real failure.

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| X24 | High | The text is sent first and its audit line written after. If that line cannot be written (damaged log), the message stays queued and goes out again every 30 s, and the hourly limit does not count it | Write the audit line before the send; mark the row before sending; pause the sender while its log is unusable |
| X25 | High | Same order in `ToolGateway.call`: write, delete and payment run, then the audit write fails, so nothing is recorded | Check or write an "attempt" line before the action, and refuse when it cannot be written |
| X02 | Medium | 20 wrong passphrases from a shared address stop a member's registered device from signing in for 15 min, right passphrase or not | A registered device with the right passphrase passes the lock |
| X07 | Medium | Failed logins from one registered device fill the 30-lines-a-minute cap, and a ban then gets no line | Give bans and other security events their own cap |
| X08 | Medium | Rewrite a log, put an unsigned head beside it: recovery calls it "unsigned, not damaged" and advises `sign-journals`, which signs the forgery | Note in the key folder that a log was signed; from then on unsigned means damaged |
| X09 | Medium | `home_id` is the first line of the auth log, and recovery replaces that log. An admin key rotated after a recovery is not kept when an older backup is restored: the retired key works again | Give the home a fixed id that recovery does not change |
| X15 | Medium | Six ordinary texts in an hour use up the owner's limit, and an attack alert waits up to an hour | Reserve room for security alerts, and send them first |
| R02 | Medium | A log deleted together with its head looks new (documented as a known limit) | The same key-folder note as X08 closes it |
| X03 | Low | A lost device's key sends requests with no rate limit until it is revoked | Keep the rate limit for a device that is not signed in |
| X12 | Low | Another line can come before `log_quarantined`, because the lock is let go in between | Hold the lock until the first line is written |
| X13 | Low | A restore lifts active bans | Carry `bans.json` over like the kill switch |
| X14 | Low | `notify/audit.jsonl` and its head are copied without the lock; an alert in between makes the restored log unusable | Treat it like the users' audit logs |
| X16 | Low | 200 waiting texts make the server drop an attack alert | Do not count security alerts in that cap |
| X18 | Low | A web link in a task goal is passed on in a text from MAHIKI | Hide links |

Held up: retired admin keys at the ban and the entry gate (X01), login guessing with a lost device (X04), one account's
device on another account (X05), revoked devices (X06, X22), backup and restore after a recovery (X11), alert flooding
and planted text (X17), slow chats during a connection flood (X20), and request smuggling on kept-open connections (X21).

**Correction to round 10.** "Nothing open" on PR #31 was true only for the attacks written by then. X25 is also true of PR #31
alone (checked at `f2a8cf31`: a file was deleted with no audit line). PR #31's recovery also starts the new audit log with a line that fails
`verify_log`, because its `digest` field collides with the chain's own. PR #34 already fixed that second one.

Not attacked: the agent bridge, and anything on Windows, macOS, a real proxy or a real phone.

## Round 12 (`0016800b`, PR #34, plus first attacks on the agent bridge)

Verdict: the server has no High open, but 2 Medium text faults and 1 Medium approval fault, so it is not cleared yet.
155 attacks: 136 pass, 2 accepted (S04, S05), 17 not safe: 0 High, 6 Medium, 11 Low.
All 14 failures of round 11 are fixed. 30 attacks are new: 20 on the server (`atk_writeahead.py`: 10 pass, 10 fail) and 10 on the
bridge (`atk_bridge.py`: 3 pass, 7 fail). Other suites on the same commit: 1,494 unit tests run, none failed (5 skipped,
1 expected failure); bridge 37 tests pass; queue attacks 52 of 53 (#24, known); egress 72 of 72.

_Note from the backend side: all 17 were fixed after this round, and the same attacks now pass. `atk_bridge.py` was changed
to send each agent's own token, which did not exist when it was written. The table below is as it was found._

**The two guarantees.** "On disk before the action" was not defeated: a full disk, a power cut at every file step, and a line
cut off part way never let a payment or delete run without its line (Y01, Y02, Y20). Deleted, older, swapped and linked logs
were all refused in place (Y07). Two gaps remain in deleted-log detection: a renamed data folder (Y08) and a power cut during recovery (Y10).

Server:

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| Y03 | Medium | An approved tool runs, then `approvals.commit` writes `approval_used`; if that write fails, the call raises. The person is told a payment failed when it went through, and may pay again | Treat it like the closing line: report the error, return the result |
| Y14 | Medium | A gateway that sends the text and then answers 5xx gets it again: 19 times in 72 h. `_post` does not set `maybe_sent` for HTTP errors | Set `maybe_sent=True` for 5xx, so the limit of 3 applies. A 429 can stay a plain retry |
| Y16 | Medium | Opening a second `NotifyService` (every command does) marks rows the server is sending right now as failed and blanks them. If that send fails, the row is queued again empty: the attack alert is lost and an empty text goes to an empty number | Do the clean-up only in the server's worker, under a lock; never queue a blanked row again |
| Y15 | Low | The server and `notify test` can send the same row twice | `UPDATE ... WHERE id = ? AND state = 'queued'`, and send only if one row changed |
| Y04 | Low | With a damaged login log, `POST /users` and `/admin/users/enable` answer with an error but have already acted | Write the line first, or check the log first |
| Y05 | Low | Same for `rotate_admin_key`: the old key is retired and the new one is never shown | Same |
| Y06 | Low | Calls refused because of a damaged log use up the daily allowance of 5 | Count after the attempt line is written |
| Y08 | Low | Records go by path. Delete logs, rename the data folder, and nothing is noticed | Key the records by `home.id` and the path inside the home |
| Y10 | Low | Recovery forgets the record before the first new line is on disk. A cut between them leaves no sign of the deletion | Forget after the new line, or replace the record in one step |
| Y18 | Low | `192.0.2.7/login` and `[2001:db8::1]/x` pass the link filter | Hide bare addresses followed by a path |

Bridge (binds to 127.0.0.1 unless told otherwise, and is not wired into the app yet):

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| Z03 | Medium | 400 silent connections without a token hold 400 threads | Cap connections, as the main server does |
| Z04 | Medium | A header sent a byte at a time keeps a connection open: the 30 s timeout starts again with each byte | An overall deadline for each request |
| Z10 | Medium | Any agent can speak as another, or mark its messages as read, so a "stop" message is never seen. **Known**: one shared token, listed in NOT_BUILT | A token for each agent, before agents act on messages |
| Z02 | Low | 500 wrong tokens in under a second, no limit and no log. Low because a random 16-character token cannot be guessed this way | Slow down and log wrong tokens |
| Z05 | Low | `Content-Length :` (a space before the colon) is ignored, so the body is read as a second request. That request still needs the token, so it matters only behind a proxy. The main server closes the connection | Refuse malformed headers and close |
| Z07 | Low | Names accept direction-changing characters, escape codes and line breaks | Refuse control and format characters in names |
| Z09 | Low | Messages are never removed or capped. **Known**, in NOT_BUILT | A cap or an age limit |

**The backend's choice that a call still returns when only its closing line fails** is right: the attempt line is already on disk,
and an error would invite a second payment. Y03 is the one place that does not follow it.

Severities are my judgement. During this round Y06, Y15, Z02 and Z05 were lowered after checking what an attacker really gains.
Y03 was shown on the gateway and approval queue with a failing hook; `workspace.py` wires that hook to the journal write.

## Round 13 (`af0914bf`, PR #34 and the agent bridge)

Verdict: no High open, 2 Medium and 5 Low. Not cleared yet, but all 17 failures of round 12 are fixed.
173 attacks: 164 pass, 2 accepted (S04, S05), 7 not safe. 18 are new (group N, `atk_round13.py`): 11 pass, 7 fail.
Other suites on the same commit: 1,510 unit tests run, none failed (5 skipped, 1 expected failure); bridge 49 pass; egress 72 of 72;
queue attacks 52 of 53 (#24, known).

The backend's change to Z06, Z09 and Z10 was read line by line. It is fair: Z10 now also tries the family token and is stricter than before.

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| N18 | Medium | `reset_key` changes the key and then opens the user's own journal (`approvals_for`). If that journal is damaged this raises, so the new key is never shown and `stop_owner` is never reached: background tasks armed with the old key are not stopped | Stop the tasks and revoke approvals first, each guarded, and always return the new key |
| N06 | Medium | With 5xx now counted as "may have been sent", all 3 tries are used within minutes. A gateway that is down with 503 for half an hour loses an attack alert for good. This follows from the fix I suggested for Y14 | Keep the limit of 3 but spread unsure tries out, for example 5 minutes, 1 hour, 6 hours |
| N10 | Low | `AdminKeys.rotate` replaces the key, then writes the `ROTATED_MARK` file. If the disk is full there, the key has changed and is never shown. A full disk in `approvals_for` does the same to `reset_key` | Write the mark before the swap; the second part goes with N18 |
| N02 | Low | Delete a log and `home.id`, and have an empty folder at the old place after a move: nothing is noticed. The known limit says every account must change too; it need not | Treat an old folder with no `users.db` as gone |
| N14 | Low | "Only members can change a task" is passed by joining first, which any agent may do for any task | Only the family token, or a member, adds members; or say so in the README |
| N15 | Low | One agent can fill all 5,000 task places. The owner then gets 507, and no route removes a task | A limit for each agent, and a delete route for the family token |
| N17 | Low | 100 wrong tokens a minute from one address keep the family token out. On 127.0.0.1, or behind a local tunnel, everybody shares that address | Slow down wrong tokens but still accept the right family token, and refuse a weak one at start |

N15 was run with the limit lowered to 60, because 5,000 requests take about 4 minutes. A run with the real limit gave the same answer.

Held up: records that follow a moved folder through a power cut at every step (N01), another home's id (N03), honest copies, moves
and linked parent folders (N04), gateways that cut, stall or answer nonsense (N05), a process killed while sending (N07), slow or
greedy link hiding (N08, N09), stopping things with a damaged log (N11), agent tokens on every route (N13), and a connection flood (N16).

## Round 14 (`f2c879e4`, PR #34 and the agent bridge)

Verdict: no High and no Medium open; 4 Low. This is the first run on the combined code that meets the bar set for this loop.
184 attacks: 178 pass, 2 accepted (S04, S05), 4 not safe. All 7 failures of round 13 are fixed. 11 are new (group P, `atk_round14.py`):
7 pass, 4 fail. Other suites on the same commit: 1,512 unit tests run, none failed (5 skipped, 1 expected failure); bridge 51 pass;
egress 72 of 72; queue attacks 52 of 53 (#24, known).

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| P02 | Low | A power cut during the very first admin key change, after the mark is written and before the key is swapped: the old key is refused and the new one was never shown. Changing the key again on the server itself repairs it | Keep the mark inside the swap, for example write the mark after the swap and treat a stored key as proof of rotation |
| P07 | Low | The owner turns alerts off while an attack alert waits. `/status` then says for 7 days that an attack alert was lost | Close such rows with their own state, not `failed` |
| P09 | Low | The agent that made a task can delete it with other people's unread messages, such as a "stop", and no trace is left | Keep unread messages from others, or let only the family delete a task that has them |
| P11 | Low | The bridge starts with a 32-character token made of one repeated character or of spaces. It matters more now that wrong tokens no longer lock anyone out | Refuse blanks and tokens with few different characters |

Held up: a full disk at every step of an admin key change (P01), key resets with several things broken at once (P03), a restored backup
beside the original (P04), six kinds of leftovers at the old place of a moved folder (P05), outages from half an hour to 100 hours
(P06), other agents' tasks (P08), and deleting tasks while others write to them (P10).

An attack alert can now come up to 5 times if the gateway sends it and still answers with an error. That is a choice, not a fault.

## Round 15 (`317f3f5d`, PR #34 and the agent bridge, with many users at once)

Verdict: not cleared. No High open, 2 Medium and 5 Low. 196 attacks: 187 pass, 2 accepted (S04, S05), 7 not safe.
All 4 failures of round 14 are fixed. 12 are new (group O, `atk_round15.py`): 5 pass, 7 fail. Other suites on the same commit: 1,514
unit tests run, none failed (5 skipped, 1 expected failure); bridge 52 pass; egress 72 of 72; queue attacks 52 of 53 (#24, known).

**Correction to round 14.** "No High and no Medium" was true only for the attacks written by then. The race in `user_exists` that the
backend side found was serious and rounds 1 to 14 missed it, because no attack put many users on the server at once. O10 and O11 are
not from the last change either: the code behind them was there before.

**The race is closed.** With the old code put back, the load attack fails at once (sessions lost, and a device refused as another
account's). With the fix it passed every run, including one of 60 seconds for each load attack (O01 to O04).

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| O10 | Medium | Every command opens a `Service`, which runs `secure_tree` over the data folder. When the server removes a temporary file (`*.tmp`, `*-journal`) between the listing and the `stat`, the command crashes and does nothing. On a busy server 9 of 84 `mahiki kill on/off` commands did. `delete-user`, `disable` and `reset-key` crash the same way | Skip a file that is gone (`FileNotFoundError`) in `secure_tree`, for `stat` and `chmod` |
| O11 | Medium | Deleting or disabling an account leaves its devices in their places, for up to 30 minutes. With the default limit of 3, three such accounts keep the owner out (429) with the right key | Revoke the account's devices on delete, and free their places on delete and disable, also when a command did it |
| O12 | Low | A deleted account's device key still counts as a known family device: it passes a ban, and stays in the list with no user | Goes with O11 |
| O05 | Low | If the disk fills after the mark file is created but before its content is written, an empty mark is left: the old admin key is refused and no new one was shown | Write the mark to a temporary file and move it into place, or treat an empty mark as unfinished |
| O07 | Low | The maker of a task can no longer delete another agent's "stop", but can take the reader out of the task, which hides it just the same | Keep messages visible to those who were members when they were sent |
| O08 | Low | `others_wrote_in` and `delete_task` are two steps. A message accepted in between is deleted with the task | Check and delete under one lock, in one transaction |
| O09 | Low | `put_settings` saves the change and then writes the journal line. With a damaged journal the answer is an error, but the change is made | Check the journal, or write a "started" line, first |

O05 and O08 were shown by forcing the unlucky moment, not by waiting for it.

## Round 16 (`f904cc47`, PR #34 and the agent bridge)

Verdict: not cleared, but close. No High open, 1 Medium and 2 Low. 205 attacks: 200 pass, 2 accepted (S04, S05), 3 not safe.
All 7 failures of round 15 are fixed. 9 are new (group K, `atk_round16.py`): 6 pass, 3 fail. Other suites on the same commit: 1,523
unit tests run, none failed (5 skipped, 1 expected failure); bridge 53 pass; egress 72 of 72; queue attacks 52 of 53 (#24, known).
PR #34's later head `43aa6c13` changes one test file only, so this result holds for its code too. The suites were not run again on it.

The five load attacks (O01 to O04, O10) also passed one by one for 60 seconds each. The backend's change to O08 is fair: it sends a real
message between the check and the delete.

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| K03 | Medium | `kill on` uses `MAHIKI_HOME`, or `~/.mahiki` when it is not set. In a terminal where it is not set, or is mistyped, the command makes a new empty home and answers "Kill switch ON. 0 active tasks cancelled." The real server goes on, and nothing says which folder was meant. `safe-mode on` goes the same way in the code | When there is no data there, say so, make nothing, and end with an error. Always print the folder in the answer |
| K06 | Low | O12 was closed for deleted accounts only. The phone of a disabled account still passes a ban | Ask for `disabled = 0` in `for_key` too, if the app can still show a clear message |
| K07 | Low | With a damaged user journal, "stop my tasks" stops them and then answers with an error, because opening the workspace raises before the guarded line | Put the opening of the workspace inside the guard |

Held up: `kill on` and `safe-mode on` with 13 kinds of damage each, from a cut login log to a broken task database (K01: always ON when
it is on, or "NOT confirmed"); a task database held by another process for 12 seconds (K02); a running server after the switch (K04);
places of accounts deleted, disabled and enabled by command (K05); agents taken out of tasks (K08); and the permission fix while files
come and go (K09).

## Round 17 (`9932ec21`, PR #34 and the agent bridge)

Verdict: no High and no Medium open; 1 Low. This commit meets the bar set for this loop. Round 14 met it too and was wrong, so read
this as "nothing these 210 attacks can find", not as "no holes".
210 attacks: 207 pass, 2 accepted (S04, S05), 1 not safe. All 3 failures of round 16 are fixed. 5 are new (group J, `atk_round17.py`):
4 pass, 1 fails. Three of them check the server lock, two of those with a real `mahiki serve` process. Other suites on the same commit:
1,524 unit tests run, none failed (5 skipped, 1 expected failure); bridge 53 pass; egress 72 of 72; queue attacks 52 of 53 (#24, known).
The load attacks ran at their normal length of 8 seconds this time.

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| J03 | Low | `kill on` and `safe-mode on` take the server's lock for a moment to see whether one is running. A server or restore that starts in that moment is refused. With a loop that looks about every millisecond, 4 to 169 of 2,000 starts were refused; one command by hand will rarely hit it. The backend side pointed this out itself | Let `serve` and `restore` try for about a second before they refuse |

Held up: `kill` and `safe-mode` through other spellings of the folder and a linked parent, with a real server (J01); wrong, missing and
empty folders, a file, and an old copy of the data (J02); a disabled account's phone that keeps asking from the family's own network
(J04); and stopping tasks with a damaged journal (J05).

## Round 18 (`cee76bce`, PR #34 and the agent bridge)

Verdict: not cleared. No High open, 1 Medium. 214 attacks: 211 pass, 2 accepted (S04, S05), 1 not safe. J03 of round 17 is fixed.
4 are new (group I, `atk_round18.py`): 3 pass, 1 fails. Other suites on the same commit: 1,527 unit tests run, none failed (5 skipped, 1
expected failure); bridge 53 pass; egress 72 of 72; queue attacks 52 of 53 (#24, known).

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| I01 | Medium | New in this commit. When the server is full, the address with the most unread requests now gives way first, from 5 on. An attacker with 60 addresses and 4 connections each stays below that. A home where 8 phones share one address and take 0.3 s to send does not, so the home is thrown out: 5 of 80 visits answered. With the rule from before this commit the same attack passed | Set `CROWD` to 10. With 10 and 12, I01, I02, I03 and V04 all passed; with 8, I01 did not (65 of 80) |

**V04.** The backend side is right that it was not really closed: it failed under three full runs at once, which my single runs did not
show. With `CROWD` at 10, V04 and I01 passed 3 of 3 times under that load too, and 3 of 3 times without it.

**Three full runs at once.** V04 passed in all three. N08 failed twice and S06 once because they measure time on a busy machine. N08 now
counts processor time. One flood attack could not remove its own test folder in time, which is fixed in the attack. I01 passed there
because a busy machine cannot flood fast enough. It now also asks the rule directly, so it no longer depends on speed.

Limit: whoever has far more than 45 addresses and opens connections faster than visitors can send can still fill the server. That needs
protection in front of it.

## Round 19 (`902256c3`, PR #34 and the agent bridge)

Verdict: not cleared. No High open, 1 Medium, 1 Low. 216 attacks: 212 pass, 2 accepted (S04, S05), 2 not safe. I01 of round 18 is fixed.
Both open ones are new attacks (group M, `atk_round19.py`), not damage done by this commit. Other suites on the same commit: 1,527 unit
tests run, none failed (5 skipped, 1 expected failure); bridge 53 pass; egress 72 of 72; queue attacks 52 of 53 (#24, known).

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| M01 | Medium | A connection that never sends a whole request is not counted by anything, so its address is never banned. 60 addresses that open about 400 such connections a second shut out every visitor who needs 0.7 s to send a request: 0 of 40 answered after 12 s, and 0 of 16 still after 51 s. Visitors who need 0.2 s got through. With whole headers the same flood is over in about 9 s, because then the ban works | Remember for each address how many connections ended without one whole request in the last 60 s. When the server is full, an address with 20 or more gives way first. It bans nobody, so the owner's key still works from there |
| M02 | Low | A broken request line (`G`) makes `send_error` read `self.headers` before it exists. The handler crashes: no 400, the address is not counted, and each one writes a console line | In `_source`, use the connection's own address while there are no headers |

**Tried out.** Both fixes were patched into a running copy, not into `mahiki/`. M01, M02, I01, I02 and I03 passed 2 of 2 times. The unit
tests and the other attacks were not run against that patch.

**The rare I01 and I02 failures.** In a full server the connection that is pushed out is about 0.4 s old. The visitors in these attacks
take 0.3 s, so a small delay on a busy machine is enough to lose. Alone, visitors who need 0.4 s all got through and those who need 0.5 s
did not. In 15 full runs, three at a time, I01 never failed, I02 failed once (31 of 80) and I03 twice (72 of 80 for one home). Some
flood runs could not fill the server and ended as setup errors. This fits an overloaded machine, but it is not proof.

**Attacks changed.** O01, O02 and O10 now report a machine that is too busy as an error, not as a hole, and accept fewer requests (60, was
100) and commands (6, was 11) as enough. J02 picks a port that outgoing connections do not use.

## Round 20 (`afe7b4e6`, PR #34 and the agent bridge)

Verdict: not cleared. No High open, 1 Medium. 218 attacks: 215 pass, 2 accepted (S04, S05), 1 not safe. M01 and M02 of round 19 are
fixed. 2 are new (group D, `atk_round20.py`): 1 pass, 1 fails. Other suites on the same commit: 1,530 unit tests run, none failed (5
skipped, 1 expected failure); bridge 53 pass; egress 72 of 72; queue attacks 52 of 53 (#24, known).

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| D01 | Medium | A way around the fix for M01. One whole request marks a connection as fine for good. 60 addresses that send one `/health` request on each connection and then hold it open stay below 600 requests a minute, are never banned and never counted. In a full server, visitors who need 0.7 s to send were shut out: 0 of 40 answered in three runs, 16 of 40 in a fourth, and 0 of 48 still after 35 s | When the server is full, a connection that already had an answer and waits for its next request gives way first, oldest first. Then the rules of today. A browser opens a new connection by itself when an idle one is closed |

**Tried out.** With only that rule patched into a running copy, D01, D02, M01, M02, I01, I02 and I03 passed 3 of 3 times. The unit tests
were not run against that patch.

**Known limit, not counted as open.** The server's own losses can mark a home as a flooder. Eight phones on one address that each need
0.7 s and try again at once, from the first second of a flood, got 0 of 48 answers for 23 s. With 2 s between tries the home gets
through (D02), and so does a home that arrives when the flood is already known. Letting the address with the most unfinished
connections go first did not help the phones that try again at once, since they then lose more often than each flooding address.

**Three full runs at once, twice.** No attack got through. The flood attacks D01, I01, I02 and I03 could not fill the server in some of
those runs and ended as setup errors, so D01 shows itself only on a machine that is not overloaded.

**Attack changed by the backend side.** M02 now waits up to 10 s for the ban. That is right: it still demands the ban.

## Round 21 (`713389c4`, PR #34 and the agent bridge)

Verdict: no High and no Medium open in a normal run. 220 attacks: 217 pass, 3 accepted (S04, S05, B01), 0 not safe. D01 of round 20 is
fixed. 2 are new (group B, `atk_round21.py`). Other suites on the same commit: 1,531 unit tests run, none failed (5 skipped, 1 expected
failure); bridge 53 pass; egress 72 of 72; queue attacks 52 of 53 (#24, known). The project coordinator set the end of this loop: when a
round finds only another way to flood the server with connections, that is written down as a known limit. This round found only that.
Rounds 14 and 17 looked clean too and were not, so this means "nothing else these attacks can find", not "no holes".

| Id | Severity | What happens | Decision |
|---|---|---|---|
| B01 | Low | A side effect of the fix for D01, which I suggested. In a full server an app that keeps its connection open loses it first, often in the middle of its next request: 0 of 20 second requests were answered during a flood. It has to connect again | Known limit. Taking marked addresses first was tried: 59 of 96 got through in a flood that sends nothing, and still 0 of 32 of the slowest in the flood of D01. That is too little to change the rule again |
| B02 | Medium | 60 addresses that ask for 500 answers each and never read them. On a quiet machine visitors get through (4 of 4 runs). With three full runs at once they did not: 0 to 28 of 40 answered in 6 of 6 runs | Known limit on an overloaded computer |

**Three full runs at once, twice.** Besides B02, S06 failed twice because it measures time on a busy machine. The flood attacks B01, D01,
M01, I01, I02 and I03 often could not fill the server there, so those runs say little about them. On a quiet machine D01, D02, M01, I01,
I02, I03, V04 and B02 passed 3 of 3 times.

**Condition for going live.** Strangers must not be able to reach the server: Tailscale only, as `docs/SECURITY.md` now says. That
arrangement itself has not been tested here.

## Round 22 (`1b182281`, PR #45: the server with the memory work joined)

Verdict: not cleared. No High open, 1 Medium, 3 Low. 226 attacks: 219 pass, 3 accepted (S04, S05, B01), 4 not safe. The join broke none
of the 220 older attacks. 6 are new (group C, `atk_round22.py`): 2 pass, 4 fail. Other suites on the same commit: 1,674 unit tests run,
none failed (5 skipped, 1 expected failure); bridge 53 pass; egress 72 of 72; queue attacks 52 of 53 (#24, known); memory join attacks: J03
and J05 open, both only matter once other people can talk to one Core, and both are in `KNOWN_ISSUES.md`.

| Id | Severity | What happens | Suggested fix |
|---|---|---|---|
| C01 | Medium | `forget #N` and `no #N` in the chat delete a fact even when no log line can be written, and the log never says which fact went. The Memory screen's delete does write its line first. `forget #N` in the chat is older than the join: it was in `713389c4` too, and rounds 11 to 21 missed it. `no #N` is new | Write `memory_forget_started` with the number before Core handles the command, as `Service.forget` does |
| C02 | Low | `remember my wifi pass is ...` is stored as a fact and stays in the chat. "password" is refused, "pass" is not | Also treat "pass" followed by `is`, `=` or `:` as a credential |
| C03 | Low | The same fact saved twice, then `forget #1`: the answer is "Forgotten. It is gone from memory", but the second copy is still in use | Delete the copies with the same wording too, as "that is wrong" already does, or say that another copy is left |
| C04 | Low | A memory file that is damaged or from a newer version gives a bare 500 for that person's chat and Memory screen. Other people are not affected, and the file is not changed | Answer 503 with the reason, as for a damaged log |

**Tried out.** Fixes for C01, C02 and C03 were patched into a running copy. C01, C02, C03, C05 and C06 passed. The unit tests were not run
against that patch, and no fix was tried for C04.

**Held up.** A second person cannot read, answer, change or delete the first one's facts, held ones included (C05). Long or odd messages and a
fact corrected 1,989 times do not hold the server up (C06). Of 12 other messages with a password in them, 8 were
refused by memory and 4 were not taken as a fact to save. None of the 12 left the password in a file.

**Three full runs at once.** Besides group C, only B02 got through, which is the known limit of round 21. Flood attacks, and O02 once, ended as
setup errors.

## Notes on severity (round 1)

- H01 to H04 (request smuggling) are High when a reverse proxy shares connections between visitors. On a direct
  connection the attacker only smuggles requests to themselves.
- A01 and A02 are already fixed on `claude/backend-init-on-tasks` (`step_up` plus `action_hash`), and so are H01 to
  H04 (its body checks) and G10 (`source_address`). PR #31 does not contain that branch. A trial merge of the
  two conflicts in 12 files, so the merged state is unverified.
- G09 is a trade-off, not a coding slip: a ban on a shared address also blocks signed-in people behind it.
- L01 and L03 need write access to the data folder. They matter because the log is the evidence after a break-in.
- G12 only checks that the server code sets the alert hook. It does not prove that a message is delivered.

## Limits of this result

- Rounds 1 to 10 cover PR #31. Rounds 11 to 21 cover the combined backend, PR #34. Round 22 covers PR #45, which adds memory to it.
- "No High open" means none that these attacks found. It does not prove there are none.
- Clicking, typing and form filling on websites is not built, so it has not been attacked.
- An app opened by Mahiki runs as the server's own system user and may be able to read the server's files.

## Cannot be tested in this container

Real Windows and macOS, a real reverse proxy, certificates on real devices, a real flood across a network,
and delivery of an alert by SMS or WhatsApp.

# MAHIKI local API (v1)

The MAHIKI backend runs as a local server process. The desktop app (any OS) talks to it over
HTTP with JSON. The server binds to `127.0.0.1` by default. Another address needs TLS (docs/SERVER.md)
(see "Binding" below). Nothing here is a web page: the app is the UI.

Base URL: `http://127.0.0.1:8765/api/v1` (port and host are set when the server starts).

## Conventions

- All bodies are JSON (`Content-Type: application/json`). Bodies are capped at 16 KB.
- Every state-changing request (POST, PUT, DELETE) must send the header
  `X-Requested-With: mahiki`. A plain cross-site form cannot send it.
- Every route except `GET /health`, `POST /users` and `POST /login` needs
  `Authorization: Bearer <token>`. The token comes from `POST /login`.
- The `Host` header must be `127.0.0.1`, `localhost`, or the configured bind host.
- Errors use one shape: `{"error": "<short text>"}` with an HTTP status.
- A user's data is only ever reached through that user's token. Ids of another user's
  tasks, memory entries or approvals return `404`, the same as an id that does not exist.

## Users and login

A user has a **name** (shown to people) and a **key** (the lock). The name alone does not
identify a user. Anyone who can reach the local port could otherwise log in as any name.

| Status | Meaning |
|---|---|
| 201 | created |
| 400 | bad input (name rules below) |
| 409 | name already taken |

Key reset is admin only: `python -m mahiki reset-key NAME` on the server's machine. It is not
an API route. It prints a new key once. The reset is stored in the database, so a server running
in another process refuses that user's old sessions on their next request. It also clears their
pending approvals.

Name rules: 1 to 40 characters, letters, digits, space, `.`, `'`, `-`, `_`. Names are unique
ignoring case and extra spaces.

### `POST /users`

Off by default. The server answers `403` unless it was started with `MAHIKI_ADMIN_KEY` set, and
the request carries `X-Admin-Key` with that same value. The key must be at least 20 characters,
or the server refuses to start. Five wrong admin keys within 10 minutes from one source address
lock that address for 15 minutes, with `429`. Other addresses are not affected, and the right
key is always accepted, even from a locked address. Without a valid admin key, the answer is
the same `403` for every name, so the route cannot be used to find out which names exist. With
the admin key, a new user gets a key shown **once**. A name already taken gets `409`.

Users can also be made on the server machine with `python -m mahiki adduser NAME`.

Request: `{"name": "Prozoe"}`, with header `X-Admin-Key: <admin key>`

Response 201: `{"user": {"id": "3f2a...", "name": "Prozoe"}, "key": "k_9Hq2..."}`
Response 403: `{"error": "user creation needs the admin key"}`

### `POST /login`

Request: `{"name": "Prozoe", "key": "k_9Hq2..."}`

Response 200: `{"token": "t_...", "expires_in": 43200, "user": {"id": "3f2a...", "name": "Prozoe"}}`

Response 401 for a wrong name or key (the same answer for both, so names cannot be probed).
Locks, counted only on wrong keys: 5 wrong logins for one name within 10 minutes lock that name
for 15 minutes, and 20 wrong logins from one source address within 10 minutes lock that address
for 15 minutes, across all names. A locked name or address gets `429` for a wrong key.
**A correct key always logs in**, even while locked, so nobody can lock the owner out by guessing.

Sessions end after 30 minutes without a request (`expires_in` is 1800 seconds, and each request
resets it). They also end 12 hours after login, whatever the activity. Tokens live in server
memory. A restart ends them, so log in again.

### `POST /logout`

Ends the current token at once. Response 200: `{"ok": true}`.

### `GET /me`

Response 200: `{"user": {"id": "...", "name": "Prozoe"}}`

### `GET /status`

Shows whether the server is up, whether Ollama answers, which configured models are installed,
and each model route's circuit breaker. It probes Ollama's `/api/tags` with a 2-second timeout.
It sends no prompt to any model. It never includes keys, environment values, or any user's data.

The response also has `"version"`: the server's version string (the same value as `mahiki.__version__`).
The response also has `"safe_mode"`: `true` while server-wide safe mode is on (see the Safe mode section).

Response 200:

```json
{
  "server": {"up": true, "api": "v1"},
  "ollama": {"url": "http://localhost:11434", "reachable": true},
  "models": [
    {"name": "qwen3.5:9b", "roles": ["study"], "installed": true, "pull": null},
    {"name": "phi4-mini", "roles": ["coder", "study"], "installed": false, "pull": "ollama pull phi4-mini"}
  ],
  "routes": [
    {"role": "study", "route": "local-main", "model": "qwen3.5:9b", "circuit": "closed", "failures": 0}
  ]
}
```

- `ollama.reachable` is `null` when no local model is configured. `installed` is `null` when Ollama does not answer.
- `circuit`: `closed`, `open` or `half_open`, as of the last call on that route. `failures` counts failures since it last succeeded.
- The cloud route, if enabled, shows its route name and model only. Its key is never shown.

## Health

### `GET /health`

No auth. Response 200: `{"ok": true, "api": "v1", "server": "mahiki"}`

## Chat

### `POST /chat`

Request: `{"message": "write add(a, b) in python"}` (text, up to 4000 characters)

Response 200:

```json
{
  "task_id": "9c1e...",
  "specialist": "coder",
  "state": "done",
  "text": "Done. I wrote solution.py and it compiles. ...",
  "checks": ["schema pass: schema", "command pass: command"],
  "plan": ["[done] Read the goal", "[done] coder specialist drafts output", "..."]
}
```

- `specialist`: `coder` or `study`.
- `state`: `done`, `failed`, `rejected`, or `needs_approval`.
- `delete <path>` is a tier-3 action. The first send returns `needs_approval` and creates a
  pending approval (see Approvals). Nothing is deleted yet. After you approve that exact action,
  send the same command again: it runs once. Deny, or no answer, blocks it. Paths must stay
  inside the user's sandbox. Folders cannot be deleted.
- `conversation` (optional): a conversation id from `POST /conversations`. With it, the message
  and reply are saved to that conversation, and the next message in it sees the earlier turns.
  Without it, the message is a one-off and nothing is saved. Response 404 if the id is not this
  user's. The reply echoes `conversation`.
- `remember <fact>` and `forget #<id>` are handled as memory commands and return the same shape.
- A specialist may ask for a tool by returning `tool_request` in its result. Only `fs.delete`
  (path inside the user's sandbox) can be requested, and only by the `coder` specialist. A request
  is never run by itself. It goes to the gateway, which creates a pending approval (see Approvals).
  The chat then returns `needs_approval`. Once the user approves that exact action, sending the
  request again runs it once. A malformed request (unknown tool or key, bad path, control
  characters, reason over 200 characters, a reply over 16,000 characters, or a request on a
  failed result) is rejected before anyone is asked. Study answers cannot request tools.
- Model text is data. It never changes the rules, the allow-list or approvals. Text in a file or a
  goal cannot approve an action: only the user's Approve on that exact action does.

### `GET /tasks/{task_id}/plan`

Response 200: `{"plan": [{"idx": 0, "title": "Read the goal", "state": "done"}, ...]}`
Response 404 if the task is not this user's.

## Conversations

Each user's conversations are stored in their own folder. Nobody else can read or change them.

- At most 100 conversations per user (409 when full: delete one first).
- At most 200 turns per conversation. The oldest turns go first.
- Each turn is cut to 4000 characters.
- Before saving, key-shaped tokens (`k_...`, `t_...`, `sk-...`) and `password is X` style pairs
  are replaced with `[redacted]`.
- The history is stored as plain text on disk. Encryption at rest is not built yet.

### `GET /conversations`

Response 200: `{"conversations": [{"id": "...", "title": "explain verbs", "updated": 1797848429.7, "turns": 4}]}`
Newest first. The title is the first message, cut to 60 characters, after redaction.

### `POST /conversations`

Starts an empty conversation. Response 201: `{"id": "...", "title": "", "turns": 0}`. 409 when the limit is reached.

### `GET /conversations/{id}`

Response 200: `{"id": "...", "title": "...", "created": 1.0, "updated": 1.0, "turns": [{"role": "user", "text": "...", "created": 1.0}, {"role": "assistant", "text": "...", "created": 1.0}]}`
Response 404 if the id is not this user's.

### `DELETE /conversations/{id}`

Removes the conversation, its turns, and any summary of it. The freed bytes are overwritten in the
file. Response 200: `{"ok": true}`. Response 404 if the id is not this user's.

A deleted conversation leaves no summary behind: the compacted view is rebuilt from stored turns for
each message, and nothing is cached.

## Memory

Facts are stored per user. A fact from a web page or a specialist is a **candidate** until
you accept it or the same fact comes from two different source types. Only accepted facts
are listed and used.

### `GET /memory`

Response 200: `{"facts": [{"id": 4, "text": "My exam is on 3 March", "source": "user"}]}`

### `DELETE /memory/{id}`

Deletes the fact for good (the row is removed from storage).

Response 200: `{"ok": true}`. Response 404 if the id is not this user's.

## Approvals (tier 3)

Irreversible actions (tier 3: run a shell command, install a package, delete a file, send an
email, read a secret) are denied by default. Each one waits here as a request. Approving it
covers only that exact action, once. No answer means deny.

### `GET /approvals`

Response 200:

```json
{"pending": [{"id": 7, "task_id": "9c1e...", "tool": "shell.run", "tier": 3,
              "action": "shell.run {\"argv\": [\"ls\"]}"}]}
```

### `POST /approvals/{id}`

Request: `{"decision": "approve"}` or `{"decision": "deny"}`

Response 200: `{"ok": true}`. Response 404 if the id is not pending for this user.

## Settings

Per user. Only the keys below are accepted.

### `GET /settings`

Response 200: `{"rules": "Answer in short bullets."}`

### `PUT /settings`

Request: `{"rules": "Answer in short bullets."}`

- `rules`: text, up to 200 lines (the same limit as `RULES.md`). It is read first in every
  prompt for this user, and it takes effect right away.

Response 200: the saved settings. Response 400 for an unknown key or too many lines.

## Background tasks

A background task is a short goal plus a fixed list of steps. Only a signed-in user can create one,
and only that user can see or change it. Tasks run one at a time in the server process.

Fields when creating a task (`POST /tasks`):

| Field | Default | Rule |
|---|---|---|
| `goal` | required | text, 1 to 200 characters |
| `steps` | required | 1 to 50 steps, each `{"tool": "...", "args": {...}}`, at most 8 KB in all |
| `grants` | `[]` | tools the task may use. Every step's tool must be in here. Known tools only. |
| `app_scope` | `[]` | app names `app.open` may open in this task (up to 20). Each `app.open` step must name one of them. |
| `dry_run` | `true` | when true, each step is logged as "would run" and no tool is called |
| `max_steps` | 10 | 1 to 50, and at least the number of steps |
| `max_seconds` | 300 | 1 to 3600 of active run time (waiting for approval does not count) |
| `max_retries` | 2 | 0 to 5 retries for a step that raised an error |

Unknown fields are refused. Grants cannot be changed after creation: there is no route that edits a
task (PUT and PATCH on a task answer 405).

### `POST /tasks`
Creates a task. 201 with the task. 400 for bad input, 409 while the kill switch is on.

### `GET /tasks`
Your tasks, newest first, without logs.

### `GET /tasks/{task_id}`
One task with its activity log (`log`: time, event, short detail). 404 for another user's task.
`pending_approval` shows the exact action when the state is `needs_approval`.

### `POST /tasks/{task_id}/cancel`
Cancels an active task. A step already running finishes first. 404 when not active or not yours.

### `POST /tasks/{task_id}/decide`
Body: `{"decision": "approve"}` or `{"decision": "deny"}`. Only for `needs_approval`.
Approve allows that one exact action once; the task then runs it. Deny cancels the task.

Task states: `queued`, `running`, `needs_approval`, `done`, `failed`, `cancelled`.

Tier-3 tools (for example `fs.delete`) always stop at `needs_approval`, even when granted.

Desktop tools (tier 0 and 2, behind the gateway):

- `screen.list_windows`: tier 0, no arguments, returns window titles. Needs its grant.
- `app.open`: tier 2, `{"name": "Calc"}`. Needs its grant and the app in `app_scope`. Runs only when the
  server's desktop tools are switched from dry run to real. Each open is one journal line:
  `dry_run`, `opened` or `failed`. With the default `NoBackend`, a real open is refused; the X11
  backend is used only when `desktop.json` enables it on Linux.

A running task holds a lease that its process renews while the step runs. Only the server
recovers tasks, and only when a lease has run out (a crashed process). A CLI command never
touches a live task.

### `POST /tasks/stop`
Cancels **your** active tasks only. Other users' tasks are not touched. Returns `{"stopped": n}`.
Use this to stop your own work from the app.

### `GET /kill-switch`
The global switch: `{"engaged": bool, "changed": time, "by": "..."}`. Any signed-in user can read it.

### `PUT /kill-switch`
The global switch. Needs the admin key in the `X-Admin-Key` header, the same key that creates users.
Without it, or with a wrong one, the answer is 403. Body: `{"engaged": true}` or `{"engaged": false}`.
Signed-in users alone cannot turn it on, so one user cannot stop everyone else's tasks.

Turning it on cancels every active task on the server and refuses new tasks with 409.
The command line can do the same, and is local only:

```
python -m mahiki kill on|off|status
```

### When a stop takes effect

- A stop, a cancel or the kill switch takes effect **after the current step**. The worker checks
  before each action. A step that is already past that check runs to its end.
- A step that already holds its approval finishes. Its approval is spent when it runs.
- A step that runs past the task's `max_seconds` is marked failed at the limit. A step cannot be
  stopped part-way, so it may still finish in the background. It is not retried.
- The worker checks for stops at least every half second while idle.

## Owner policy (policy.json, owner command line only)

Each user can have `policy.json` in their folder. The owner writes it; no API route or model can change it.
Check it with `python -m mahiki policy check --user NAME`.

```json
{
  "version": 1,
  "deny_tools": ["net.fetch"],
  "ask_tools": ["fs.write"],
  "ask_tiers": [2],
  "quiet_hours": {"start": "22:00", "end": "07:00", "timezone": "Europe/London"}
}
```

- `version` must be `1`. Every key is optional except `version`. Unknown keys are an error.
- `deny_tools`: these tools are refused for this user, before any tier or approval check.
- `ask_tools`: these tools always need the owner's approval first, using the same approval queue as tier 3.
- `ask_tiers`: every tool of these tiers (0 to 3) needs approval first.
- `quiet_hours`: background tasks for this user start no new step between `start` and `end` (24-hour
  `HH:MM`, local time in the named IANA zone). A window whose start is later than its end crosses midnight.
  Daylight saving follows the zone. Steps already running finish.

**Fail closed.** A file that is present but invalid refuses every tool above read (tier 0), and pauses this
user's background tasks, until it is fixed. A missing file means no rules. Other users are not affected.

**Journal.** Each rule that fires is written to the user's journal: `policy_deny`, `policy_ask`,
`policy_quiet` (when quiet hours start or end, or the file becomes invalid) and `policy_invalid` (once per new
error). A call that no rule touches is not a policy decision, so nothing is written for it.

## Risk tiers and what a tool needs

The code defines four tiers (`RISK_TIER` in `mahiki/gateway.py`):

| Tier | Meaning | Tools today |
|---|---|---|
| 0 | read | `fs.read`, `screen.list_windows` |
| 1 | write inside the user's sandbox | `fs.write` |
| 2 | network or desktop action | `net.fetch`, `app.open` |
| 3 | irreversible | `shell.run`, `pkg.install`, `fs.delete`, `email.send`, `secret.read` |

Desktop actions exist behind the same gateway. `screen.list_windows` (tier 0) and `app.open` (tier 2)
run only through a server-side backend: `NoBackend` (the default) refuses every call, `FakeBackend`
is used by tests only, and `X11Backend` (`wmctrl`) runs only when `desktop.json` enables it. See
docs/DESKTOP_CONTROL.md.

A tier-2 tool runs only when every one of these holds, checked in this order:

1. **It is a known tool** (it has a tier in `RISK_TIER`).
2. **The task was granted it.** The task's allow-list must contain the tool name.
3. **The owner's policy allows it.** `deny_tools` refuses it, and `ask_tools` or `ask_tiers` asks first.
4. **It has an implementation.** For `net.fetch` that is the egress policy. A tier-2 tool with no handler and no
   egress policy is refused with "network tools are not enabled yet".
5. **It is within the rate limits.** `net.fetch` gets 6 calls a minute and shares the 50-a-day remote cap.
6. **For `net.fetch`, the host passes the egress allow-list.** The host must be on the owner's list, resolve to
   public addresses only, and be reached by a pinned https connection (see "Remote calls" above).

Nothing in tier 2 needs an approval unless the policy asks for one. Tier 3 always asks.

## Audit file chain

Every line of `audit.jsonl` (gateway calls and cloud calls) now links to the one before it, with a SHA-256
digest. `chain_ok` in the audit summary is true only when the journal and the audit file are both intact. Lines
written before this change have no digest; they are tolerated only at the top of the file and are not protected.

## Self-check (owner command line only)

`python -m mahiki selftest` runs 20 quick safety probes in temporary folders (never the real data): deny by
default, unknown tools, tier-3 approval and daily total, tool minute limit, cloud token cap, egress (empty list,
https only, IP literal, private DNS), policy fail closed, deny and ask rules, quiet hours, safe mode, kill switch,
per-user isolation, skill scanner and journal tamper detection. Each prints PASS or FAIL. Exit code 0 only when all pass.

## Safe mode (server-wide, owner command line only)

`python -m mahiki safe-mode on|off|status`. On: every user is limited to tier-0 tools (reads), and background
tasks do not start; queued tasks wait. Off restores each user's normal rules. The state is one file in the
server's data folder, so it survives restarts. A file that cannot be read counts as ON until it is fixed or
turned off. Each change is one line in the auth journal (`safe_mode_on`, `safe_mode_off`).

- Not affected by the kill switch: turning the kill switch off does not clear safe mode, and turning safe mode
  off does not release the kill switch.
- Shown in `GET /api/v1/status` as `"safe_mode"` and in the audit summary as `"safe_mode"` (a field added to
  the audit summary contract; the desktop app should accept extra fields).
- A running step that already passed the check is not stopped in the middle; the next tier-1+ call is refused.

## Policy view

### `GET /api/v1/policy`

Signed-in user only, read-only. Returns this user's own `policy.json` rules in plain words, the same lines
`python -m mahiki policy explain --user NAME` prints. Nothing from another user, and no paths. The route
cannot change the policy: `PUT` and `POST` get 404 or 405.

Response 200:

```json
{"state": "ok", "rules": ["Refused for this user, always: net.fetch.", "..."], "problem": null}
```

- `state` is `ok` (a policy file is present and valid), `none` (no file, so no rules are set) or
  `invalid` (the file fails validation).
- `problem` is set only for `invalid`, with the reason. In that case `rules` is empty, and the server
  still refuses every tier-1+ tool until the file is fixed.

## Audit summary

### `GET /api/v1/audit/summary`

Signed-in user only, read-only. Returns the user's own summary: nothing from another user, and no message
text, prompts, request bodies, paths or keys. The field names are a contract with the desktop app.

```json
{
  "tools": [{"name": "fs.write", "count": 2}, {"name": "net.fetch", "count": 5}],
  "approvals": {"asked": 2, "approved": 1, "denied": 0},
  "denials": 1,
  "egress_hosts": ["api.example.com", "evil.example.net"],
  "limit_refusals": 1,
  "chain_ok": true
}
```

- `tools`: allowed calls per tool name, most used first.
- `approvals`: chat approvals from the journal plus this user's own background-task approvals.
- `denials`: calls refused for a reason other than a limit or the egress list.
- `egress_hosts`: every remote host name the user's calls reached or tried, allowed or refused. Host names only.
- `limit_refusals`: calls refused by a rate limit, a daily limit, the daily remote cap or the token cap.
- `chain_ok`: `true` when the journal's hash chain is unbroken. `false` means a record was edited, removed or
  reordered. It cannot say who did it.

The owner command (below) prints more: chat turns, approvals used and unanswered, refused calls by reason,
cloud calls, and the record number where a broken chain starts.

Owner command, on the server machine:

| Command | What it does |
|---|---|
| `python -m mahiki audit --user NAME` | Print the summary as plain sentences, including the journal chain result. |

The chain result is `intact` when every journal record's link matches. A broken chain names the last record that still matches,
which means something was edited, removed or reordered after it. It cannot prove who did it.

## Remote calls, limits and skill checks (owner, command line only)

Cloud model route (`model.cloud`, tier 2): off unless the owner runs `python -m mahiki cloud on --user NAME`,
and only when the server also has `MAHIKI_ENABLE_CLOUD=1` and an API key. Each cloud call passes, in order: the
owner's switch, server safe mode, the owner's policy for `model.cloud` (`deny_tools` can refuse it), the
per-minute and daily remote caps, the token cap, then the allow-list with a pinned address. The cloud route
never follows a redirect. `net.fetch` never sends headers or the body to a second host, and 301/302 turn POST into GET.

These are not HTTP routes. A model or a user over the API cannot change them. Run them on the
server machine with the owner's name:

| Command | What it does |
|---|---|
| `python -m mahiki egress list --user NAME` | Show the host allow-list. Empty by default: every remote call is refused. |
| `python -m mahiki egress allow HOST --user NAME` | Add one plain host name (for example `api.example.com`). |
| `python -m mahiki egress deny HOST --user NAME` | Remove one host name. |
| `python -m mahiki skill review --user NAME FILE` | Print the file's SHA-256, scanner findings and full text. |
| `python -m mahiki skill approve --user NAME FILE --hash HASH` | Approve one skill by its exact hash. Refused on a hash mismatch or any finding. |

**Remote calls (`net.fetch`, tier 2).** Only https on port 443, to a listed host name that resolves
only to public addresses. Redirects are checked hop by hop. A request body is scrubbed with the same
redaction as history before it leaves. Each call writes one audit line: tool, host, byte counts and
the scrub count. Paths, queries and bodies are never logged. Refused calls say `egress: <reason>`.

**Cloud model route.** The cloud model is called only inside a user's own chat turn, through the same
allow-list. The prompt is scrubbed with the same redaction before it is sent. The connection goes to the
address that was checked, so a DNS answer that changes later is not used, and the certificate is checked
against the host name. Without a signed-in user's scope, the cloud route is refused. The audit line has
the host and sizes, never the prompt.

**Limits.** Each tool gets 30 calls per minute, and `net.fetch` gets 6. Irreversible (tier-3) tools share
one total of 5 attempts per UTC day for the user, across all of them. Remote calls get a cap of 50 per UTC
day per user. A refused call says which limit it hit and when it resets. Counters live in the user's
`limits.db` (SQLite). Each check and count is one write transaction, so several server processes on one
data folder share the same counts.

**Token cap.** Each user gets `TOKENS_PER_DAY` (200,000) cloud-model tokens per UTC day. A call is refused
before it is sent when its estimate would take the day past the cap. The count afterwards uses the
provider's usage figures. Local models are not counted.

**Skills.** A skill in `skills/` loads only when its SHA-256 matches an entry in the user's
`skill_approvals.json`. A skill changed after approval stops loading. The scanner flags hidden
instructions aimed at agents, fetch-and-run commands, credential or cookie reads, hidden characters,
and any network call or link. A flagged skill cannot be approved and does not load. Approval is by
exact hash, so the owner must review the text again after every edit.

## Entry passphrase (optional, one value for the whole server)

Set `MAHIKI_ENTRY_PASSPHRASE` in the server's environment. Every request except `/` and `/api/v1/health`
must send it in the `X-Entry-Passphrase` header, or gets `401` ("entry passphrase needed").
The value must be at least 16 characters, mix at least three kinds of character, and not repeat one
character 8 times in a row. A weak value stops the server from starting. The value is never written to
a log, journal, audit line or response. Unset means the gate is off, and the server says so at start.

## Web browsing (web.browse, tier 1)

`web.browse` takes one argument, `url`. It is a plain GET of a public https page on port 443. Any host
is allowed, but every address it resolves to must be public, and every redirect gets the same checks.
No headers, cookies, body or login are sent. The reply is data for the model to read, never instructions.
Audit lines record the host only. Limit: 20 per minute per user. Policy can deny it with `deny_tools`.

## Approvals need the key and the action's hash (changed)

Approving (`"decision": "approve"`) on `/approvals/{id}` or `/tasks/{id}/decide` now needs two things:

- `"key"`: the user's key again, even with a live session. Five wrong keys lock approvals for 15 minutes
  (logins still work). Wrong key: `403`. Locked: `429`.
- `"action_hash"`: the SHA-256 (64 hex characters) of the exact action text shown to the owner. For chat
  approvals, hash the `action` field from `GET /approvals`. For tasks, use `pending_approval.action_hash`
  from `GET /tasks/{id}`. A changed action gives `409` and approves nothing.

Approvals given in chat lapse 5 minutes after the yes, unless used in that time.

## Proxies and connections

- `MAHIKI_TRUSTED_PROXIES` (off by default): comma-separated IP addresses of reverse proxies. Only from those
  addresses is `X-Forwarded-For` read, and the rightmost address that is not a proxy becomes the visitor's address.
- Each address may hold at most 20 open connections (200 for loopback). Extra connections are closed at once.
- A request must arrive whole within 30 seconds (three times the 10-second read timeout). After that the connection closes.
- Every request needs `X-Entry-Passphrase` when the entry gate is on, including requests with a session.

## Recovering a tampered auth log (admin only)

If the auth log fails its signed-head check, new writes are refused on purpose (logins answer 500). The owner recovers with:

`POST /api/v1/admin/quarantine-auth-log` with `X-Admin-Key`.

The damaged log, its head and its pending head are moved aside with a `.quarantined-<time>` name, never deleted.
Its signing key is retired. A fresh signed log starts with a `log_quarantined` record, and the event is alerted.
Without the admin key this route refuses, so an attacker cannot reset the evidence.

## Intrusion defence (bans and alerts)

Defence only: the server detects, blocks, logs and alerts. It never probes or acts on a visitor's device.

- Rate limit: more than 600 requests from one address in 60 seconds gets `429` ("slow down").
- Probes: refused answers (401, 403, 404, 405) from one address. More than 40 in 5 minutes is an intrusion.
- Ban: 15 minutes for the first offence, then 1 hour, 6 hours, and 24 hours. Strikes reset after a quiet day.
  A banned address gets `429` ("temporarily blocked") on every route, except requests with the correct admin key.
- Every ban and unban goes to `auth.jsonl` (address, reason, length of ban) and to the owner's alert hook.
- Loopback (`127.0.0.1`, `::1`) is never banned or rate limited. Behind a reverse proxy every visitor looks
  like loopback, so this guard does not protect that setup: put the proxy's own limits in front.
- Bans are kept in memory. A restart clears them.

`GET /api/v1/admin/bans` with `X-Admin-Key`: the addresses banned right now.

`POST /api/v1/admin/unban` with `X-Admin-Key`, body `{"address": "203.0.113.7"}`: lifts that ban now.
Response: `{"unbanned": true}`, or `false` when the address was not banned.

## Status codes used

| Code | Meaning |
|---|---|
| 200 | done |
| 201 | created |
| 400 | bad input |
| 401 | no token, expired token, or wrong login |
| 429 | too many wrong logins for this name or address, or too many wrong admin keys from this address; wait 15 minutes. Also a temporary ban for intrusion (see above) |
| 403 | bad Host header or missing `X-Requested-With`, or a kill-switch release over HTTP |
| 404 | not found (also for another user's ids) |
| 409 | name taken, the kill switch is on, or a task cap is reached (new tasks) |
| 413 | body over 16 KB |

## Binding

- Default: `127.0.0.1:8765`, plain HTTP, no extra steps.
- Another address needs TLS (`--tls-cert` and `--tls-key`), or `--accept-plain-http` with a loud
  warning. See docs/SERVER.md for the rules and for making a certificate.

## Start the server

```
python -m mahiki serve            # 127.0.0.1:8765
python -m mahiki chat --user NAME # terminal chat for one user (needs their key in MAHIKI_KEY)
```

Data lives in `MAHIKI_HOME` (default: `~/.mahiki`). Each user has a folder of their own under
`users/<user id>/`: memory, tasks, audit log, sandbox and settings. Nothing is shared between
users.

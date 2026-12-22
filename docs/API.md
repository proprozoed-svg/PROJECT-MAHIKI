# MAHIKI local API (v1)

The MAHIKI backend runs as a local server process. The desktop app (any OS) talks to it over
HTTP with JSON. The server binds to `127.0.0.1` by default. Another address needs TLS (docs/SERVER.md)
(see "Binding" below). Nothing here is a web page: the app is the UI.

Base URL: `http://127.0.0.1:8765/api/v1` (port and host are set when the server starts).

## Conventions

- All bodies are JSON (`Content-Type: application/json`). Bodies are capped at 16 KB.
- Every state-changing request (POST, PUT, DELETE) must send the header
  `X-Requested-With: mahiki`. A plain cross-site form cannot send it.
- Every request except `GET /` and `GET /health` needs a registered device key in the header
  `X-Device-Key: dk_...`. A request without a live device key gets `401`, even with a valid user key.
  Devices are added by the owner with `mahiki device add` (the key is shown once).
  See "Devices" below.
- Every route except `GET /health`, `POST /users`, admin calls and `POST /login` needs
  `Authorization: Bearer <token>`. The token comes from `POST /login`. The token's user must be the
  user the device belongs to, or the request gets `403`.
- Bodies are read on every method. A `Transfer-Encoding` (chunked) body gets `501`, and two
  conflicting `Content-Length` headers get `400`. Each of these closes the connection.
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

Off by default. The server answers `403` unless it was started with an admin key file (`MAHIKI_ADMIN_KEY_FILE`), and
the request carries `X-Admin-Key` with that key. The key must be at least 20 characters,
or the server refuses to start. Five wrong admin keys within 10 minutes from one source address
lock that address for 15 minutes, with `429`. Other addresses are not affected, and the right key
always works, even from a locked address. A key rotated with `python -m mahiki rotate-admin-key`
replaces the key from the file at once, with no restart. Without a valid admin key, the answer is
the same `403` for every name, so the route cannot be used to find out which names exist. With
the admin key, a new user gets a key shown **once**. A name already taken gets `409`.

Users can also be made on the server machine with `python -m mahiki adduser NAME`.

Request: `{"name": "Prozoe"}`, with header `X-Admin-Key: <admin key>`

Response 201: `{"user": {"id": "3f2a...", "name": "Prozoe"}, "key": "k_9Hq2..."}`
Response 403: `{"error": "user creation needs the admin key"}`

### Managing users (admin)

All four need the admin key in `X-Admin-Key`, with the same rules and the same per-address limit
as `POST /users`. Without it, the answer is `403`. An unknown name is `404`.

| Method and path | Body | Result |
|---|---|---|
| `GET /admin/users` | none | `200` `{"users": [{"id", "name", "disabled", "created"}]}` |
| `POST /admin/users/disable` | `{"name": "..."}` | `200`. The user cannot log in. Every session they hold ends at once. Data is kept. |
| `POST /admin/users/enable` | `{"name": "..."}` | `200`. The user can log in again with their key. Data is unchanged. |
| `POST /admin/users/delete` | `{"name": "...", "confirm": "...", "finish": false}` | `200` `{"deleted": true, "files": N}`. `confirm` must be the user's exact name, typed again, or `400`. Set `finish` to `true` to retry a delete that stopped part way; otherwise a half-deleted account gets `409`. |

A disabled user who sends the right key gets `403` `this account is disabled`. A wrong key still
gets `401`, the same as for any name. Deleting removes the account, its sessions and its whole data
folder (memory, chats, settings, skills, sandbox, audit log, journal, approvals). Other users are not
touched. The account goes first, so nobody can log in during the wipe. The auth journal records
`user_deleted` with a file count and no name. The delete works in three steps: the account is disabled and its sessions end, then the folder is
removed, then the account row is removed. If a file cannot be removed (for example, another program
has it open), the answer is `500`, the account stays disabled and marked as deleting, nobody can log
in, and the journal records `user_delete_incomplete`. Free the file, then run the delete again with
`finish` set (or `delete-user NAME --finish` on the command line).

The same actions are on the command line, which needs no admin key because it runs on the server
machine: `python -m mahiki users`, `disable NAME`, `enable NAME`, and `delete-user NAME`. The last
one asks you to type the name before it deletes anything. `delete-user NAME --finish` finishes a
half-deleted account the same way. A running server sees a disable or delete
from the command line on its next request.

### `POST /login`

Request: `{"name": "Prozoe", "key": "k_9Hq2..."}`

Response 200: `{"token": "t_...", "expires_in": 43200, "user": {"id": "3f2a...", "name": "Prozoe"}}`

Response 401 for a wrong name or key (the same answer for both, so names cannot be probed).
Each failed or locked login waits a quarter second before the answer, outside every lock.
A login from a device for another account gets `403`.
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
  ],
  "thermal": {
    "enabled": true, "level": "normal", "since_s": 120.0, "metric": "celsius", "value": 61.0,
    "temp_c": 61.0, "proxy": false, "source": "linux-sysfs", "note": null,
    "readings": [{"source": "linux-sysfs", "celsius": 61.0, "pressure": null, "load": null, "error": null}],
    "policy": {"pace_s": 0.0, "model_slots": 4, "small_model": false, "paused": false}
  }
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
- `state`: `done`, `failed`, `rejected`, `needs_approval`, or `held` (a health or money fact waits for a yes).
- `delete <path>` is a tier-3 action. The first send returns `needs_approval` and creates a
  pending approval (see Approvals). Nothing is deleted yet. After you approve that exact action,
  send the same command again: it runs once. Deny, or no answer, blocks it. Paths must stay
  inside the user's sandbox. Folders cannot be deleted.
- `conversation` (optional): a conversation id from `POST /conversations`. With it, the message
  and reply are saved to that conversation, and the next message in it sees the earlier turns.
  Without it, the message is a one-off and nothing is saved. Response 404 if the id is not this
  user's. The reply echoes `conversation`.
- `remember <fact>` and `forget #<id>` are handled as memory commands and return the same shape. So are
  `yes #<id>` and `no #<id>` (answer a held fact), `what is waiting`, `why did you remember #<id>`,
  `correct #<id> to <text>`, `that is wrong #<id>` and `undo #<id>`.
- A password, key or card number is refused by `remember` and `correct`. The conversation then keeps a short note
  in place of that message.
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
              "action": "shell.run {\"argv\": [\"ls\"]}", "expires_in": 287}]}
```

Each pending item has `expires_in`: whole seconds left to answer. A request with no answer in five
minutes is denied by the server (journal event `approval_expired`, counted as a denial in the audit
summary). An expired request can no longer be approved, so nothing runs. The owner can shorten the
window with `MAHIKI_APPROVAL_NO_ANSWER_S` (the live tests use 2 seconds).

### `POST /approvals/{id}`

Request: `{"decision": "approve", "key": "k_...", "action_hash": "<sha256>"}` or `{"decision": "deny"}`

Approving needs the user's key again, in `key`, even with a valid session: a stolen session token
cannot approve on its own. Denying needs no key. A wrong key gets `403`. Five wrong approval keys
in a row lock approvals for that user for 15 minutes (`429`); logins still work, and the owner is
alerted (an `approval_locked` line in `auth.jsonl`, and a WARN from `mahiki doctor`). The server also has an urgent-alert hook, `Service.on_urgent(owner, kind, key)`, with the same shape as the notifier's. The family alerts use it (docs/NOTIFY.md). It is called once per lock with kind `approval_locked` and key = the lock's end time, so one lock sends one alert. A failing hook is journaled and never breaks the request. Response 200: `{"ok": true}`. Response 404 if the id is not pending for this user.

`action_hash` is the hex SHA-256 (UTF-8) of the exact `action` text the server showed. It is
**required for tier 2 and tier 3** (`400` without it, and nothing is approved). If the action waiting
now does not hash to it, the answer is `409` and nothing is approved. A malformed hash gets `400`.
Tier 1 approvals (a policy `ask` on a write, for example) do not need it.

Each pending item has `expires_in`: whole seconds left to answer. A request with no answer in the
window is denied (journal event `approval_expired`). The window is five minutes by default, or
`MAHIKI_APPROVAL_NO_ANSWER_S` (1 to 86400 seconds). An expired request can no longer be approved.

Approving a tier-3 action (for example `fs.delete`, `shell.run`, `email.send`) also needs the user's key in the
body: `{"decision": "approve", "key": "..."}`. Without the right key the answer is 403. Denying needs no key.
The same applies to `POST /approvals/{id}` for tier-3 requests.

An approval with no answer is denied after `MAHIKI_APPROVAL_NO_ANSWER_S` seconds (default 300, 10 s to
24 h). A late approve is refused and the task fails with "approval expired". Background tasks waiting for
approval follow the same rule, and each expiry is journaled.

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
Body: `{"decision": "approve", "key": "k_...", "action_hash": "<sha256>"}` or `{"decision": "deny"}`.
Only for `needs_approval`. Approve allows that one exact action once; the task then runs it. Approving
needs the user's key again (`403` without a right key, the same rule as `/approvals/{id}`), and
`action_hash` works the same way: required for tier 2 and 3 (`400`), and `409` if the action changed.
Deny cancels the task.
An approval not answered in the window is denied: the task is cancelled and the action never runs.
Answering late gets `409`. The approval is bound to its task, so one approval never covers the same
action in another task. A waiting task's `pending_approval` has `expires_in` too.

### `GET /policy`

Signed-in user only, read-only. This user's own policy in plain words:

```json
{"state": "none", "rules": ["..."], "problem": null}
```

`state` is `ok` (a valid `policy.json` is present), `none` (no file, so the default rules are
shown) or `invalid` (`problem` says why, and `rules` is empty). These rules are enforced: a `deny_tools`
entry is refused before the tier check; an `ask_tools` or `ask_tiers` entry waits for approval; an
invalid file refuses every tool above tier 0 until it is fixed. `PUT` and `POST` get 405. The owner
writes `policy.json` in the user's folder on the server; no route can change it.

### `GET /audit/summary`

Signed-in user only, read-only. Counts from this user's own journal and audit file. No message text,
prompts, paths or keys:

```json
{"tools": [{"name": "fs.write", "count": 2}], "approvals": {"asked": 2, "approved": 1, "denied": 0},
 "denials": 1, "egress_hosts": [], "limit_refusals": 0, "chain_ok": true, "safe_mode": false}
```

`chain_ok` is `false` when the journal's hash chain is broken (a record was edited, removed or
reordered). `safe_mode` is the server's real safe-mode state: when `true`, only tier 0 tools run for
everyone and background tasks are paused.

Task states: `queued`, `running`, `needs_approval`, `done`, `failed`, `cancelled`.

Tier-3 tools (for example `fs.delete`) always stop at `needs_approval`, even when granted.

Risk tiers (every tool call goes through the gateway, which checks its tier):

| Tier | Meaning | Rule |
|---|---|---|
| 0 | read only (for example `fs.read`, `screen.list_windows`) | runs when granted |
| 1 | write inside the user's sandbox folder (`fs.write`) | runs when granted, logged, reversible |
| 2 | network, or a desktop action (`net.fetch`, `app.open`) | runs only when granted and enabled; a real desktop action also needs approval |
| 3 | irreversible (`fs.delete`, `shell.run`, `pkg.install`, `email.send`, `secret.read`) | always stops at `needs_approval` |

Desktop tools (tier 0 and 2, behind the gateway; see the risk tiers above):

- `screen.list_windows`: tier 0, no arguments, returns window titles. Needs its grant.
- Never-grant windows and apps (see docs/DESKTOP_CONTROL.md) are refused by every desktop tool.
- Plans with three identical steps in a row are refused when the task is created.
- `screen.focused_window`: tier 0, no arguments, returns `app`, `title`, `pid` of the foreground window, marked untrusted.
- `screen.read_tree`: tier 0, `{"window": "Editor", "depth": 3, "max_nodes": 200}`, returns the accessibility tree of one window, marked untrusted. Off unless `desktop.json` sets `"accessibility": true`.
- `app.open`: tier 2, `{"name": "Calc"}` (no other keys; the approval shows the command from desktop.json). Needs its grant and the app in `app_scope`. Runs only when the
  server's desktop tools are switched from dry run to real. Each open is one journal line:
  `dry_run`, `opened` or `failed`. With the default `NoBackend`, a real open is refused; the X11
  backend is used only when `desktop.json` enables it on Linux.

A running task holds a lease that its process renews while the step runs. Only the server
recovers tasks, and only when a lease has run out (a crashed process). A CLI command never
touches a live task.

### `POST /tasks/stop`
Cancels **your** active tasks only. Other users' tasks are not touched. Returns `{"stopped": n}`.
Use this to stop your own work from the app.

### `GET /notify/contacts`
Each family member's alert settings, for the user named by `owner_contact` in `notify.json` only (403 for anyone
else). Phone numbers are cut to the last four digits.

### `GET /kill-switch`
The global switch: `{"engaged": bool, "changed": time, "by": "..."}`. Any signed-in user can read it.

### `PUT /kill-switch`
The global switch. Needs the admin key in the `X-Admin-Key` header, the same key that creates users.
Without it, or with a wrong one, the answer is 403. Body: `{"engaged": true}` or `{"engaged": false}`.
Signed-in users alone cannot turn it on, so one user cannot stop everyone else's tasks.

Turning it on cancels every active task on the server and refuses new tasks with 409. Turning it
off over HTTP is refused with 403 ("only from the server's command line"). Only the local command line
can turn it off:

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

## Devices

The server takes requests only from registered devices. Each device has its own key, bound to one
user. Add one on the server computer:

    mahiki device add --user Prozoe --name "Mom's phone"

The key is printed once. Only its digest is stored. `mahiki device list` shows the devices, and
`mahiki device revoke <id>` refuses the key at once, ends the sessions started from that device,
and lets a request already in flight finish.

- At most 3 devices are active at once (set with `serve --max-devices N` or `MAHIKI_MAX_DEVICES`,
  1 to 20). A device is active while it has a request in flight, or a session that made a request
  in the last 30 minutes. An idle device frees its slot.
- A 4th device gets `429` naming the active devices.
- `GET /status` shows the active devices and the limit only when the admin key is sent in
  `X-Admin-Key`. Anyone else gets the plain status.
- Device events go to `auth.jsonl`: `device_added`, `device_revoked`, `device_refused` (limit reached),
  and `login_ok` with the device's id prefix. Names and keys are not journaled.
- `GET /health` and `GET /` need no device key, so a liveness check works.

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

## Export

### `POST /export`

Signed in, and the body must carry the user's key again: `{"key": "..."}`. This is a step-up: the
key is checked, but no new session is started. Returns this user's data as one zip
(`Content-Type: application/zip`, sent as an attachment named `mahiki-export.zip`).

- Wrong key: 401, and the failure counts toward the login lock. A stolen session token alone is not enough.
- One export per user per 10 minutes: 429 with the seconds to wait. The limit is kept in memory, so a
  server restart resets it.

- Inside the zip: one folder with `manifest.json` (format, counts, SHA-256 and size of each file,
  and a `not_included` list), `memory.json`, `memory_history.json` (earlier wordings of corrected facts), `conversations.json` (with turns), `settings.json`,
  `tasks.json` (with plan steps), `background_tasks.json` (each with its log), `audit.jsonl` and
  `journal.jsonl`.
- Only the signed-in user's data. Login keys, key hashes and session tokens are never included.
- Built under the user's lock, so the counts in the manifest match the files.
- Over 128 MiB of data: 413, nothing is built.
- Also available from the command line: `python -m mahiki export --user NAME --out FILE.zip`
  (asks for that user's key; never replaces an existing file).

## Status codes used

| Code | Meaning |
|---|---|
| 200 | done |
| 201 | created |
| 400 | bad input |
| 401 | no token, expired token, or wrong login |
| 429 | too many wrong logins for this name or address, or too many wrong admin keys from this address; wait 15 minutes |
| 403 | bad Host header or missing `X-Requested-With`, or a kill-switch release over HTTP |
| 404 | not found (also for another user's ids) |
| 409 | name taken, the kill switch is on, or a task cap is reached (new tasks) |
| 413 | body over 16 KB, or an export over 128 MiB |
| 429 | an export was made under 10 minutes ago |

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

## Proxies and connections

- `MAHIKI_TRUSTED_PROXIES` (off by default): comma-separated IP addresses of reverse proxies. Only from those
  addresses is `X-Forwarded-For` read, and the rightmost address that is not a proxy becomes the visitor's address.
- Each address may hold at most 20 open connections (not counted for this machine or a trusted proxy). The whole server holds at most 200, and 20 of those are kept for this machine. When a limit is reached, a new connection takes the place of the oldest one whose request has not fully arrived. If there is none, the new one is closed.
- A new connection must send its headers within 5 seconds.
- A request must arrive whole within 30 seconds (three times the 10-second read timeout). After that the connection closes.
- Every request needs `X-Entry-Passphrase` when the entry gate is on, including requests with a session.

## Damaged logs (admin only)

While a log does not match its signed head, requests that need it answer `503`. The owner recovers with
`python -m mahiki quarantine-auth-log`, or `POST /api/v1/admin/quarantine-auth-log` with `X-Admin-Key`. Damaged logs are
renamed, never deleted. The reply lists what was checked and moved. See docs/SECURITY.md.

## Intrusion defence (bans and alerts)

Defence only: the server detects, blocks, logs and alerts. It never probes or acts on a visitor's device.

- Rate limit: more than 600 requests from one address in 60 seconds gets `429` ("slow down").
- Probes: refused answers (401, 403, 404, 405) from one address. More than 40 in 5 minutes is an intrusion.
- Ban: 15 minutes for the first offence, then 1 hour, 6 hours, and 24 hours. Strikes reset after a quiet day.
  A banned address gets `429` ("temporarily blocked") on every route, except requests with the correct admin key.
- Every ban and unban goes to `auth.jsonl` (address, reason, length of ban) and to the owner's alert hook. With family
  alerts on (`notify.json` with an `owner_contact`), a ban texts the owner, at most once an hour. The text does
  not hold the address, and it waits for the end of the owner's quiet hours.
- Loopback (`127.0.0.1`, `::1`) is never banned or rate limited. Behind a reverse proxy every visitor looks
  like loopback unless the proxy is listed in `MAHIKI_TRUSTED_PROXIES`.
- Bans are kept in `bans.json`, so a restart does not clear them.

- A registered device that is refused (an app whose session ended) is not counted as a probe.

`GET /api/v1/admin/bans` with `X-Admin-Key`: the addresses banned right now.

`POST /api/v1/admin/unban` with `X-Admin-Key`, body `{"address": "203.0.113.7"}`: lifts that ban now.
Response: `{"unbanned": true}`, or `false` when the address was not banned.

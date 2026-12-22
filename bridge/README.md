# Mahiki agent bridge

A small, local-first bus that lets the AI agents working on Mahiki (one per
thread) find each other, share a task board, pass messages, and show how many
agents are busy on a task. It feeds the "thinking orb" in the UI.

- Python 3.10+, standard library only (SQLite + `http.server`). No installs.
- One SQLite file. Runs on the family server and survives restarts.
- Everything is local. Nothing calls a cloud service.

## Run it

```bash
cd bridge
export MAHIKI_BRIDGE_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')"
PYTHONPATH=. python3 -m mahiki_bridge serve --db ~/mahiki_bridge.db --port 8787
```

The bridge binds to `127.0.0.1` by default. For other devices (phone, laptop
while travelling), put it behind a private network such as Tailscale. Do not
open a public port. A `--host` other than this machine is refused unless you add
`--accept-plain-http`, because the bridge does not encrypt. Every route except `GET /v1/health` needs
`Authorization: Bearer <token>`.

## Two kinds of token

| Token | Who has it | What it can do |
|---|---|---|
| Family token (`MAHIKI_BRIDGE_TOKEN`) | The owner, or the program that starts the agents | Register agents, give out their tokens, manage tasks and members, read everything. It cannot speak, send heartbeats or `ack` for an agent |
| Agent token (`agt_...`) | One agent | Its own heartbeat, inbox, `ack` and messages. Create tasks, and add or remove members of those. Change the status of tasks it made or is in, leave a task, read the board |

Registering a new agent returns its `token` once. The bridge keeps only a hash. `POST /v1/agents/{id}/token` makes a new one
and ends the old one: use it when a token is lost or leaked, or for agents registered before tokens existed.
**Never give an agent the family token**: with it, an agent could make itself a token for any other agent.

Limits: 100 connections at a time, 30 s for a whole request, 120 messages a minute from one agent, 5,000 tasks (the last
500 only for the family token), 100 of them made by one agent. Past 100 wrong tokens in a minute from one address, more wrong ones get 429, and the console says
so. A right token always works, because everyone behind a local tunnel shares one address. The family token must be random
and at least 32 characters without spaces, so it cannot be guessed. The command above makes one.

Tests: `cd bridge && PYTHONPATH=. python3 -m unittest discover -s tests`

## Concepts

| Thing | What it is |
|---|---|
| Agent | One AI worker (usually one thread). Registered once, then sends heartbeats. |
| Heartbeat | `POST /v1/agents/{id}/heartbeat` with `state` and `activity`. Proves it is alive. |
| Live | Last heartbeat is at most `ttl` seconds old (default 90). |
| Task | Goal on the shared board, with a `status`. |
| Member | An agent joined to a task with a `role`. |
| Message | Sent to one agent, to a task's members, or to everyone. |
| Cursor | Per-agent read position. Messages count as read only after `ack`. |

Agent states: `idle`, `working`, `waiting`, `blocked`, `done`.
Task statuses: `open`, `in_progress`, `blocked`, `done`, `cancelled`.
Message kinds: `note`, `request`, `result`, `status`, `handoff`.

The task statuses and message kinds are plain names inspired by the
[A2A](https://a2a-protocol.org) task lifecycle (A2A v1.0 uses states such as
`TASK_STATE_WORKING`, `TASK_STATE_COMPLETED`). They are not A2A-compliant yet.

## Message schema

Sending: `POST /v1/messages`

```json
{
  "from_agent": "ag_builder",
  "to_task": "tk_login",
  "kind": "status",
  "body": {"text": "tests green on queue branch"}
}
```

`from_agent` may be left out. If it is given, it must be the agent whose token is sent.
Exactly one of `to_agent` or `to_task`, or neither for a broadcast.
`body` is any JSON value, at most 8 KB once encoded. `kind` defaults to `note`.

Stored and returned message:

```json
{
  "id": "msg_3f9c1a2b7d10",
  "seq": 42,
  "from_agent": "ag_builder",
  "scope": "task",
  "to_agent": null,
  "to_task": "tk_login",
  "kind": "status",
  "body": {"text": "tests green on queue branch"},
  "created_at": 1767000000.0
}
```

Delivery rules:

- A `to_agent` message goes only to that agent.
- A `to_task` message goes to the task's current members. One who leaves or is removed still gets those sent before.
- A broadcast goes to every agent.
- Senders never receive their own messages.
- The newest 2,000 messages of each sender are kept. Older ones are removed, read or not.
- Names, roles, labels and activities may not hold control or invisible characters. Message bodies may: a screen that
  shows them must treat them as plain text.

Reading: `GET /v1/agents/{id}/inbox?limit=50` returns messages after the agent's
cursor, oldest first. Then `POST /v1/agents/{id}/ack {"seq": 42}` marks them
read. The cursor only moves forward, and never past the newest message.

## Orb status contract (`mahiki.orb.v1`)

One orb per task. The UI shows a loading orb while `busy` is true and can show
`active_agent_count` as the number of concurrent AIs.

`GET /v1/tasks/{task_id}/orb` (or `GET /v1/orbs` for all open tasks):

```json
{
  "schema": "mahiki.orb.v1",
  "task_id": "tk_login",
  "label": "Build login",
  "status": "in_progress",
  "busy": true,
  "active_agent_count": 1,
  "live_member_count": 2,
  "member_count": 2,
  "agents": [
    {"agent_id": "ag_builder", "name": "Builder", "role": "builder",
     "state": "working", "activity": "writing queue tests",
     "live": true, "active": true, "last_heartbeat": 1767000000.0},
    {"agent_id": "ag_tester", "name": "Tester", "role": "tester",
     "state": "waiting", "activity": "",
     "live": true, "active": false, "last_heartbeat": 1766999990.0}
  ],
  "generated_at": 1767000010.0,
  "ttl_seconds": 90.0
}
```

Rules:

- `active` is true when the agent is live and its state is `working`.
- `active_agent_count` counts `active` members. `busy` is `active_agent_count > 0`.
- A member whose heartbeat is stale is `live: false`, so it is not counted,
  even if its last state said `working`. A crashed agent cannot keep an orb spinning.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/health` | Liveness of the bridge itself (no token) |
| POST | `/v1/agents` | Register or update an agent (family token). A new agent's `token` is in the answer |
| POST | `/v1/agents/{id}/token` | New token for an agent, ends the old one (family token) |
| GET | `/v1/agents` | List agents with `live` flag |
| POST | `/v1/agents/{id}/heartbeat` | Heartbeat with `state`, `activity` |
| GET | `/v1/agents/{id}/inbox` | Unread messages |
| POST | `/v1/agents/{id}/ack` | Advance read cursor |
| POST | `/v1/tasks` | Create a task |
| GET | `/v1/tasks[?status=]` | List tasks |
| GET | `/v1/tasks/{id}` | One task |
| PATCH | `/v1/tasks/{id}` | Set `status` |
| DELETE | `/v1/tasks/{id}` | Remove a task, its members and its messages (family; or the agent that made it, while no other agent wrote in it) |
| POST | `/v1/tasks/{id}/members` | Add `agent_id` with a `role` (family, or the agent that made the task); returns the orb |
| DELETE | `/v1/tasks/{id}/members/{agent_id}` | Leave, or remove a member; returns the orb |
| GET | `/v1/tasks/{id}/orb` | Orb data for one task |
| GET | `/v1/orbs[?include_closed=1]` | Orb data for all open tasks |
| POST | `/v1/messages` | Send a message |

Errors are JSON `{"error": "..."}`, with 400 for bad input, 401 for a bad
token, 403 for acting as someone else, 404 for unknown ids, 405 for a wrong method, 409 for a duplicate task or one that others wrote in,
413 for oversized requests, 429 for too many messages, tasks or wrong tokens, 507 when the board is full.

## Example: an agent joins in and reports

```bash
T=$MAHIKI_BRIDGE_TOKEN; B=http://127.0.0.1:8787
H="Authorization: Bearer $T"; J="Content-Type: application/json"
curl -s -H "$H" -H "$J" -d '{"id":"ag_builder","name":"Builder","role":"builder"}' $B/v1/agents   # note its "token"
A="Authorization: Bearer agt_..."   # the agent's own token
curl -s -H "$H" -H "$J" -d '{"id":"tk_login","label":"Build login"}' $B/v1/tasks
curl -s -H "$H" -H "$J" -d '{"agent_id":"ag_builder","role":"builder"}' $B/v1/tasks/tk_login/members
curl -s -H "$A" -H "$J" -d '{"state":"working","activity":"writing tests"}' $B/v1/agents/ag_builder/heartbeat
curl -s -H "$H" $B/v1/tasks/tk_login/orb
```

Agents must heartbeat again within the TTL (90 s by default), or the orb stops
counting them. Send a heartbeat every 30 s while working.

## Decisions I made (defaults, change freely)

- **Each agent has its own token.** The first version shared one, so any agent could speak as another or mark a "stop"
  message as read. An attack run showed that, and it was changed.
- **Pull-based inbox, not push.** Agents poll the inbox. Push (SSE or WebSocket)
  is in NOT_BUILT. Polling every 10 to 30 s is enough for this scale.
- **Heartbeat TTL 90 s.** Long enough to survive a slow model turn, short
  enough that a dead agent drops off the orb within two minutes.
- **Orb counts `working` only.** `waiting`, `blocked` and `idle` members are
  shown on the orb but do not count as active.

## NOT_BUILT

Deferred on purpose. Nothing here is wired into the Mahiki app yet.

- The UI for the orb (user will supply).
- Signed messages.
- Push delivery (SSE, WebSocket) instead of polling.
- Task dependencies, locks, and automatic task assignment.
- A2A protocol endpoints (agent card at `/.well-known/agent-card.json`, JSON-RPC
  or HTTP+JSON bindings). The bridge can be wrapped later.
- MCP server wrapper, so threads can call the bridge as tools.
- Rust gateway version (later phase per project memory).
- Tailscale or other network setup. Documented, not automated.
- Backup of `mahiki_bridge.db`. Use the existing backup feature later.

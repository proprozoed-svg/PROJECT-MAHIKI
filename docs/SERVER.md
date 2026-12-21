# Server plan: one server-grade PC (PLAN ONLY)

> Status: **plan, not built.** Nothing in this file runs yet. The backend today
> runs as a local process started by hand (`python3 -m mahiki --web`, localhost only).
> Every value below is a starting choice to test, not a tested setup.

## Goal

One server-grade PC runs the Mahiki backend and the local model server. Each user
has a name and their own data folder. Laptops, phones and tablets connect over the
home network. Models never leave the box.

## Layout

| Piece | Where | Notes |
|---|---|---|
| Backend (`mahiki`) | `/opt/mahiki` (Linux) | Stdlib Python, no install step beyond Python 3.11+ |
| Data per user | `/var/lib/mahiki/<user>/` | `tasks.db`, `memory.db`, `audit.jsonl`, `RULES.md`, `skills/`, `sandbox/` |
| Local model server | Ollama, `127.0.0.1:11434` | Not exposed to the network |
| Backend HTTP | `127.0.0.1:8765` | Behind a reverse proxy only |
| Reverse proxy with TLS | `:8443` on the LAN | Required before any non-localhost access |

Set `MAHIKI_HOME=/var/lib/mahiki/<user>` per user. This is already how the code
picks its data folder, so users do not share tasks or memory.

## Service file (draft, untested)

```ini
# /etc/systemd/system/mahiki@.service  (draft)
[Unit]
Description=MAHIKI backend for %i
After=network-online.target

[Service]
User=mahiki
Environment=MAHIKI_HOME=/var/lib/mahiki/%i
WorkingDirectory=/opt/mahiki
ExecStart=/usr/bin/python3 -m mahiki --web
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/mahiki/%i

[Install]
WantedBy=multi-user.target
```

Open question: `--web` binds localhost only today. A LAN setup needs either the
reverse proxy above or a reviewed bind option. Do not change the bind address
without a security review (blueprint Gate 5 applies).

## Ports

- `8443` (LAN, TLS): reverse proxy to the backend.
- `8765` (localhost): backend.
- `11434` (localhost): Ollama.
- Everything else: closed by the firewall.

## Backups

- Nightly: `sqlite3 tasks.db ".backup ..."` and the same for `memory.db`, so a live
  write does not corrupt the copy. Copy `audit.jsonl` and `RULES.md` too.
- Encrypt backups before they leave the machine.
- Keep 7 daily and 4 weekly copies. Delete old copies on schedule.
- Restore test: once a month, restore to a scratch folder and run the test suite.
- Blueprint Gate 4 says deleted memory must also leave backups after rotation. Test it.

## Users

- Each user gets a name and a data folder. Creating a user is a manual step for now.
- No login, token or password system exists yet. Until one does, only the local
  machine and an allow-listed LAN address may reach the proxy.
- Plan: one token per device, stored in the OS keychain, revocable from the server.

## Steps to build (in order, each with a pass/fail check)

1. Run the backend as a service under one test user; pass = restarts after a kill.
2. Put the reverse proxy with TLS in front; pass = a phone on the LAN loads the UI.
3. Per-user folders and token auth; pass = user A cannot read user B's tasks.
4. Nightly encrypted backup and a monthly restore test; pass = a restored copy passes the tests.
5. Move the model server behind the same service manager; pass = model restarts on failure.

## Not in this plan

- Remote access from outside the home network.
- Multi-server or cloud hosting.
- OS-level launcher or boot screen for the Galaxy J6 (on hold by owner).

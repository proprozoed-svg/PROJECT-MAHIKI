# Mahiki device agent

A small agent that runs on one device (PC, laptop, or the phone via Termux) so the
Mahiki server can read and edit files there and run commands, through the agent bridge
(`../bridge`). Stdlib Python only. The device connects out to the bridge and polls it,
so it needs no open port and works behind home NAT or Tailscale.

## What it can do (v1)

| Op | Tier | What happens |
|---|---|---|
| `list_dir`, `read_file` | 0 | Runs at once, inside the allowed folders. Reads up to 256 KB of UTF-8 text. |
| `write_file`, `edit_file` | 1 | Runs at once inside the allowed folders. The old file is copied to `state/backups/` first. Edit needs `old` to match exactly once. |
| `run_command` | 2 | Argv list only (no shell). Creates a pending approval. Runs only after a person approves that exact command and folder. Single use, 120 s timeout, 64 KB output cap. |

Always refused: paths outside the allowed folders (symlinks are resolved, so a link
out of a folder is refused), the agent's own state folder, secret-looking files
(`.env*`, `id_rsa*`, `*.pem`, `*.key`, `credentials*`, `.ssh/`, `.aws/`, ...), and
tools such as `sudo`, `su`, `ssh`, `dd`, `shutdown`, `chmod`, `systemctl`.

## Flow for a command

1. Builder agent sends `request` with `{"op":"run_command","argv":[...],"cwd":...}`.
2. Device replies `pending_approval` with an `approval_id`.
3. A person on the device runs `python -m mahiki_device approve <id>` (or `deny`).
4. Builder sends the same request again with `approval_id`. The device checks the
   HMAC signature, the same requester, and that the folder is still allowed, then runs it once.

## Run it

```bash
export MAHIKI_BRIDGE_TOKEN=...            # same secret as the bridge, 16+ characters
cd device
python3 -m mahiki_device init --state ~/.mahiki-device --roots ~/Documents ~/Projects --name "Laptop"
python3 -m mahiki_device run --state ~/.mahiki-device --bridge http://127.0.0.1:8787
python3 -m mahiki_device pending --state ~/.mahiki-device
python3 -m mahiki_device approve ap_xxxxxxxx --state ~/.mahiki-device
```

Tests: `cd device && PYTHONPATH=. python3 -m unittest discover -s tests` (20 tests, including a
live bridge on a local port).

## Request format

Send with `POST /v1/messages`:

```json
{"from_agent": "ag_builder", "to_agent": "dev_1a2b3c4d", "kind": "request",
 "body": {"op": "edit_file", "path": "~/Projects/app/README.md", "old": "v1", "new": "v2"}}
```

Replies come back as `kind: "result"` with `body.ok` and `body.data` or `body.error`.

## Per-device reality

| Device | Works now | Notes |
|---|---|---|
| Windows PC / Linux / macOS laptop | Yes, Python 3.10+ | Paths and `cwd` use the OS form. Tested on Linux here; Windows and macOS not run yet. |
| Galaxy J6 (Android) via Termux | Planned, not tested | Termux (F-Droid build) runs Python with no root. Use `termux-setup-storage` for `~/storage/shared`, `termux-wake-lock` and a Termux:Boot script to restart. Galaxy J6 Android version and Termux minimum need checking on the phone. 4 GB RAM is enough for this agent. |
| Phone as a control target (open apps, tap) | No | See NOT_BUILT. |

## NOT_BUILT

- **Controlling other apps or tapping the screen on Android.** Needs an AccessibilityService
  (a real Android app, not Termux) or Shizuku with a one-time wireless-debugging pairing. Not built.
- **Root-only actions** (system folders, other apps' private data, changing settings). Not
  possible without root, and not planned.
- **Binary files, folders copy/move/delete.** v1 reads and writes UTF-8 text only and never
  deletes. Delete and move need their own tier and approval.
- **Push notifications to the phone for approvals.** Approval is on the device now. A phone
  approval button needs the notifier (PR #18) and a signed approval channel.
- **Key isolation.** The approval key is a file in the agent's state folder, readable by any
  process running as the same user. A same-user process could forge an approval. Fix needs OS
  separation (a second user or keyring with a prompt). Until then: keep the agent's
  folders narrow and don't give untrusted agents the device's OS user.
- **Sender allow-list.** Any agent with the bridge token can send requests to a device. The
  gates limit what they can do, but a per-device sender list is not built.
- **Windows service / launchd / systemd units.** Run it in a terminal or start it yourself.
- **Live tests on a real phone or on Windows/macOS.** Not run from here.

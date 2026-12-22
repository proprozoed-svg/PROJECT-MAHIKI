"""Device CLI.

  python -m mahiki_device init --state ~/.mahiki-device --roots ~/Documents --name "Laptop"
  python -m mahiki_device run --state ~/.mahiki-device --bridge http://127.0.0.1:8787
  python -m mahiki_device pending --state ~/.mahiki-device
  python -m mahiki_device approve ap_xxxx --state ~/.mahiki-device
  python -m mahiki_device deny ap_xxxx --state ~/.mahiki-device

The bridge token comes from MAHIKI_BRIDGE_TOKEN, never from a flag.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

from .agent import BridgeClient, DeviceAgent
from .approvals import ApprovalStore
from .files import FileOps


def _state(path: str) -> Path:
    return Path(os.path.expanduser(path))


def _load(args):
    state = _state(args.state)
    return state, json.loads((state / "config.json").read_text())


def cmd_init(args) -> int:
    state = _state(args.state)
    state.mkdir(parents=True, exist_ok=True)
    roots = [os.path.realpath(os.path.expanduser(r)) for r in args.roots]
    for r in roots:
        if not os.path.isdir(r):
            print(f"not a folder: {r}", file=sys.stderr)
            return 2
    config = {"device_id": args.device_id or "dev_" + secrets.token_hex(4),
              "name": args.name, "roots": roots, "bridge": args.bridge}
    (state / "config.json").write_text(json.dumps(config, indent=2))
    ApprovalStore(str(state)).ensure()
    print(json.dumps(config, indent=2))
    return 0


def cmd_run(args) -> int:
    state, config = _load(args)
    token = os.environ.get("MAHIKI_BRIDGE_TOKEN", "")
    if len(token) < 16:
        print("Set MAHIKI_BRIDGE_TOKEN (at least 16 characters).", file=sys.stderr)
        return 2
    agent = DeviceAgent(BridgeClient(args.bridge or config["bridge"], token), config["device_id"],
                        config["name"], FileOps(config["roots"], str(state)),
                        ApprovalStore(str(state)), str(state))
    agent.run_forever()
    return 0


def cmd_pending(args) -> int:
    state, _ = _load(args)
    for rec in ApprovalStore(str(state)).list_pending():
        print(f"{rec['id']}  cwd={rec['cwd']}  argv={json.dumps(rec['argv'])}  from={rec['requester']}")
    return 0


def cmd_approve(args) -> int:
    state, _ = _load(args)
    try:
        ApprovalStore(str(state)).approve(args.approval_id)
    except (KeyError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"approved {args.approval_id} (single use)")
    return 0


def cmd_deny(args) -> int:
    state, _ = _load(args)
    ApprovalStore(str(state)).deny(args.approval_id)
    print(f"denied {args.approval_id}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mahiki_device")
    sub = p.add_subparsers(dest="command", required=True)

    i = sub.add_parser("init")
    i.add_argument("--state", required=True)
    i.add_argument("--roots", nargs="+", required=True)
    i.add_argument("--name", required=True)
    i.add_argument("--bridge", default="http://127.0.0.1:8787")
    i.add_argument("--device-id", default=None)
    i.set_defaults(fn=cmd_init)

    r = sub.add_parser("run")
    r.add_argument("--state", required=True)
    r.add_argument("--bridge", default=None)
    r.set_defaults(fn=cmd_run)

    s = sub.add_parser("pending")
    s.add_argument("--state", required=True)
    s.set_defaults(fn=cmd_pending)
    for name, fn in (("approve", cmd_approve), ("deny", cmd_deny)):
        s = sub.add_parser(name)
        s.add_argument("approval_id")
        s.add_argument("--state", required=True)
        s.set_defaults(fn=fn)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())

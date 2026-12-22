"""Run the bridge: ``python -m mahiki_bridge serve --db bridge.db``.

The token comes from the MAHIKI_BRIDGE_TOKEN environment variable so it never
lands in shell history or the process list.
"""

from __future__ import annotations

import argparse
import os
import sys

from .core import DEFAULT_TTL, Bridge
from .server import build_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mahiki_bridge")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the HTTP bridge")
    serve.add_argument("--db", default="mahiki_bridge.db", help="SQLite file path")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    serve.add_argument("--ttl", type=float, default=DEFAULT_TTL,
                       help="seconds without a heartbeat before an agent counts as not live")
    args = parser.parse_args(argv)

    token = os.environ.get("MAHIKI_BRIDGE_TOKEN", "")
    if len(token) < 16:
        print("Set MAHIKI_BRIDGE_TOKEN to a secret of at least 16 characters.", file=sys.stderr)
        return 2
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("Warning: bridge is reachable beyond this machine. Use a private network such as "
              "Tailscale, never a public port.", file=sys.stderr)

    bridge = Bridge(args.db, ttl=args.ttl)
    server = build_server(bridge, token, args.host, args.port)
    print(f"mahiki bridge on http://{args.host}:{args.port} (db: {args.db})", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        bridge.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

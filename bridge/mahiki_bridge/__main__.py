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

MIN_TOKEN = 32  # wrong tokens do not lock anyone out, so the token must be too long to guess
MIN_DIFFERENT = 8  # different characters; even 32 random hex digits have more, nearly always


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mahiki_bridge")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the HTTP bridge")
    serve.add_argument("--db", default="mahiki_bridge.db", help="SQLite file path")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    serve.add_argument("--ttl", type=float, default=DEFAULT_TTL,
                       help="seconds without a heartbeat before an agent counts as not live")
    serve.add_argument("--accept-plain-http", action="store_true",
                       help="allow a --host other than this machine; only for a private network such as Tailscale")
    args = parser.parse_args(argv)

    token = os.environ.get("MAHIKI_BRIDGE_TOKEN", "")
    if len(token) < MIN_TOKEN or len(set(token)) < MIN_DIFFERENT or not token.isprintable() or " " in token:
        print(f"Set MAHIKI_BRIDGE_TOKEN to a random secret of at least {MIN_TOKEN} characters, without spaces. To make one:\n"
              "  python3 -c 'import secrets;print(secrets.token_urlsafe(32))'", file=sys.stderr)
        return 2
    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.accept_plain_http:
        print("Refusing to start: the bridge speaks plain HTTP, so on a shared network others could read the "
              "token. If this address is on a private network such as Tailscale, add --accept-plain-http.",
              file=sys.stderr)
        return 2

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

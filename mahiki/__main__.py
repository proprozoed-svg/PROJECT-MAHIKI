"""Run MAHIKI.

    python -m mahiki adduser NAME            create a named user; prints the key once
    python -m mahiki reset-key NAME          admin: new key for a lost key; ends their sessions
    python -m mahiki serve                   API server at http://127.0.0.1:8765
    python -m mahiki serve --host ADDR --tls-cert CERT --tls-key KEY
    python -m mahiki serve --host ADDR --accept-plain-http   (plain HTTP on a network: loud warning)
    python -m mahiki chat --user NAME        terminal chat; key from MAHIKI_KEY or a prompt
    python -m mahiki kill on|off|status      global background kill switch (local command line only)
    python -m mahiki export --user NAME --out FILE.zip     one user's data (needs that user's key)
    python -m mahiki backup --to FOLDER [--keep N] [--encrypt]   whole data folder, verified
    python -m mahiki restore FILE [--overwrite]            restore a backup; refuses to overwrite by default

Data lives in MAHIKI_HOME (default ~/.mahiki). Each user has their own folder under users/.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from .models import build_models
from .service import ApiError, Service


def default_home() -> Path:
    return Path(os.environ.get("MAHIKI_HOME", Path.home() / ".mahiki"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mahiki")
    sub = parser.add_subparsers(dest="cmd")
    add = sub.add_parser("adduser", help="create a named user")
    add.add_argument("name")
    reset = sub.add_parser("reset-key", help="admin: new key for a user; ends their sessions")
    reset.add_argument("name")
    serve = sub.add_parser("serve", help="run the local API server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--tls-cert", default=os.environ.get("MAHIKI_TLS_CERT"), help="TLS certificate file (PEM)")
    serve.add_argument("--tls-key", default=os.environ.get("MAHIKI_TLS_KEY"), help="TLS private key file (PEM)")
    serve.add_argument("--accept-plain-http", action="store_true",
                       help="I accept plain HTTP on my network (needed for a non-loopback --host without TLS)")
    kill = sub.add_parser("kill", help="background kill switch: on stops all tasks, off releases it")
    kill.add_argument("state", choices=["on", "off", "status"])
    chat = sub.add_parser("chat", help="terminal chat for one user")
    chat.add_argument("--user", required=True)
    export = sub.add_parser("export", help="one user's data as a zip (needs that user's key)")
    export.add_argument("--user", required=True)
    export.add_argument("--out", required=True, help="new file to write; an existing file is never replaced")
    backup = sub.add_parser("backup", help="back up the whole data folder to a new verified zip")
    backup.add_argument("--to", required=True, help="folder to write the backup into")
    backup.add_argument("--keep", type=int, default=None, help="keep only the newest N backups in that folder")
    backup.add_argument("--encrypt", action="store_true",
                        help="encrypt with a passphrase (MAHIKI_BACKUP_PASSPHRASE or a prompt)")
    restore = sub.add_parser("restore", help="restore a backup into the data folder")
    restore.add_argument("archive")
    restore.add_argument("--overwrite", action="store_true",
                         help="allow replacing existing data; the old folder is moved aside, not deleted")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.cmd is None:
        build_parser().print_help()
        return 0
    if args.cmd in ("backup", "restore"):  # no Service here: it would create files in the data folder
        return _run_backup(args)
    service = Service(default_home(), build_models())
    try:
        return _run(service, args)
    except ApiError as exc:
        print(exc.message)
        return 1
    finally:
        service.close()


def _passphrase(confirm: bool) -> str:
    given = os.environ.get("MAHIKI_BACKUP_PASSPHRASE")
    if given:
        return given
    first = getpass.getpass("backup passphrase: ")
    if confirm and getpass.getpass("repeat passphrase: ") != first:
        from .backup import BackupError

        raise BackupError("the two passphrases do not match")
    return first


def _run_backup(args: argparse.Namespace) -> int:
    from .backup import RestoreRefused, BackupError, create_backup, restore_backup

    home = default_home()
    try:
        if args.cmd == "backup":
            passphrase = _passphrase(confirm=True) if args.encrypt else None
            out = create_backup(home, args.to, keep=args.keep, passphrase=passphrase)
            print(f"Backup written and verified: {out}")
            return 0
        passphrase = os.environ.get("MAHIKI_BACKUP_PASSPHRASE")
        if passphrase is None and _is_encrypted(Path(args.archive)):
            passphrase = _passphrase(confirm=False)
        aside = restore_backup(args.archive, home, passphrase=passphrase, overwrite=args.overwrite)
    except RestoreRefused as exc:
        print(exc)
        return 2
    except BackupError as exc:
        print(f"Backup problem: {exc}")
        return 1
    print(f"Restored into {home}.")
    if aside is not None:
        print(f"The old data folder was moved to {aside} (not deleted).")
    return 0


def _is_encrypted(path: Path) -> bool:
    from .backup import MAGIC

    try:
        with path.open("rb") as fh:
            return fh.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def _run_export(service: Service, args: argparse.Namespace) -> int:
    from .export import write_export

    key = os.environ.get("MAHIKI_KEY") or getpass.getpass("key: ")
    try:
        session = service.login(args.user, key)  # the key proves whose data this is
    except ApiError as exc:
        print(exc.message)
        return 1
    user = service.users.get(session["user"]["id"])
    try:
        data, manifest = service.export_user(user)
        path = write_export(args.out, data)
    except FileExistsError as exc:
        print(exc)
        return 1
    finally:
        service.logout(session["token"])
    print(f"Export written: {path} ({len(data)} bytes). Counts: {manifest['counts']}")
    return 0


def _run(service: Service, args: argparse.Namespace) -> int:
    if args.cmd == "export":
        return _run_export(service, args)
    if args.cmd == "adduser":
        created = service.create_user(args.name)
        print(f"Created user {created['user']['name']}.")
        print(f"Key (shown once, keep it safe): {created['key']}")
        return 0
    if args.cmd == "reset-key":
        done = service.reset_key(args.name)
        print(f"New key for {done['user']['name']} (shown once; old key and sessions no longer work):")
        print(done["key"])
        return 0
    if args.cmd == "kill":
        if args.state == "on":
            status = service.kill_set_global(True, "local command line")
            print(f"Kill switch ON. {status.get('cancelled', 0)} active tasks cancelled.")
        elif args.state == "off":
            service.kill_set_global(False, "local command line")
            print("Kill switch OFF. Cancelled tasks stay cancelled; new tasks can be created.")
        else:
            status = service.kill_status()
            print("Kill switch " + ("ON" if status["engaged"] else "off"))
        return 0
    if args.cmd == "serve":
        from .api import make_server, plain_http_warning

        if bool(args.tls_cert) != bool(args.tls_key):
            print("Give both --tls-cert and --tls-key, or neither.")
            return 2
        tls = (args.tls_cert, args.tls_key) if args.tls_cert else None
        admin_key = os.environ.get("MAHIKI_ADMIN_KEY") or None
        try:
            server = make_server(service, args.host, args.port, tls=tls,
                                 accept_plain_http=args.accept_plain_http, admin_key=admin_key)
        except ValueError as exc:
            print(f"Refusing to start: {exc}.")
            return 2
        scheme = "https" if tls else "http"
        reason = "tls" if tls else ("plain http, accepted by flag" if args.accept_plain_http else "loopback only")
        service.auth_journal.append("server", "server_started", reason=reason)
        recovered = service.worker.recover()  # only the server recovers tasks, and only expired leases
        if recovered:
            print(f"Recovered {recovered} background task step(s) left by an earlier run.")
        service.worker.start()
        warning = plain_http_warning(args.host, tls is not None)
        if warning:
            print("=" * 72)
            print(warning)
            print("=" * 72)
        print(f"MAHIKI API: {scheme}://{args.host}:{server.server_address[1]}/api/v1  (Ctrl+C to stop)")
        print("HTTP user creation is " + ("on (admin key set)." if admin_key else "off (no MAHIKI_ADMIN_KEY)."))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    return _chat(service, args.user)


def _chat(service: Service, name: str) -> int:
    key = os.environ.get("MAHIKI_KEY") or getpass.getpass("key: ")
    try:
        session = service.login(name, key)
    except ApiError as exc:
        print(exc.message)
        return 1
    user = service.users.get(session["user"]["id"])
    print("MAHIKI terminal chat. Empty line to quit.")
    while True:
        try:
            line = input(f"{user.name}> ")
        except EOFError:
            return 0
        if not line.strip():
            return 0
        reply = service.chat(user, line)
        print(f"mahiki> {reply['text']}  [{reply['state']}, {reply['specialist']}]")
        for step in reply["plan"]:
            print(f"   plan {step}")
        for check in reply["checks"]:
            print(f"   {check}")


if __name__ == "__main__":
    sys.exit(main())

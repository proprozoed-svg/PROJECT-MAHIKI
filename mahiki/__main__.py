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
    python -m mahiki backup verify FILE_OR_FOLDER          check existing backups (writes nothing)
    python -m mahiki restore FILE [--check|--overwrite]    restore; --check is a dry run; no overwrite by default
    python -m mahiki schedule-backup --to FOLDER [--time HH:MM] [--every daily|weekly]   prints a scheduler entry
    python -m mahiki task templates          ready-made tasks, no JSON needed
    python -m mahiki task new --user NAME TEMPLATE [--app APP] [--real]

Data lives in MAHIKI_HOME (default ~/.mahiki). Each user has their own folder under users/.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from .desktop_x11 import ConfigError, build_desktop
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
    task = sub.add_parser("task", help="background tasks from ready-made templates")
    tsub = task.add_subparsers(dest="task_cmd")
    tsub.add_parser("templates", help="list the templates")
    tnew = tsub.add_parser("new", help="create a task from a template")
    tnew.add_argument("template")
    tnew.add_argument("--user", required=True, help="your name (you sign in with your key)")
    tnew.add_argument("--app", help="the app name, as mapped in desktop.json")
    tnew.add_argument("--real", action="store_true", help="really run it (default is dry run)")
    kill = sub.add_parser("kill", help="background kill switch: on stops all tasks, off releases it")
    kill.add_argument("state", choices=["on", "off", "status"])
    chat = sub.add_parser("chat", help="terminal chat for one user")
    chat.add_argument("--user", required=True)
    sub.add_parser("doctor", help="check the data folder, server key and restore state (changes nothing)")
    sub.add_parser("sign-journals", help="once after an upgrade: sign journal heads whose chains check out")
    sched = sub.add_parser("schedule-backup", help="print a cron, launchd and Task Scheduler entry (prints only)")
    sched.add_argument("--to", required=True, help="folder the scheduled backups go into")
    sched.add_argument("--keep", type=int, default=14, help="keep the newest N backups (default 14)")
    sched.add_argument("--time", default="02:30", help="HH:MM, 24-hour clock (default 02:30)")
    sched.add_argument("--every", choices=["daily", "weekly"], default="daily")
    export = sub.add_parser("export", help="one user's data as a zip (needs that user's key)")
    export.add_argument("--user", required=True)
    export.add_argument("--out", required=True, help="new file to write; an existing file is never replaced")
    backup = sub.add_parser("backup", help="back up the whole data folder; or: backup verify PATH")
    backup.add_argument("words", nargs="*", help="'verify PATH' checks an existing backup file or folder")
    backup.add_argument("--to", help="folder to write the backup into")
    backup.add_argument("--keep", type=int, default=None, help="keep only the newest N backups in that folder")
    backup.add_argument("--offsite", help="also copy the backup into this existing folder, e.g. a mounted drive; "
                                          "the copy is checked by SHA-256 and verification")
    backup.add_argument("--offsite-same-disk", action="store_true",
                        help="allow --offsite on the same disk as the local backup (not a real offsite copy)")
    backup.add_argument("--key-file", help="the server key file (default: backup.key in the data folder)")
    backup.add_argument("--encrypt", action="store_true",
                        help="encrypt with a passphrase (MAHIKI_BACKUP_PASSPHRASE or a prompt)")
    restore = sub.add_parser("restore", help="restore a backup into the data folder")
    restore.add_argument("archive")
    restore.add_argument("--key-file", help="the server key file, needed when the data folder has none")
    restore.add_argument("--check", action="store_true",
                         help="dry run: list what would change in the data folder; writes nothing")
    restore.add_argument("--overwrite", action="store_true",
                         help="allow replacing existing data; the old folder is moved aside, not deleted")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.cmd is None:
        build_parser().print_help()
        return 0
    if args.cmd == "schedule-backup":
        return _run_schedule(args)
    if args.cmd in ("backup", "restore"):  # no Service here: it would create files in the data folder
        return _run_backup(args)
    if args.cmd == "doctor":
        return _run_doctor(default_home())
    if args.cmd == "sign-journals":
        return _run_sign_journals(default_home())
    home = default_home()
    from .serverlock import DataLock, LockHeld, startup_problem

    problem = startup_problem(home)  # any command that opens the data folder waits for a finished restore
    if problem:
        print(f"Refusing to start: {problem}")
        return 2
    lock = None
    if args.cmd == "serve":  # one server or restore per data folder; checked before anything is opened
        try:
            lock = DataLock(home).acquire()
        except LockHeld as exc:
            print(f"Refusing to start: {exc}.")
            return 2
    try:
        try:
            backend, dry_run, desktop_reason = build_desktop(home / "desktop.json")
        except ConfigError as exc:
            print(f"Refusing to start: {exc}.")
            return 2
        from .backup import load_key

        # The server key signs every journal head (created on first start, kept outside the data folder).
        service = Service(home, build_models(), desktop_backend=backend, desktop_dry_run=dry_run,
                          journal_key=load_key(None, create=True))
        service.desktop_reason = desktop_reason
        try:
            return _run(service, args)
        except ApiError as exc:
            print(exc.message)
            return 1
        finally:
            service.close()
    finally:
        if lock is not None:
            lock.release()


def _passphrase(confirm: bool) -> str:
    given = os.environ.get("MAHIKI_BACKUP_PASSPHRASE")
    if given:
        return given
    first = getpass.getpass("backup passphrase: ")
    if confirm and getpass.getpass("repeat passphrase: ") != first:
        from .backup import BackupError

        raise BackupError("the two passphrases do not match")
    return first


def _encrypted_passphrase(paths: list[Path]) -> str | None:
    """The env passphrase, or a prompt when an archive is encrypted and no env value is set."""
    passphrase = os.environ.get("MAHIKI_BACKUP_PASSPHRASE")
    if passphrase is None and any(_is_encrypted(p) for p in paths if p.is_file()):
        passphrase = _passphrase(confirm=False)
    return passphrase


def _run_backup(args: argparse.Namespace) -> int:
    from .backup import BackupError, RestoreRefused, apply_retention, create_backup, restore_backup
    from .backup import plan_restore, verify_backups

    home = default_home()
    try:
        key = _key_arg(args.key_file)
        if args.cmd == "backup":
            if args.words[:2] == ["key", "export"] and len(args.words) == 2:
                from .backup import key_path, load_key

                load_key(None)  # fails with a clear message when there is no key
                print("Server backup key (keep it somewhere safe; without it backups cannot be checked):")
                print(load_key(None).hex())
                print(f"Stored at: {key_path()}")
                return 0
            if args.words:
                if args.words[0] != "verify" or len(args.words) != 2:
                    print("usage: python -m mahiki backup --to FOLDER [--keep N] [--encrypt]")
                    print("       python -m mahiki backup verify FILE_OR_FOLDER")
                    return 2
                target = Path(args.words[1])
                results = verify_backups(target, _encrypted_passphrase([target]), key=key, home=home)
                for name, ok, message in results:
                    print(f"{'OK  ' if ok else 'FAIL'} {name}" + ("" if ok else f": {message}"))
                failed = sum(1 for _, ok, _ in results if not ok)
                print(f"{len(results) - failed} of {len(results)} backup(s) verified.")
                return 0 if failed == 0 else 1
            if not args.to:
                print("Give --to FOLDER to make a backup, or 'verify PATH' to check one.")
                return 2
            passphrase = _passphrase(confirm=True) if args.encrypt else None
            notes: list[str] = []
            out = create_backup(home, args.to, keep=args.keep, passphrase=passphrase, report=notes, key=key)
            for note in notes:
                print(f"Note: {note}")
            print(f"Backup written and verified: {out}")
            if args.offsite:
                from .backup import copy_offsite

                try:
                    copy = copy_offsite(out, args.offsite, keep=args.keep, passphrase=passphrase, home=home,
                                        key=key, same_disk_ok=args.offsite_same_disk)
                except BackupError as exc:
                    print(f"Offsite copy failed; the local backup is kept. {exc}")
                    return 1
                print(f"Offsite copy written and checked by SHA-256: {copy}")
            return 0
        archive = Path(args.archive)
        passphrase = _encrypted_passphrase([archive])
        if args.check:
            plan = plan_restore(archive, home, passphrase=passphrase, key=key)
            _print_plan(plan)
            return 0
        aside = restore_backup(archive, home, passphrase=passphrase, overwrite=args.overwrite, key=key)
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


def _run_sign_journals(home: Path) -> int:
    """Sign the heads of journals written before signing. Refuses any journal whose chain does not match
    its head, and never signs a head that is already signed. Needs the server stopped."""
    from .backup import load_key
    from .journal import Journal, JournalError
    from .serverlock import DataLock, LockHeld

    try:
        lock = DataLock(home).acquire()
    except LockHeld as exc:
        print(f"Not done: {exc}. Stop the server first.")
        return 1
    key = load_key(None, create=True)
    paths = [home / "auth.jsonl", *sorted((home / "users").glob("*/journal.jsonl"))]
    failed = 0
    try:
        for path in paths:
            if not path.is_file():
                continue
            try:
                Journal(path, key, adopt=True)
                print(f"OK   {path.relative_to(home).as_posix()}")
            except JournalError as exc:
                failed += 1
                print(f"FAIL {path.relative_to(home).as_posix()}: {exc}")
    finally:
        lock.release()
    print("All journal heads are signed." if not failed else f"{failed} journal(s) need a look; nothing was signed for them.")
    return 0 if not failed else 1


def _run_doctor(home: Path) -> int:
    """Read-only checks. Prints a warning for each thing a person must act on."""
    from .backup import key_path, reset_log_path
    from .serverlock import marker_path

    warnings = 0
    print(f"Data folder: {home} ({'found' if home.is_dir() else 'missing: the first start will create it'})")
    key = key_path()
    if key.is_file() and key.stat().st_size == 32:
        print(f"Server backup key: present at {key}")
    else:
        warnings += 1
        print(f"WARNING server backup key: missing at {key}. The next backup makes one. Old backups cannot be "
              "checked without the key that signed them.")
    if marker_path(home).is_file():
        warnings += 1
        print(f"WARNING a restore did not finish ({marker_path(home).name} is there). Check the folder first.")
    else:
        print("Restore state: nothing unfinished")
    print(f"Key-reset log: {'present' if reset_log_path().is_file() else 'none yet'} ({reset_log_path()})")
    print("All checks passed." if not warnings else f"{warnings} warning(s) above.")
    return 0


def _key_arg(path: str | None) -> bytes | None:
    """The server key from --key-file. None means: use backup.key in the data folder."""
    if path is None:
        return None
    from .backup import BackupError

    data = Path(path).read_bytes()
    if len(data) != 32:
        raise BackupError(f"{path} is not a 32-byte server key; nothing done")
    return data


def _print_plan(plan: dict) -> None:
    """Dry run output. Lists paths only, never file contents."""
    limit = 20

    def show(title: str, items: list[str]) -> None:
        print(f"{title}: {len(items)}")
        for item in items[:limit]:
            print(f"    {item}")
        if len(items) > limit:
            print(f"    ... and {len(items) - limit} more")

    print(f"Dry run for {plan['home']}. Nothing was written.")
    show("Would add", plan["new"])
    show("Would replace", plan["changed"])
    show("Unchanged", plan["same"])
    show("Only in the data folder (moved aside with --overwrite)", plan["only_in_home"])
    if plan["home_has_data"]:
        print("A real restore would be refused: the data folder has data. Add --overwrite to restore.")
    else:
        print("A real restore would go ahead: the data folder is empty or missing.")


def _run_schedule(args: argparse.Namespace) -> int:
    from .schedule import render_all

    repo = Path(__file__).resolve().parents[1]
    home = os.environ.get("MAHIKI_HOME")
    try:
        entries = render_all(sys.executable, repo, args.to, args.keep, args.time, args.every, home)
    except ValueError as exc:
        print(exc)
        return 2
    print("Copy one entry. Nothing was installed or run. Scheduled backups are not encrypted.")
    for title, text in entries.items():
        print(f"\n# {title}\n{text}")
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
        data, manifest = service.export_user(user, key, "local")
        path = write_export(args.out, data)
    except ApiError as exc:
        print(exc.message)
        return 1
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
    if args.cmd == "task":
        return _task(service, args)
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
        print(f"Desktop tools: {service.desktop_reason}")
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


def _task(service: Service, args: argparse.Namespace) -> int:
    from .templates import TEMPLATES, build_body

    if args.task_cmd in (None, "templates"):
        for name, info in TEMPLATES.items():
            print(f"{name:20} {info['about']}")
        print("\nExample: python -m mahiki task new --user NAME open-app-and-list --app Editor")
        return 0
    try:
        body = build_body(args.template, args.app, args.real)
    except (KeyError, ValueError) as exc:
        print(str(exc.args[0]) if exc.args else str(exc))
        return 2
    key = os.environ.get("MAHIKI_KEY") or getpass.getpass("key: ")
    try:
        session = service.login(args.user, key)
    except ApiError as exc:
        print(exc.message)
        return 1
    user = service.users.get(session["user"]["id"])
    try:
        task = service.create_task(user, body)
    except ApiError as exc:
        print(exc.message)
        return 1
    mode = "real run" if not task["dry_run"] else "dry run (nothing is opened)"
    print(f"Task {task['id']} created: {task['goal']} [{mode}]")
    print("Check it with the API: GET /api/v1/tasks/" + task["id"])
    return 0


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

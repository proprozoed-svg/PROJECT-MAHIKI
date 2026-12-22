"""Run MAHIKI.

    python -m mahiki init [--name NAME]      first run: first user, Ollama check, next steps
    python -m mahiki adduser NAME            create a named user; prints the key once
    python -m mahiki reset-key NAME          admin: new key for a lost key; ends their sessions
    python -m mahiki rotate-admin-key        admin: new admin key; the old one stops working at once
    python -m mahiki users                   list users and whether they are disabled
    python -m mahiki doctor [--check-ollama]  read-only check of this machine's setup: PASS, WARN, FAIL with fixes
    python -m mahiki init --guided [--dry-run]  plain-question setup: folder, admin key file, first user, TLS
    python -m mahiki models [set TASK MODEL]    which local model each task uses, route health, save a model
    python -m mahiki disable NAME            admin: user cannot log in; their sessions end now; data kept
    python -m mahiki enable NAME             admin: user can log in again
    python -m mahiki delete-user NAME [--finish]   admin: delete a user and their data (asks you to type the name)
    python -m mahiki serve                   API server at http://127.0.0.1:8765
    python -m mahiki serve --host ADDR --tls-cert CERT --tls-key KEY
    python -m mahiki serve --host ADDR --accept-plain-http   (plain HTTP on a network: loud warning)
    python -m mahiki chat --user NAME        terminal chat; key from MAHIKI_KEY or a prompt
    python -m mahiki kill on|off|status      global background kill switch (local command line only)
    python -m mahiki egress list|allow|deny HOST --user NAME     remote-call allow-list (empty by default)
    python -m mahiki skill review --user NAME FILE               show a skill's hash, scan and full text
    python -m mahiki skill approve --user NAME FILE --hash HASH  approve one skill by its exact hash
    python -m mahiki audit --user NAME                           plain-language summary of one user's activity
    python -m mahiki policy check|explain --user NAME            validate the user's policy.json; explain in plain words
    python -m mahiki policy init --user NAME --zone ZONE         write a safe starter policy.json (never overwrites)
    python -m mahiki export --user NAME --out FILE.zip     one user's data (needs that user's key)
    python -m mahiki backup --to FOLDER [--keep N] [--encrypt]   whole data folder, verified
    python -m mahiki backup verify FILE_OR_FOLDER          check existing backups (writes nothing)
    python -m mahiki restore FILE [--check|--overwrite]    restore; --check is a dry run; no overwrite by default
    python -m mahiki schedule-backup --to FOLDER [--time HH:MM] [--every daily|weekly]   prints a scheduler entry
    python -m mahiki quarantine-auth-log     owner: set damaged logs aside, start fresh ones (docs/SECURITY.md)
    python -m mahiki task templates          ready-made tasks, no JSON needed
    python -m mahiki task new --user NAME TEMPLATE [--app APP] [--real]
    python -m mahiki task selftest           queue under load in a temp folder, prints PASS/FAIL
    python -m mahiki thermal status          read the temperature sensors once; the level and its limits (docs/THERMAL.md)
    python -m mahiki notify test --user NAME       send one test alert to that user's phone (off by default)
    python -m mahiki notify outbox                 family alerts: queue and recent results (no text, no numbers)
    python -m mahiki notify contact --user NAME [--phone +E164] [--channel sms|whatsapp]
                                    [--quiet 22:00-07:00] [--offset-min 330] [--on|--off]

Data lives in MAHIKI_HOME (default ~/.mahiki). Each user has their own folder under users/.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import json
import os
import sqlite3
import sys
import time
from collections.abc import Callable
from pathlib import Path

from .model_config import TASK_ENV, ModelConfigError, describe, load_config, save_model
from .desktop_x11 import ConfigError, build_desktop, extra_blocklist
from .journal import JournalError
from .killswitch import is_busy
from .models import build_models
from .notify_templates import text_for
from .devices import DEFAULT_MAX_DEVICES
from .users import IDLE_TTL_S
from .service import ApiError, Service
from .users import UserError
from .thermal import CONFIG_NAME, ThermalConfigError, ThermalController, load_config as load_thermal_config, status_lines
from .thermal_sensors import SensorHub, default_sensors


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
    serve.add_argument("--trusted-proxy", action="append", metavar="IP",
                       help="IP of a reverse proxy whose X-Forwarded-For is trusted (repeat for more)")
    serve.add_argument("--max-devices", type=int, default=None,
                       help="how many devices may be active at once (default 3, or MAHIKI_MAX_DEVICES)")
    serve.add_argument("--accept-plain-http", action="store_true",
                       help="I accept plain HTTP on my network (needed for a non-loopback --host without TLS)")
    sub.add_parser("users", help="list users and whether they are disabled")
    device_p = sub.add_parser("device", help="devices allowed to use the server: add, list, revoke")
    dsub = device_p.add_subparsers(dest="device_cmd", required=True)
    dadd = dsub.add_parser("add", help="register a device for a user; its key is shown once")
    dadd.add_argument("--user", required=True, help="the user this device belongs to")
    dadd.add_argument("--name", required=True, help="a label for the device, e.g. \"Mom's phone\"")
    dsub.add_parser("list", help="registered devices, with their user and when they were last seen")
    drevoke = dsub.add_parser("revoke", help="refuse a device's key at once and end its sessions")
    drevoke.add_argument("ref", help="the device id, or the first 6 or more characters of it")
    models_p = sub.add_parser("models", help="which local model each task uses, and route health")
    models_sub = models_p.add_subparsers(dest="models_cmd")
    set_p = models_sub.add_parser("set", help="save the model for a task type (takes effect on next start)")
    set_p.add_argument("task", choices=sorted(TASK_ENV))
    set_p.add_argument("model", help="for example qwen3.5:9b")
    doctor = sub.add_parser("doctor", help="read-only check of this machine's setup (no network)")
    doctor.add_argument("--host", default="127.0.0.1", help="the address you plan to serve on")
    doctor.add_argument("--port", type=int, default=8765, help="the port you plan to serve on")
    doctor.add_argument("--accept-plain-http", action="store_true", help="the plan accepts plain HTTP")
    doctor.add_argument("--check-ollama", action="store_true",
                        help="also ask Ollama on this machine (loopback only, 3 s) which models are pulled")
    for cmd, text in (("disable", "stop a user logging in; their sessions end now; data kept"),
                      ("enable", "let a disabled user log in again")):
        sub.add_parser(cmd, help=text).add_argument("name")
    delete = sub.add_parser("delete-user", help="delete a user and all their data (asks you to type the name)")
    delete.add_argument("name")
    delete.add_argument("--finish", action="store_true",
                        help="finish a delete that stopped part way (a leftover folder)")
    sub.add_parser("rotate-admin-key", help="admin: new admin key; the old one stops working at once")
    init = sub.add_parser("init", help="first-run check: first user, Ollama, next steps")
    init.add_argument("--name", help="name for the first user (asked for if omitted)")
    init.add_argument("--guided", action="store_true", help="walk through the setup in plain questions")
    init.add_argument("--dry-run", action="store_true", help="with --guided: print what would happen, change nothing")
    task = sub.add_parser("task", help="background tasks from ready-made templates")
    tsub = task.add_subparsers(dest="task_cmd")
    tsub.add_parser("templates", help="list the templates")
    tsub.add_parser("selftest", help="run the queue under load in a temp folder and print PASS or FAIL")
    tnew = tsub.add_parser("new", help="create a task from a template")
    tnew.add_argument("template")
    tnew.add_argument("--user", required=True, help="your name (you sign in with your key)")
    tnew.add_argument("--app", help="the app name, as mapped in desktop.json")
    tnew.add_argument("--real", action="store_true", help="really run it (default is dry run)")
    desk = sub.add_parser("desktop", help="desktop control: doctor checks the setup")
    dsub = desk.add_subparsers(dest="desk_cmd")
    dsub.add_parser("doctor", help="show the active backend, prompts and a dry-run self-test")
    therm = sub.add_parser("thermal", help="thermal limiter: status reads the sensors once and shows the level")
    therm.add_argument("action", choices=["status"])
    notify = sub.add_parser("notify", help="family alerts: what MAHIKI did, by SMS or WhatsApp")
    nsub = notify.add_subparsers(dest="notify_cmd")
    ntest = nsub.add_parser("test", help="send one test alert to a user's phone")
    ntest.add_argument("--user", required=True)
    ntest.add_argument("--call", action="store_true", help="test a voice call instead of a text")
    nsub.add_parser("outbox", help="queued and recent alerts (no text, no numbers)")
    ncon = nsub.add_parser("contact", help="set a user's phone, channel, quiet hours and on/off")
    ncon.add_argument("--user", required=True)
    ncon.add_argument("--phone", help="E.164, for example +919812345678")
    ncon.add_argument("--channel", choices=["sms", "whatsapp"])
    ncon.add_argument("--quiet", help="quiet hours in local time, for example 22:00-07:00")
    ncon.add_argument("--offset-min", type=int, help="the user's UTC offset in minutes, for example 330 for India")
    ncon.add_argument("--language", choices=["en", "hi"], help="text language: en or hi")
    ncon.add_argument("--calls", choices=["on", "off"], help="urgent voice calls for this user (off by default)")
    ncon.add_argument("--calls-respect-quiet", choices=["on", "off"],
                      help="on: urgent calls also wait for quiet hours (default off: calls ignore quiet hours)")
    onoff = ncon.add_mutually_exclusive_group()
    onoff.add_argument("--on", action="store_true", help="turn alerts on")
    onoff.add_argument("--off", action="store_true", help="turn alerts off")
    kill = sub.add_parser("kill", help="background kill switch: on stops all tasks, off releases it")
    kill.add_argument("state", choices=["on", "off", "status"])
    sub.add_parser("selftest", help="run 20 safety probes in temporary folders; PASS or FAIL each")
    credit_p = sub.add_parser("credit", help="owner: prepaid balance for one user (money set aside outside Mahiki)")
    credit_sub = credit_p.add_subparsers(dest="action", required=True)
    add_p = credit_sub.add_parser("add", help="record money set aside for this user (rupees)")
    add_p.add_argument("--user", required=True)
    add_p.add_argument("--amount", required=True)
    add_p.add_argument("--note", default="")
    fund_p = credit_sub.add_parser("fund", help="start a top-up by payment method (upi, card, netbanking, wallet, manual)")
    fund_p.add_argument("--user", required=True)
    fund_p.add_argument("--method", required=True, choices=["upi", "card", "netbanking", "wallet", "manual"])
    fund_p.add_argument("--amount", required=True)
    fund_p.add_argument("--idem", required=True, help="idempotency key: a retry with the same key never pays twice")
    fund_p.add_argument("--note", default="")
    for name in ("balance", "history", "stuck", "report", "reconcile", "unfreeze", "verify", "adopt-head"):
        p = credit_sub.add_parser(name)
        p.add_argument("--user", required=True)
        if name == "history":
            p.add_argument("--limit", type=int, default=20)
    rules_p = credit_sub.add_parser("rules", help="set spending rules, in rupees; with no values, show them")
    rules_p.add_argument("--user", required=True)
    for flag in ("order-cap", "daily-cap", "auto-approve", "low-balance"):
        rules_p.add_argument(f"--{flag}", default=None)
    for name in ("confirm", "cancel", "fail", "refund", "refund-manual"):
        p = credit_sub.add_parser(name)
        p.add_argument("--user", required=True)
        p.add_argument("--id", required=True)
        if name == "confirm":
            p.add_argument("--cost", default=None, help="rupees actually paid, for cash on delivery")
        if name == "fail":
            p.add_argument("--reason", required=True)
    sub.add_parser("health", help="read-only check of the running data: money checks, stuck payments, switches")
    cloud = sub.add_parser("cloud", help="owner: cloud model fallback for one user (off by default)")
    cloud.add_argument("state", choices=["on", "off", "status"])
    cloud.add_argument("--user", required=True)
    safe = sub.add_parser("safe-mode", help="server-wide: on = tier 0 only for everyone, background paused")
    safe.add_argument("state", choices=["on", "off", "status"])
    egress = sub.add_parser("egress", help="owner: remote-call allow-list for one user")
    egress_sub = egress.add_subparsers(dest="action", required=True)
    egress_sub.add_parser("list", help="show the list").add_argument("--user", required=True)
    for action in ("allow", "deny"):
        item = egress_sub.add_parser(action, help=f"{action} one host name")
        item.add_argument("host")
        item.add_argument("--user", required=True)
    skill = sub.add_parser("skill", help="owner: review and approve skill files for one user")
    skill_sub = skill.add_subparsers(dest="action", required=True)
    review_p = skill_sub.add_parser("review", help="show hash, scanner findings and the full text")
    review_p.add_argument("file")
    review_p.add_argument("--user", required=True)
    approve_p = skill_sub.add_parser("approve", help="approve one skill by its exact hash")
    approve_p.add_argument("file")
    approve_p.add_argument("--hash", required=True, dest="sha256")
    approve_p.add_argument("--user", required=True)
    audit_p = sub.add_parser("audit", help="owner: plain-language summary of one user's activity (read-only)")
    audit_p.add_argument("--user", required=True)
    policy_p = sub.add_parser("policy", help="owner: check, explain or create one user's policy.json")
    policy_p.add_argument("action", choices=["check", "explain", "init"])
    policy_p.add_argument("--user", required=True)
    policy_p.add_argument("--zone", help="for init: the IANA time zone for quiet hours, such as Europe/London")
    chat = sub.add_parser("chat", help="terminal chat for one user")
    chat.add_argument("--user", required=True)
    sub.add_parser("quarantine-auth-log", help="owner: set damaged logs aside and start fresh signed ones")
    sign = sub.add_parser("sign-journals", help="once after an upgrade: sign journal heads whose chains check out")
    sign.add_argument("--without-head", action="store_true",
                      help="also sign journals from before heads existed; lines cut from their end cannot be noticed")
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
    if args.cmd == "selftest":  # runs in its own temporary folders, before any real data is opened
        from .selftest import run as run_selftest
        return run_selftest()
    if args.cmd is None:
        build_parser().print_help()
        return 0
    if args.cmd == "doctor":  # read-only: runs before anything creates files or databases
        from .doctor import render, run_checks

        checks = run_checks(default_home(), os.environ, host=args.host, port=args.port,
                            accept_plain=args.accept_plain_http, check_ollama=args.check_ollama)
        text, code = render(checks)
        print(text)
        return code
    if args.cmd == "init" and args.dry_run and not args.guided:
        print("--dry-run works with --guided: mahiki init --guided --dry-run")
        return 2
    if args.cmd == "schedule-backup":
        return _run_schedule(args)
    if args.cmd in ("backup", "restore"):  # no Service here: it would create files in the data folder
        return _run_backup(args)
    if args.cmd == "sign-journals":
        return _run_sign_journals(default_home(), args.without_head)
    from .serverlock import seems_in_use, startup_problem

    problem = startup_problem(default_home())  # any command that opens the data folder waits for a finished restore
    if problem:
        print(f"Refusing to start: {problem}")
        return 2
    if args.cmd == "quarantine-auth-log":  # no Service: it refuses to open on a damaged log
        from .recovery import run_command
        return run_command(default_home())
    if args.cmd == "init" and args.guided:  # its own Service: a dry run creates nothing
        from .guided import run_guided

        return run_guided(default_home(), os.environ, dry_run=args.dry_run, name=args.name)
    home = default_home()
    if args.cmd == "thermal":
        return _thermal(home)
    if args.cmd == "models" and args.models_cmd == "set":
        try:
            save_model(home, args.task, args.model)
        except ModelConfigError as exc:
            print(f"Not saved: {exc}.")
            return 1
        print(f"Saved: {args.task} uses {args.model}. It takes effect when the server next starts.")
        if os.environ.get(TASK_ENV[args.task]):
            print(f"Note: {TASK_ENV[args.task]} is set in the environment and still wins. "
                  "Unset it to use the saved value.")
        return 0
    if args.cmd in ("kill", "safe-mode"):  # the answer names the folder: a mistyped one must not look like the server's
        if not any((home / name).exists() for name in ("background.db", "users.db", "auth.jsonl")):
            print(f"NOT confirmed: data folder not found. There is no Mahiki data in {home.absolute()}, and nothing was "
                  "changed. Set MAHIKI_HOME to the folder that "
                  "the server uses, and run this as the account that runs the server.")
            return 1
        print(f"Data folder: {home.absolute()}")
        if args.state == "on":
            code = _protect(home, args)
            if not seems_in_use(home):
                print("Note: no running server was found on this folder. If yours is running now, it uses another folder "
                      "and was NOT stopped: set MAHIKI_HOME to that one and run this again.")
            return code
    return _with_service(home, args)


def _protect(home: Path, args) -> int:
    """`kill on` and `safe-mode on`. The switch itself is thrown first and needs nothing else. The Service then does the
    rest (log lines, alerts, each user's journal). When that part fails, the protection still stands and this says so."""
    from . import killswitch, safe_mode

    tasks, by, kill = home / "background.db", "local command line", args.cmd == "kill"
    name = "Kill switch" if kill else "Safe mode"

    def throw(cancel: bool) -> int:
        if kill:
            return killswitch.engage(tasks, by, cancel=cancel)
        safe_mode.write(home, True, by)
        return 0

    try:
        throw(cancel=False)
    except (OSError, sqlite3.Error):
        pass  # no database yet, or it stays busy: the Service tries next, and then this once more
    try:
        if _with_service(home, args) == 0:
            return 0
    except Exception as exc:
        print(f"The rest of the command failed ({type(exc).__name__}: {exc}).")
    try:
        stopped = throw(cancel=True)
    except (OSError, sqlite3.Error) as exc:
        print(f"{name} NOT confirmed ({type(exc).__name__}: {exc}). Run the command again, or stop the server itself.")
        return 1
    print(f"{name} ON." + (f" {stopped} active tasks cancelled." if kill else "")
          + " Its log line and alerts may be missing, because of the problem above.")
    return 0


def _open_service(make: Callable[[], Service]) -> Service:
    """Opening only reads and prepares, so it is tried again while another process holds a database."""
    for left in range(4, -1, -1):
        try:
            return make()
        except sqlite3.OperationalError as exc:
            if not left or not is_busy(exc):
                raise
    raise AssertionError("not reached")


def _with_service(home: Path, args) -> int:
    from .serverlock import DataLock, LockHeld

    try:
        config = load_config(home)
    except ModelConfigError as exc:
        print(f"Refusing to start: {exc}.")
        return 2
    try:
        backend, dry_run, desktop_reason = build_desktop(home / "desktop.json")
        blocklist = extra_blocklist(home / "desktop.json")
        thermal_cfg = load_thermal_config(home / CONFIG_NAME)
    except (ConfigError, ThermalConfigError) as exc:
        print(f"Refusing to start: {exc}.")
        return 2
    lock = None
    if args.cmd == "serve":  # one server or restore per data folder; checked before anything is opened
        try:
            lock = DataLock(home).acquire()
        except LockHeld as exc:
            print(f"Refusing to start: {exc}.")
            return 2
    try:
        from .backup import BackupError, load_key

        try:
            # The server key signs every journal head (created on first start, kept outside the data folder).
            service = _open_service(lambda: Service(
                home, build_models(os.environ, config), desktop_backend=backend, desktop_dry_run=dry_run,
                desktop_blocklist=blocklist, journal_key=load_key(None, create=True), thermal_config=thermal_cfg,
                thermal_hub=SensorHub(default_sensors(), thermal_cfg.sensor_timeout_s)))
        except (ValueError, JournalError, BackupError) as exc:  # a clear refusal, not a traceback
            print(f"Refusing to start: {str(exc).rstrip('.')}.")
            if isinstance(exc, JournalError):
                print("If the log is damaged, or its key folder is lost, `python -m mahiki quarantine-auth-log` sets it "
                      "aside and starts a fresh one (docs/SECURITY.md).")
            return 2
        except PermissionError as exc:
            print(f"Refusing to start: this account may not use {exc.filename}. The data folder and the key folder "
                  "must belong to the account that runs Mahiki (set XDG_CONFIG_HOME to move the key folder).")
            return 2
        service.desktop_reason = desktop_reason
        try:
            return _run(service, args)
        except ApiError as exc:
            print(exc.message)
            return 1
        finally:
            service.close()
    except sqlite3.OperationalError as exc:
        if not is_busy(exc):
            raise
        print("The server kept its database busy, so this command did not finish. Check what it changed, then run it again.")
        return 1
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
        notes: list[str] = []
        aside = restore_backup(archive, home, passphrase=passphrase, overwrite=args.overwrite, key=key, notes=notes)
    except RestoreRefused as exc:
        print(exc)
        return 2
    except BackupError as exc:
        print(f"Backup problem: {exc}")
        return 1
    print(f"Restored into {home}.")
    for note in notes:
        print(f"  {note}")
    if aside is not None:
        print(f"The old data folder was moved to {aside} (not deleted).")
    return 0


def _run_sign_journals(home: Path, without_head: bool = False) -> int:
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
                Journal(path, key, adopt=True, adopt_headless=without_head)
                print(f"OK   {path.relative_to(home).as_posix()}")
            except JournalError as exc:
                failed += 1
                print(f"FAIL {path.relative_to(home).as_posix()}: {exc}")
    finally:
        lock.release()
    print("All journal heads are signed." if not failed else f"{failed} journal(s) need a look; nothing was signed for them.")
    return 0 if not failed else 1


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
    if args.cmd == "adduser":
        created = service.create_user(args.name)
        print(f"Created user {created['user']['name']}.")
        print(f"Key (shown once, keep it safe): {created['key']}")
        return 0
    if args.cmd == "init":
        from .init_cmd import run_init

        return run_init(service, default_home(), os.environ, name=args.name)
    if args.cmd == "models":
        rows = describe(os.environ, load_config(default_home()))
        print(f"{'Task':<12}{'Model':<20}{'Source':<30}Used by")
        for r in rows:
            print(f"{r['task']:<12}{r['model']:<20}{r['source']:<30}{r['used_by']}")
        print("")
        print("Routes (counts are for this start; the running server's live state is GET /api/v1/status):")
        for role, model in service.models.items():
            for (name, adapter, _), info in zip(model.routes, model.route_info()):
                shown = getattr(adapter, "model", "cloud")
                err = info["last_error"] or "none"
                print(f"  {role:<6} {name:<12} {shown:<18} {info['circuit']:<10} "
                      f"failures {info['failures']}  last error: {err}")
        return 0
    if args.cmd == "device":
        if args.device_cmd == "add":
            added = service.add_device(args.user, args.name)
            print(f"Added device \"{added['device']['name']}\" for {added['device']['user']}.")
            print(f"Device key (shown once; enter it in the app on that device): {added['key']}")
            return 0
        if args.device_cmd == "revoke":
            gone = service.revoke_device(args.ref)
            print(f"Revoked device \"{gone['device']['name']}\". Its key no longer works.")
            return 0
        rows = service.list_devices()
        if not rows:
            print("No devices yet. Add one with: mahiki device add --user NAME --name \"Phone\"")
        for d in rows:
            if d["revoked"]:
                state = "revoked"
            elif d["last_seen"] and time.time() - d["last_seen"] <= IDLE_TTL_S:
                state = "seen " + time.strftime("%Y-%m-%d %H:%M", time.localtime(d["last_seen"]))
            else:
                state = "not seen recently" if d["last_seen"] else "never used"
            print(f"{d['id'][:12]}  {d['user_name']}  \"{d['name']}\"  {state}")
        return 0
    if args.cmd == "users":
        users = service.list_users()
        if not users:
            print("No users yet. Add one with: mahiki adduser \"Their Name\"")
        for u in users:
            status = "disabled" if u["disabled"] else "active"
            print(f"{u['name']}  {status}  created {time.strftime('%Y-%m-%d', time.localtime(u['created']))}")
        return 0
    if args.cmd in ("disable", "enable"):
        done = service.set_user_disabled(args.name, args.cmd == "disable")
        print(f"{done['user']['name']} is {'disabled' if args.cmd == 'disable' else 'enabled'}.")
        return 0
    if args.cmd == "delete-user":
        try:
            user = service.users.find(args.name)  # the name is shown back, so the typed check is exact
        except UserError as exc:
            raise ApiError(400, str(exc)) from None
        if user is None:
            raise ApiError(404, "no such user")
        if args.finish:
            print(f"This finishes deleting {user.name}: it removes the files that were left behind. It cannot be undone.")
        else:
            print(f"This deletes {user.name}'s account and every file they have. It cannot be undone.")
        try:
            typed = input(f"Type {user.name} to confirm: ")
        except EOFError:
            typed = ""
        if typed != user.name:
            print("Not deleted.")
            return 1
        done = service.delete_user(user.name, typed, finish=args.finish)
        print(f"Deleted {user.name} and {done['files']} file(s).")
        return 0
    if args.cmd == "rotate-admin-key":
        key = service.rotate_admin_key()
        print("New admin key (shown once, keep it safe). The old key no longer works, even on a running server:")
        print(key)
        if os.environ.get("MAHIKI_ADMIN_KEY"):
            print("MAHIKI_ADMIN_KEY is still set, but the stored key now wins. Remove that setting.")
        return 0
    if args.cmd == "reset-key":
        done = service.reset_key(args.name)
        print(f"New key for {done['user']['name']} (shown once; old key and sessions no longer work):")
        print(done["key"])
        return 0
    if args.cmd == "task":
        return _task(service, args)
    if args.cmd == "notify":
        return _notify(service, args)
    if args.cmd == "desktop":
        from .desktop_doctor import run_doctor

        from .desktop import NoBackend

        enabled = not isinstance(service.worker.desktop.backend, NoBackend)
        return run_doctor(service.worker.desktop, service.desktop_reason, enabled)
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
    if args.cmd == "export":
        return _run_export(service, args)
    if args.cmd == "credit":
        return _credit_command(service, args)
    if args.cmd == "health":
        return _health(service)
    if args.cmd == "cloud":
        from .remote import cloud_enabled, set_cloud
        user = service.users.find_by_name(args.user)
        if user is None:
            print("No such user.")
            return 1
        folder = service.workspaces.root / user.id
        if args.state == "status":
            print("Cloud route " + ("ON for this user" if cloud_enabled(folder) else "off for this user"))
        else:
            set_cloud(folder, args.state == "on")
            print("Cloud route " + ("ON for this user: used only when the local model fails." if args.state == "on"
                                    else "off for this user."))
        return 0
    if args.cmd == "safe-mode":
        if args.state == "status":
            status = service.safe_mode_status()
            print("Safe mode " + ("ON" if status["engaged"] else "off"))
            if status["problem"]:
                print(status["problem"] + " (treated as ON until the file is fixed or turned off)")
            return 0
        status = service.safe_mode_set(args.state == "on", "local command line")
        print("Safe mode " + ("ON: tier 0 only, background paused." if status["engaged"] else "off."))
        return 0
    if args.cmd in ("egress", "skill"):
        return _owner_command(service, args)
    if args.cmd == "policy":
        return _policy_command(service, args)
    if args.cmd == "audit":
        user = service.users.find_by_name(args.user)
        if user is None:
            print("No such user.")
            return 1
        from .audit_summary import render
        for line in render(service.audit_summary(user)):
            print(line)
        return 0
    if args.cmd == "serve":
        from .api import make_server, plain_http_warning

        if not 0 <= args.port <= 65535:
            print("Refusing to start: the port must be 0 to 65535.")
            return 2
        if bool(args.tls_cert) != bool(args.tls_key):
            print("Give both --tls-cert and --tls-key, or neither.")
            return 2
        tls = (args.tls_cert, args.tls_key) if args.tls_cert else None
        limit = args.max_devices
        if limit is None:
            try:
                limit = int(os.environ.get("MAHIKI_MAX_DEVICES") or DEFAULT_MAX_DEVICES)
            except ValueError:
                print("Refusing to start: MAHIKI_MAX_DEVICES must be a whole number.")
                return 2
        try:
            service.set_device_limit(limit)
        except ValueError as exc:
            print(f"Refusing to start: {exc}.")
            return 2
        admin_key = os.environ.get("MAHIKI_ADMIN_KEY") or None
        key_file = os.environ.get("MAHIKI_ADMIN_KEY_FILE") or None
        if key_file and admin_key:
            print("Refusing to start: set MAHIKI_ADMIN_KEY or MAHIKI_ADMIN_KEY_FILE, not both.")
            return 2
        if admin_key and not key_file:
            print("Warning: MAHIKI_ADMIN_KEY is visible to other users and in process lists. "
                  "Move the key to a file and set MAHIKI_ADMIN_KEY_FILE instead.")
        if key_file:
            from .admin_key import read_admin_key_file

            try:
                admin_key = read_admin_key_file(key_file)
            except ValueError as exc:
                print(f"Refusing to start: {exc}.")
                return 2
            if os.name == "nt":
                print("Note: on Windows the admin key file's permissions are not checked. Restrict it yourself.")
        env_proxies = [p for p in os.environ.get("MAHIKI_TRUSTED_PROXIES", "").split(",") if p.strip()]
        proxies = (args.trusted_proxy or []) + env_proxies
        from . import entry_gate

        try:
            entry = entry_gate.load()  # a weak value refuses to start; the value itself is never printed
            server = make_server(service, args.host, args.port, tls=tls,
                                 accept_plain_http=args.accept_plain_http, admin_key=admin_key,
                                 trusted_proxies=proxies, entry_passphrase=entry)
        except entry_gate.WeakPassphrase as exc:
            print(f"Refusing to start: {exc}.")
            return 2
        except ValueError as exc:
            print(f"Refusing to start: {exc}.")
            return 2
        except OSError as exc:
            print(f"Refusing to start: cannot listen on {args.host}:{args.port} ({exc.strerror or exc}).")
            return 2
        scheme = "https" if tls else "http"
        reason = "tls" if tls else ("plain http, accepted by flag" if args.accept_plain_http else "loopback only")
        service.auth_journal.append("server", "server_started", reason=reason)
        recovered = service.worker.recover()  # only the server recovers tasks, and only expired leases
        if recovered:
            print(f"Recovered {recovered} background task step(s) left by an earlier run.")
        service.on_alert = lambda event: _owner_alert(service, event)
        if entry is None:
            print("Entry passphrase: off. Set MAHIKI_ENTRY_PASSPHRASE to require one from everyone.")
        service.worker.start()
        service.notify.start()
        service.start_thermal()
        warning = plain_http_warning(args.host, tls is not None)
        if warning:
            print("=" * 72)
            print(warning)
            print("=" * 72)
        print(f"Desktop tools: {service.desktop_reason}")
        print("Family alerts: " + _alerts_state(service))
        print(f"MAHIKI API: {scheme}://{args.host}:{server.server_address[1]}/api/v1  (Ctrl+C to stop)")
        if proxies:
            print("Trusted proxies (X-Forwarded-For read only from these): " + ", ".join(sorted(set(proxies))))
        rotated = service.admin_keys.stored_digest() is not None
        on = bool(admin_key) or rotated
        print("HTTP user creation is " + ("on (admin key set)." if on else "off (no admin key: set MAHIKI_ADMIN_KEY_FILE)."))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    return _chat(service, args.user)


def _owner_alert(service, event: dict) -> None:
    """An intrusion event: printed on the server, and texted to the owner when family alerts are part of
    this build (NotifyService.security_alert; off until notify.json turns alerts on)."""
    print(f"ALERT {event.get('kind')} from {event.get('address', '?')}: "
          f"{event.get('reason', '')}", file=sys.stderr, flush=True)
    notify = getattr(service, "notify", None)
    if notify is not None:
        notify.security_alert(event)


def _alerts_state(service: Service) -> str:
    from .notify import ConfigError as NotifyConfigError

    try:
        config = service.notify.config()
    except NotifyConfigError as exc:  # the server still runs: only the alerts are off
        return f"off, because {exc}"
    if not config.enabled:
        return "off (notify.json)"
    return "on" if config.owner_contact else "on, but no owner_contact in notify.json: nobody is told about attacks"


def _thermal(home: Path) -> int:
    """`thermal status`: one read of the sensors, no server, no database, nothing written."""
    try:
        cfg = load_thermal_config(home / CONFIG_NAME)
    except ThermalConfigError as exc:
        print(f"Refusing to read thermal settings: {exc}.")
        return 2
    controller = ThermalController(cfg, SensorHub(default_sensors(), cfg.sensor_timeout_s))
    controller.poll()
    for line in status_lines(controller.snapshot()):
        print(line)
    return 0


def _task(service: Service, args: argparse.Namespace) -> int:
    from .templates import TEMPLATES, build_body

    if args.task_cmd == "selftest":
        from .queue_selftest import run_selftest

        return 0 if run_selftest() else 1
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


def _notify(service: Service, args: argparse.Namespace) -> int:
    from .notify import ConfigError
    from .notify_store import Contact, ContactError

    if args.notify_cmd in (None, "outbox"):
        try:
            config = service.notify.config()
        except ConfigError as exc:
            print(f"Refusing to send: {exc}.")
            return 2
        print("Family alerts: " + ("on" if config.enabled else "off (set enabled in notify.json)"))
        rows = service.notify.status()
        if not rows:
            print("Outbox is empty.")
        for row in rows:
            owner = service.users.get(row["owner"])
            name = owner.name if owner else "?"
            when = datetime.fromtimestamp(row["sent_at"] or row["next_at"], timezone.utc).strftime("%d %b %H:%M UTC")
            made = datetime.fromtimestamp(row["created"], timezone.utc).strftime("%d %b %H:%M UTC")
            note = f"  {row['last_error']}" if row["last_error"] else ""
            label = "sent" if row["sent_at"] else "next try"
            print(f"{row['id'][:8]}  {name:14} {row['channel']:9} {row['state']:7} tries {row['attempts']}  "
                  f"made {made}  {label} {when}{note}")
        return 0
    key = os.environ.get("MAHIKI_KEY") or getpass.getpass("key: ")
    try:
        session = service.login(args.user, key)
    except ApiError as exc:
        print(exc.message)
        return 1
    user_id = session["user"]["id"]
    if args.notify_cmd == "contact":
        current = service.notify.contacts.get(user_id)
        if args.phone is not None:
            current.phone = args.phone
        if args.channel is not None:
            current.channel = args.channel
        if args.quiet is not None:
            start, _, end = args.quiet.partition("-")
            current.quiet_start, current.quiet_end = start.strip(), end.strip()
        if args.offset_min is not None:
            current.utc_offset_min = args.offset_min
        if args.language is not None:
            current.language = args.language
        if args.calls is not None:
            current.call_enabled = args.calls == "on"
        if args.calls_respect_quiet is not None:
            current.calls_respect_quiet = args.calls_respect_quiet == "on"
        if args.on or args.off:
            current.enabled = bool(args.on)
        try:
            service.notify.contacts.set(user_id, current)
        except ContactError as exc:
            print(str(exc))
            return 2
        print(f"Saved. Alerts {'on' if current.enabled else 'off'}, channel {current.channel}, "
              f"quiet {current.quiet_start}-{current.quiet_end}.")
        return 0
    # notify test
    dedupe = f"test:{user_id}:{os.urandom(6).hex()}"
    try:
        lang = service.notify.contacts.get(user_id).language
        if args.call:
            queued = service.notify.enqueue(user_id, dedupe, "test_call", text_for(lang, "test"), urgent=True)
        else:
            queued = service.notify.enqueue(user_id, dedupe, "test", text_for(lang, "test"))
        if queued != "queued":
            reasons = {"off": "alerts are off in notify.json",
                       "no_contact": "no phone is set, or alerts are off for this user (notify contact)",
                       "no_adapter": "no sender is enabled for this user's channel",
                       "no_call": "voice calls are off for this user (notify contact --calls on)",
                       "full": "too many messages are waiting"}
            print(f"Not queued: {reasons.get(queued, queued)}.")
            return 1
        counts = service.notify.flush()
        row = service.notify.latest_for(dedupe)
    except ConfigError as exc:
        print(f"Refusing to send: {exc}.")
        return 2
    if row and row["state"] == "sent":
        print("Sent.")
        return 0
    if row and row["state"] == "queued":
        print("Queued. Not sent yet (the phone or gateway may be offline). It will retry on its own.")
        return 0
    print(f"Not sent: {row['last_error'] if row else 'unknown'}.")
    return 1


def _chat(service: Service, name: str) -> int:
    try:
        key = os.environ.get("MAHIKI_KEY") or getpass.getpass("key: ")
    except (EOFError, KeyboardInterrupt):
        print("No key given.")
        return 1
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




def _credit_command(service: Service, args: argparse.Namespace) -> int:
    """Owner-only credit commands. Money is recorded here; Mahiki never holds card or bank details.
    No real payment gateway is built, so online payments are refused until one is added (docs/CREDIT.md)."""
    from .credit import CreditError, Credit as Ledger, Rules, load_rules, paise_from_rupees, rupees, save_rules
    user = service.users.find_by_name(args.user)
    if user is None:
        print("No such user.")
        return 1
    folder = service.workspaces.root / user.id
    ledger = Ledger(folder)
    try:
        if args.action == "add":
            out = ledger.topup(paise_from_rupees(args.amount), args.note)
            print(f"Recorded {rupees(out['amount'])}. Balance {rupees(out['balance'])}.")
        elif args.action == "fund":
            pay = ledger.create("fund", args.method, paise_from_rupees(args.amount), "top-up", args.idem, args.note)
            pay = ledger.submit(pay["id"])
            print(f"Top-up {pay['id']}: {pay['state']}. Method {args.method}.")
            if pay["state"] == "submitted" and args.method in ("upi", "card", "netbanking", "wallet"):
                print("No real gateway is built: this will not complete until one is added and verified.")
        elif args.action == "balance":
            view = ledger.view()
            print(f"Available {rupees(view['balance_paise'])}" + (" (LOW)" if view["low"] else "") +
                  f". On hold {rupees(view['holds_open_paise'])}.")
            if view["frozen"]:
                print("SPENDING IS FROZEN: the money check failed. See `credit report`.")
        elif args.action == "history":
            view = ledger.view(recent=args.limit)
            print("Ledger:")
            for e in view["entries"]:
                print(f"  {e['seq']:>5}  {e['kind']:<8} {rupees(e['amount_paise']):>14}  {e['note']}")
            print("Payments:")
            for p in view["payments"]:
                print(f"  {p['id']}  {p['kind']:<5} {p['method']:<9} {rupees(p['amount']):>14}  {p['state']}  {p['reason']}")
        elif args.action == "rules":
            current = load_rules(folder)
            values = {"order_cap": args.order_cap, "daily_cap": args.daily_cap,
                      "auto_approve": args.auto_approve, "low_balance": args.low_balance}
            if any(v is not None for v in values.values()):
                new = {k: (paise_from_rupees(v) if v is not None else getattr(current, k)) for k, v in values.items()}
                save_rules(folder, Rules(**new))
                current = load_rules(folder)
            for key, value in current.as_dict().items():
                print(f"{key.replace('_', ' ')}: {rupees(value)}")
        elif args.action == "confirm":
            cost = paise_from_rupees(args.cost) if args.cost else None
            out = ledger.confirm(args.id, cost=cost)
            print(f"{out['id']}: {out['state']}. {out['reason']}")
        elif args.action == "cancel":
            out = ledger.cancel(args.id)
            print(f"{out['id']}: {out['state']}. Balance {rupees(ledger.balance())}.")
        elif args.action == "fail":
            out = ledger.fail(args.id, args.reason)
            print(f"{out['id']}: {out['state']}. Balance {rupees(ledger.balance())}.")
        elif args.action == "refund":
            out = ledger.refund(args.id)
            print(f"{out['id']}: refund {out['refund_state']}. It returns to the balance once the gateway confirms.")
        elif args.action == "refund-manual":
            out = ledger.refund_manual(args.id)
            print(f"{out['id']}: refunded by hand. Balance {rupees(ledger.balance())}.")
        elif args.action == "reconcile":
            rec = ledger.reconcile()
            print(f"Checked {rec['checked']}. " + (", ".join(f"{k} {v}" for k, v in sorted(rec["actions"].items()))
                                                 or "nothing open") + f". Stuck: {len(rec['stuck'])}.")
        elif args.action == "stuck":
            items = ledger.stuck()
            if not items:
                print("No stuck payments.")
            for item in items:
                print(f"{item['id']}  {item['kind']} {item['method']} {rupees(item['amount'])}  {item['state']}  {item['why']}")
        elif args.action == "report":
            print(ledger.report(), end="")
        elif args.action == "unfreeze":
            if ledger.unfreeze():
                print("Spending unfrozen: the money check passes.")
            else:
                print("Not unfrozen: the money check still fails. Read `credit report` first.")
                return 1
        elif args.action == "adopt-head":
            ledger.adopt_head()
            print("Ledger head signed. Run `credit verify` next, then `credit unfreeze` if it was frozen.")
        elif args.action == "verify":
            audit = ledger.audit()
            print("Money check OK." if audit["ok"] else "Money check FAILED:\n  " + "\n  ".join(audit["problems"]))
            return 0 if audit["ok"] else 1
    except CreditError as exc:
        print(str(exc))
        return 1
    return 0


def _health(service: Service) -> int:
    """Read-only health check for the server: each user's money check, stuck payments, freezes, and safety switches."""
    from . import __version__
    from .credit import Credit as Ledger
    problems = 0
    status = service.status()
    print(f"Server version {__version__}. Kill switch {'ON' if service.kill_status()['engaged'] else 'off'}. "
          f"Safe mode {'ON' if service.safe_mode_status()['engaged'] else 'off'}.")
    for user in service.users.all():
        folder = service.workspaces.root / user.id
        ledger = Ledger(folder)
        audit = ledger.audit()
        stuck = ledger.stuck()
        line = f"{user.name}: available {audit['available'] / 100:.2f} INR, stuck {len(stuck)}, money check " + \
               ("OK" if audit["ok"] else "FAILED (spending frozen)")
        print(line)
        for item in stuck:
            print(f"  stuck {item['id']} {item['kind']} {item['method']} {item['state']}: {item['why']}")
        if not audit["ok"]:
            problems += 1
            for p in audit["problems"]:
                print(f"  problem: {p}")
    print("Doctor: " + ("all money checks pass." if problems == 0 else f"{problems} user(s) need the owner."))
    return 0 if problems == 0 else 1


def _owner_command(service: Service, args: argparse.Namespace) -> int:
    """Owner-only commands on the local command line. Nothing here is reachable from the API or a model."""
    from .egress import edit_hosts, load_hosts
    from .skills import APPROVALS_FILE, SkillError, approve, review

    user = service.users.find_by_name(args.user)
    if user is None:
        print("No such user.")
        return 1
    folder = service.workspaces.root / user.id
    if args.cmd == "egress":
        if args.action == "list":
            hosts = sorted(load_hosts(folder))
            print("Allow-list for " + user.name + ": " + (", ".join(hosts) if hosts else "empty (all remote calls refused)"))
            return 0
        try:
            hosts = edit_hosts(folder, add=args.host if args.action == "allow" else None,
                               remove=args.host if args.action == "deny" else None)
        except ValueError as exc:
            print(f"Refused: {exc}. Give a plain host name such as api.example.com.")
            return 2
        print(f"{args.action}ed {args.host}. Allow-list now: " + (", ".join(hosts) if hosts else "empty"))
        return 0
    skills_dir = folder / "skills"
    try:
        if args.action == "review":
            info = review(skills_dir, args.file)
            print(f"File: {info['file']}")
            print(f"SHA-256: {info['sha256']}")
            print("Scanner: " + ("; ".join(info["findings"]) if info["findings"] else "no findings"))
            print("----- full text -----")
            print(info["text"])
            print("----- end -----")
            return 0
        approve(skills_dir, folder / APPROVALS_FILE, args.file, args.sha256)
        print(f"Approved {args.file} for {user.name} at this hash. Any change to the file stops it loading.")
        return 0
    except SkillError as exc:
        print(f"Not approved: {exc}.")
        return 2


def _policy_command(service: Service, args: argparse.Namespace) -> int:
    """Owner-only: check, explain or create a user's policy.json. Nothing here is reachable from the API."""
    import tempfile
    from .policy import POLICY_FILE, PolicyError, explain, load, parse, starter

    user = service.users.find_by_name(args.user)
    if user is None:
        print("No such user.")
        return 1
    folder = service.workspaces.root / user.id
    path = folder / POLICY_FILE
    if args.action == "init":
        if not args.zone:
            print("Give the time zone for quiet hours, such as --zone Europe/London.")
            return 2
        if path.exists() or path.is_symlink():
            print(f"{POLICY_FILE} already exists for this user. Edit it or remove it first; init never overwrites.")
            return 1
        text = json.dumps(starter(args.zone), indent=2) + "\n"
        try:
            parse(text)  # the starter is written only if it is valid, including the zone
        except PolicyError as exc:
            print(f"Not written: {exc}.")
            return 2
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".policy-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
        print(f"Wrote a starter {POLICY_FILE} for {user.name}. Run `policy explain --user {user.name}` to read it.")
        return 0
    policy, error = load(folder)
    if error is not None:
        print(f"{POLICY_FILE} is INVALID: {error}. Until it is fixed, only reads run and background tasks are paused.")
        return 2
    if args.action == "check":
        print(f"{POLICY_FILE} is valid.")
        return 0
    for line in explain(policy):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

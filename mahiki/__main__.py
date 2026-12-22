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
    python -m mahiki task templates          ready-made tasks, no JSON needed
    python -m mahiki task new --user NAME TEMPLATE [--app APP] [--real]
    python -m mahiki task selftest           queue under load in a temp folder, prints PASS/FAIL

Data lives in MAHIKI_HOME (default ~/.mahiki). Each user has their own folder under users/.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import time
from pathlib import Path

from .model_config import TASK_ENV, ModelConfigError, describe, load_config, save_model
from .desktop_x11 import ConfigError, build_desktop, extra_blocklist
from .models import build_models
from .devices import DEFAULT_MAX_DEVICES
from .users import IDLE_TTL_S
from .service import ApiError, Service
from .users import UserError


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
    policy_p = sub.add_parser("policy", help="a user's policy.json: check it, or explain its rules in plain words")
    psub = policy_p.add_subparsers(dest="policy_cmd", required=True)
    for name, text in (("check", "is the file valid? read-only"), ("explain", "print the rules in plain words")):
        psub.add_parser(name, help=text).add_argument("--user", required=True, help="the user's name")
    safe_p = sub.add_parser("safe-mode", help="server-wide safe mode: on, off or status")
    safe_p.add_argument("action", choices=["on", "off", "status"])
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
    kill = sub.add_parser("kill", help="background kill switch: on stops all tasks, off releases it")
    kill.add_argument("state", choices=["on", "off", "status"])
    chat = sub.add_parser("chat", help="terminal chat for one user")
    chat.add_argument("--user", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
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
    if args.cmd == "init" and args.guided:  # its own Service: a dry run creates nothing
        from .guided import run_guided

        return run_guided(default_home(), os.environ, dry_run=args.dry_run, name=args.name)
    home = default_home()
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
    try:
        config = load_config(home)
    except ModelConfigError as exc:
        print(f"Refusing to start: {exc}.")
        return 2
    try:
        backend, dry_run, desktop_reason = build_desktop(home / "desktop.json")
        blocklist = extra_blocklist(home / "desktop.json")
    except ConfigError as exc:
        print(f"Refusing to start: {exc}.")
        return 2
    try:
        service = Service(home, build_models(os.environ, config), desktop_backend=backend, desktop_dry_run=dry_run,
                          desktop_blocklist=blocklist)
    except ValueError as exc:  # bad MAHIKI_LOCAL_URL or an unsafe data folder: a clear refusal, not a traceback
        print(f"Refusing to start: {exc}.")
        return 2
    service.desktop_reason = desktop_reason
    try:
        return _run(service, args)
    except ApiError as exc:
        print(exc.message)
        return 1
    finally:
        service.close()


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
    if args.cmd == "policy":
        from .policy import POLICY_FILE, Policy, explain, load

        user = service.find_user(args.user)
        if user is None:
            print("No such user.")
            return 1
        folder = service.workspaces.root / user.id
        policy, error = load(folder)
        present = (folder / POLICY_FILE).exists()
        if args.policy_cmd == "check":
            if error is not None:
                print(f"Policy for {user.name} is INVALID: {error}")
                print("Until it is fixed, every tool above tier 0 is refused for this user.")
                return 1
            print(f"Policy for {user.name} is valid." if present
                  else f"No policy file for {user.name}: no extra rules are set.")
            return 0
        for line in explain(policy if (policy is not None and present) else Policy()):
            print(line)
        return 0
    if args.cmd == "safe-mode":
        if args.action == "status":
            state = service.safe_mode_status()
            if state["problem"]:
                print(f"Safe mode: ON (fail closed): {state['problem']}")
            else:
                print("Safe mode: " + ("ON. Only read tools run for everyone; background tasks are paused."
                                       if state["engaged"] else "off."))
            return 0
        state = service.safe_mode_set(args.action == "on", "owner command line")
        print("Safe mode is now " + ("ON: only read tools run; background tasks are paused."
                                     if state["engaged"] else "off."))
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
        try:
            server = make_server(service, args.host, args.port, tls=tls,
                                 accept_plain_http=args.accept_plain_http, admin_key=admin_key,
                                 trusted_proxies=proxies)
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
        service.worker.start()
        warning = plain_http_warning(args.host, tls is not None)
        if warning:
            print("=" * 72)
            print(warning)
            print("=" * 72)
        print(f"Desktop tools: {service.desktop_reason}")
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


def _task(service: Service, args: argparse.Namespace) -> int:
    from .templates import TEMPLATES, build_body

    if args.task_cmd == "selftest":
        from .selftest import run_selftest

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


if __name__ == "__main__":
    sys.exit(main())

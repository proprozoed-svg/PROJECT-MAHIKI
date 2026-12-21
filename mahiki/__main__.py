"""Run MAHIKI.

    python -m mahiki adduser NAME            create a named user; prints the key once
    python -m mahiki reset-key NAME          admin: new key for a lost key; ends their sessions
    python -m mahiki serve                   API server at http://127.0.0.1:8765
    python -m mahiki serve --host ADDR --tls-cert CERT --tls-key KEY
    python -m mahiki serve --host ADDR --accept-plain-http   (plain HTTP on a network: loud warning)
    python -m mahiki chat --user NAME        terminal chat; key from MAHIKI_KEY or a prompt
    python -m mahiki kill on|off|status      global background kill switch (local command line only)
    python -m mahiki task templates          ready-made tasks, no JSON needed
    python -m mahiki task new --user NAME TEMPLATE [--app APP] [--real]
    python -m mahiki task selftest           queue under load in a temp folder, prints PASS/FAIL
    python -m mahiki thermal status          read the temperature sensors once; the level and its limits (docs/THERMAL.md)

Data lives in MAHIKI_HOME (default ~/.mahiki). Each user has their own folder under users/.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from .desktop_x11 import ConfigError, build_desktop, extra_blocklist
from .models import build_models
from .service import ApiError, Service
from .thermal import CONFIG_NAME, ThermalConfigError, ThermalController, load_config, status_lines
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
    serve.add_argument("--accept-plain-http", action="store_true",
                       help="I accept plain HTTP on my network (needed for a non-loopback --host without TLS)")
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
    home = default_home()
    if args.cmd == "thermal":
        return _thermal(home)
    try:
        backend, dry_run, desktop_reason = build_desktop(home / "desktop.json")
        blocklist = extra_blocklist(home / "desktop.json")
        thermal_cfg = load_config(home / CONFIG_NAME)
    except (ConfigError, ThermalConfigError) as exc:
        print(f"Refusing to start: {exc}.")
        return 2
    service = Service(home, build_models(), desktop_backend=backend, desktop_dry_run=dry_run,
                      desktop_blocklist=blocklist, thermal_config=thermal_cfg,
                      thermal_hub=SensorHub(default_sensors(), thermal_cfg.sensor_timeout_s))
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
        service.start_thermal()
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


def _thermal(home: Path) -> int:
    """`thermal status`: one read of the sensors, no server, no database, nothing written."""
    try:
        cfg = load_config(home / CONFIG_NAME)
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

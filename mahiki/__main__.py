"""Run MAHIKI.

    python -m mahiki adduser NAME            create a named user; prints the key once
    python -m mahiki reset-key NAME          admin: new key for a lost key; ends their sessions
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
    python -m mahiki task templates          ready-made tasks, no JSON needed
    python -m mahiki task new --user NAME TEMPLATE [--app APP] [--real]

Data lives in MAHIKI_HOME (default ~/.mahiki). Each user has their own folder under users/.
"""
from __future__ import annotations

import argparse
import getpass
import json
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
    sub.add_parser("quarantine-auth-log", help="owner, on this machine: set a tampered auth log aside and start a fresh signed one")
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
    sub.add_parser("doctor", help="read-only health check: money checks, stuck payments, switches")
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.cmd == "selftest":  # runs in its own temporary folders, before any real data is opened
        from .selftest import run as run_selftest
        return run_selftest()
    if args.cmd is None:
        build_parser().print_help()
        return 0
    home = default_home()
    try:
        backend, dry_run, desktop_reason = build_desktop(home / "desktop.json")
    except ConfigError as exc:
        print(f"Refusing to start: {exc}.")
        return 2
    service = Service(home, build_models(), desktop_backend=backend, desktop_dry_run=dry_run)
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
    if args.cmd == "quarantine-auth-log":  # runs on the server's own machine: the owner's shell, not the network
        import json as _json
        print(_json.dumps(service.quarantine_auth_log(by="owner command line")))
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
    if args.cmd == "credit":
        return _credit_command(service, args)
    if args.cmd == "doctor":
        return _doctor(service)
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

        if bool(args.tls_cert) != bool(args.tls_key):
            print("Give both --tls-cert and --tls-key, or neither.")
            return 2
        tls = (args.tls_cert, args.tls_key) if args.tls_cert else None
        admin_key = os.environ.get("MAHIKI_ADMIN_KEY") or None
        try:
            from . import entry_gate
            entry = entry_gate.load()  # a weak value refuses to start; the value is never printed
            trusted = frozenset(x.strip() for x in os.environ.get("MAHIKI_TRUSTED_PROXIES", "").split(",") if x.strip())
            server = make_server(service, args.host, args.port, tls=tls,
                                 accept_plain_http=args.accept_plain_http, admin_key=admin_key,
                                 entry_passphrase=entry, trusted_proxies=trusted)
            def _alert(event: dict) -> None:  # until the notify system is wired, the owner sees it here
                print(f"ALERT {event.get('kind')} from {event.get('address', '?')}: "
                      f"{event.get('reason', '')}", file=sys.stderr, flush=True)
            service.on_alert = _alert
            if entry is None:
                print("Entry passphrase: off. Set MAHIKI_ENTRY_PASSPHRASE to require one for every user.")
        except entry_gate.WeakPassphrase as exc:
            print(f"Refusing to start: {exc}.")
            return 2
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


def _doctor(service: Service) -> int:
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

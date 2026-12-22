"""mahiki doctor: read-only checks of this machine's setup. No network calls.

Each check prints PASS, WARN or FAIL, with the fix when something is wrong. A FAIL makes the
command exit 1. Nothing is changed, and no database is written: databases are opened read-only.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import ssl
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from . import logregister
from .admin_key import NEVER, AdminKeys, read_admin_key_file
from .api import is_loopback, parse_trusted_proxies, urlsplit
from .devices import DEFAULT_MAX_DEVICES
from .journal import verify as verify_journal
from .users import IDLE_TTL_S

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
MIN_PYTHON = (3, 11)
OPTIONAL_PACKAGES = {"PySide6": "the desktop app"}
MIN_FREE_BYTES = 100 * 1024 * 1024
LOW_FREE_BYTES = 1024 * 1024 * 1024
POSIX = os.name != "nt"


@dataclass(frozen=True)
class Check:
    status: str
    name: str
    detail: str
    fix: str = ""


def _others_can_read(path: Path) -> bool:
    try:
        return bool(path.stat().st_mode & 0o077)
    except OSError:
        return False


def _python() -> list[Check]:
    v = sys.version_info
    if (v.major, v.minor) >= MIN_PYTHON:
        return [Check(PASS, "Python", f"{v.major}.{v.minor}.{v.micro}")]
    return [Check(FAIL, "Python", f"{v.major}.{v.minor} is too old",
                  f"install Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer")]


def _data_folder(home: Path) -> list[Check]:
    if not home.exists():
        return [Check(WARN, "data folder", f"{home} does not exist yet",
                      "run: python -m mahiki init")]
    out = []
    if not os.access(home, os.W_OK):
        out.append(Check(FAIL, "data folder", f"{home} is not writable", "give your user write access to it"))
    elif not POSIX:
        out.append(Check(WARN, "data folder", "permissions are not checked on Windows",
                         "restrict the folder to your account in its Security settings"))
    elif _others_can_read(home):
        out.append(Check(WARN, "data folder", f"{home} is readable by other users",
                         f"chmod 700 {home}"))
    else:
        out.append(Check(PASS, "data folder", f"{home} is writable and private"))
    for name in ("users.db", "auth.jsonl", "admin.json"):
        path = home / name
        if POSIX and path.exists() and _others_can_read(path):
            out.append(Check(WARN, name, "readable by other users", f"chmod 600 {path}"))
    return out


def _admin(home: Path, env: Mapping[str, str]) -> list[Check]:
    out = []
    key_file = env.get("MAHIKI_ADMIN_KEY_FILE") or None
    env_key = env.get("MAHIKI_ADMIN_KEY") or None
    if key_file and env_key:
        out.append(Check(FAIL, "admin key", "both MAHIKI_ADMIN_KEY and MAHIKI_ADMIN_KEY_FILE are set",
                         "unset MAHIKI_ADMIN_KEY and keep only the file"))
    elif key_file:
        try:
            read_admin_key_file(key_file)
            out.append(Check(PASS, "admin key file", "readable by its owner only, and usable"))
        except ValueError as exc:
            out.append(Check(FAIL, "admin key file", str(exc),
                             f"keep one line with a key of at least 20 characters, and chmod 600 {key_file}"))
    elif env_key:
        if len(env_key) < 20:
            out.append(Check(FAIL, "admin key", "MAHIKI_ADMIN_KEY is shorter than 20 characters",
                             "use a longer key in a file"))
        out.append(Check(WARN, "admin key", "MAHIKI_ADMIN_KEY is visible in process lists",
                         "move the key to a file and set MAHIKI_ADMIN_KEY_FILE"))
    else:
        out.append(Check(PASS, "admin key", "none set, so HTTP user creation is off (the safe default)"))
    try:
        stored = AdminKeys(home).stored_digest()
    except OSError:
        stored = NEVER
    if stored == NEVER:
        out.append(Check(FAIL, "stored admin key", "admin.json exists but cannot be read",
                         "run: python -m mahiki rotate-admin-key, then save the new key"))
    elif stored is not None:
        out.append(Check(PASS, "stored admin key", "a rotated key is stored and in use"))
    return out


def _tls(env: Mapping[str, str]) -> list[Check]:
    cert = env.get("MAHIKI_TLS_CERT") or None
    key = env.get("MAHIKI_TLS_KEY") or None
    if not cert and not key:
        return [Check(PASS, "TLS", "not set (fine for this machine only; other machines need it)")]
    if not (cert and key):
        return [Check(FAIL, "TLS", "only one of MAHIKI_TLS_CERT and MAHIKI_TLS_KEY is set",
                      "set both, or neither")]
    out = []
    missing = [p for p in (cert, key) if not Path(p).is_file()]
    if missing:
        return [Check(FAIL, "TLS", f"file not found: {missing[0]}",
                      "make the certificate and key first (see docs/SERVER.md)")]
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(certfile=cert, keyfile=key)
        out.append(Check(PASS, "TLS", "certificate and key match. Expiry is not checked here: "
                                      "run openssl x509 -noout -enddate -in CERT"))
    except (ssl.SSLError, OSError, ValueError):
        out.append(Check(FAIL, "TLS", "certificate and key do not match or cannot be loaded",
                         "make a new certificate and key pair (see docs/SERVER.md)"))
    if POSIX and _others_can_read(Path(key)):
        out.append(Check(WARN, "TLS key", "readable by other users", f"chmod 600 {key}"))
    return out


def _bind(host: str, port: int, tls: bool, accept_plain: bool) -> list[Check]:
    if not 0 <= port <= 65535:
        return [Check(FAIL, "port", f"{port} is outside 0-65535", "choose a port from 0 to 65535")]
    if not is_loopback(host):
        if tls:
            status, detail, fix = PASS, f"{host} needs TLS and TLS is set", ""
        elif accept_plain:
            status, detail, fix = WARN, f"plain HTTP on {host}: anyone on that network can read it", \
                "add --tls-cert and --tls-key"
        else:
            status, detail, fix = FAIL, f"{host} is a network address and TLS is not set, so the server refuses to start", \
                "add --tls-cert and --tls-key, or --accept-plain-http if you accept plain HTTP"
        out = [Check(status, "bind address", detail, fix)]
    else:
        out = [Check(PASS, "bind address", f"{host} is this machine only")]
    if port != 0:
        try:
            with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
                s.bind((host, port))
            out.append(Check(PASS, "port", f"{port} is free on {host}"))
        except OSError as exc:
            if getattr(exc, "errno", None) in (98, 10048):  # address in use (Linux, Windows)
                out.append(Check(WARN, "port", f"{port} is already in use", "choose another with --port"))
            else:
                out.append(Check(FAIL, "port", f"cannot use {host}:{port} ({exc.strerror or exc})",
                                 "check the address exists on this machine, or use 127.0.0.1"))
    return out


def _proxies(env: Mapping[str, str]) -> list[Check]:
    raw = [p for p in env.get("MAHIKI_TRUSTED_PROXIES", "").split(",") if p.strip()]
    try:
        parse_trusted_proxies(raw)
    except ValueError as exc:
        return [Check(FAIL, "trusted proxies", str(exc), "list only IP addresses in MAHIKI_TRUSTED_PROXIES")]
    if not raw:
        return [Check(PASS, "trusted proxies", "none (the connection address is used)")]
    return [Check(PASS, "trusted proxies", f"{len(raw)} listed")]


def _packages() -> list[Check]:
    out = []
    for name, use in OPTIONAL_PACKAGES.items():
        if importlib.util.find_spec(name) is None:
            out.append(Check(WARN, f"package {name}", f"not installed; {use} needs it", f"pip install {name}"))
        else:
            out.append(Check(PASS, f"package {name}", "installed"))
    return out


def _disk(home: Path) -> list[Check]:
    probe = home
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    free = shutil.disk_usage(probe).free
    mb = free // (1024 * 1024)
    if free < MIN_FREE_BYTES:
        return [Check(FAIL, "disk space", f"only {mb} MB free", "free up disk space before you run the server")]
    if free < LOW_FREE_BYTES:
        return [Check(WARN, "disk space", f"{mb} MB free", "free up some space; the data grows over time")]
    return [Check(PASS, "disk space", f"{mb} MB free")]


def _devices(home: Path, env: Mapping[str, str]) -> list[Check]:
    """Registered devices, read from the database (the live slots exist only while the server runs).
    'Seen recently' means a request within the idle time, the same rule the server uses for a slot."""
    db = home / "users.db"
    if not db.is_file():
        return [Check(WARN, "devices", "no devices registered; the server refuses every client until one is added",
                      "mahiki device add --user NAME --name \"Phone\"")]
    try:
        limit = int(env.get("MAHIKI_MAX_DEVICES") or DEFAULT_MAX_DEVICES)
    except ValueError:
        limit = DEFAULT_MAX_DEVICES
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT d.name, d.last_seen, d.revoked FROM devices d").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        rows = []  # no devices table yet: nothing registered
    live = [r for r in rows if not r[2]]
    if not live:
        return [Check(WARN, "devices", "no devices registered; the server refuses every client until one is added",
                      "mahiki device add --user NAME --name \"Phone\"")]
    now = time.time()
    seen = [r[0] for r in live if r[1] and now - r[1] <= IDLE_TTL_S]
    detail = (f"{len(live)} registered, {len(seen)} of {limit} slots used in the last "
              f"{IDLE_TTL_S // 60} minutes" + (f": {', '.join(seen)}" if seen else ""))
    return [Check(PASS, "devices", detail)]


def _alerts(home: Path) -> list[Check]:
    """Owner alerts from the auth journal, last 24 hours: approvals locked after wrong keys."""
    path = home / "auth.jsonl"
    if not path.is_file():
        return []
    cutoff = time.time() - 24 * 3600
    hits: list[tuple[str, float]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("event") == "approval_locked" and float(rec.get("ts", 0)) >= cutoff:
            hits.append((str(rec.get("who", "")), float(rec["ts"])))
    if not hits:
        return []
    names: dict[str, str] = {}
    db = home / "users.db"
    if db.is_file():
        try:
            conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
            try:
                names = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM users")}
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    return [Check(WARN, "alert: approvals locked",
                  f"{names.get(who, 'a user')} had approvals locked at "
                  f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(ts))} after wrong approval keys (15 minutes)",
                  "check the account; if it was not you, disable the user with mahiki disable NAME")
            for who, ts in hits]


def _databases(home: Path) -> list[Check]:
    out = []
    dbs = [p for p in [home / "users.db", *sorted((home / "users").glob("*/*.db"))] if p.is_file()]
    for db in dbs:
        label = db.relative_to(home).as_posix()
        try:
            conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
            try:
                result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                conn.close()
        except sqlite3.Error as exc:
            out.append(Check(FAIL, f"database {label}", f"cannot be read ({exc})",
                             "restore this file from a copy of the data folder"))
            continue
        if result == "ok":
            out.append(Check(PASS, f"database {label}", "integrity check ok"))
        else:
            out.append(Check(FAIL, f"database {label}", f"integrity check failed: {result}",
                             "restore this file from a copy of the data folder"))
    key = _server_key()
    journals = [p for p in [home / "auth.jsonl", *sorted((home / "users").glob("*/journal.jsonl"))] if p.is_file()]
    for path, lines in logregister.missing(home).items():
        out.append(Check(FAIL, f"log {path.name}", f"deleted: {lines} line(s) were in {path}",
                         "someone removed it; run `mahiki quarantine-auth-log` to go on (docs/SECURITY.md)"))
    for journal in journals:
        label = journal.relative_to(home).as_posix()
        ok, seq = verify_journal(journal, key)
        if ok:
            out.append(Check(PASS, f"journal {label}", f"chain intact ({seq} records)"))
        else:
            out.append(Check(FAIL, f"journal {label}", f"chain broken after record {seq}",
                             "the file was changed or damaged; restore it from a copy (after an upgrade, run "
                             "`mahiki sign-journals` once)"))
    return out


def _server_key() -> bytes | None:
    from .backup import BackupError, load_key

    try:
        return load_key(None)
    except BackupError:
        return None


def _backup_state(home: Path) -> list[Check]:
    """The server keys, kept outside the data folder, and whether a restore stopped part way."""
    from .backup import key_path, reset_log_path
    from .chainlog import KEY_ENV, KEY_NAME
    from .credit import KEY_ENV as CREDIT_KEY_ENV, KEY_NAME as CREDIT_KEY_NAME
    from .serverkey import key_path as named_key_path
    from .serverlock import marker_path

    out = []
    if _server_key() is not None:
        out.append(Check(PASS, "server key", f"present at {key_path()}"))
    else:
        out.append(Check(WARN, "server key", f"missing at {key_path()}",
                         "the first start makes one; old backups and journals need the key that signed them"))
    # A folder restored on another machine is refused by the audit log and the credit ledger without these.
    for label, pattern, name, env in (("audit key", "users/*/audit.jsonl.head", KEY_NAME, KEY_ENV),
                                      ("credit key", "users/*/credit.head.json", CREDIT_KEY_NAME, CREDIT_KEY_ENV)):
        path = named_key_path(name, env)
        if any(home.glob(pattern)) and not path.is_file():
            out.append(Check(FAIL, label, f"missing at {path}, and this data was signed with it",
                             "copy the key folder from the old server (docs/OPERATIONS.md)"))
    if marker_path(home).is_file():
        out.append(Check(FAIL, "restore", f"a restore did not finish ({marker_path(home).name} is there)",
                         "check the data folder and the one moved aside, then remove the marker"))
    else:
        out.append(Check(PASS, "restore", "nothing unfinished"))
    out.append(Check(PASS, "key-reset log", f"{'present' if reset_log_path().is_file() else 'none yet'} ({reset_log_path()})"))
    return out


RECOMMENDED_MODELS = ("qwen3.5:9b", "qwen2.5-coder:7b", "phi4-mini")
OLLAMA_TIMEOUT_S = 3.0


def ollama_checks(env: Mapping[str, str], check: Callable[..., tuple[bool, set[str]]] | None = None) -> list[Check]:
    """Ollama on THIS machine only, and which recommended models are pulled. Makes one request to
    loopback with a 3 second timeout. Only runs when asked (`doctor --check-ollama`)."""
    from .init_cmd import _with_tag, check_ollama

    check = check or check_ollama
    base = env.get("MAHIKI_LOCAL_URL") or "http://127.0.0.1:11434"
    host = urlsplit(base).hostname or ""
    if not is_loopback(host):
        return [Check(FAIL, "Ollama", f"{base} is not this machine, and this check only looks here",
                      "set MAHIKI_LOCAL_URL to http://127.0.0.1:11434 or another loopback address")]
    running, installed = check(base, timeout=OLLAMA_TIMEOUT_S)
    if not running:
        return [Check(WARN, "Ollama", f"does not answer at {base}",
                      "start it: open the Ollama app, or run: ollama serve")]
    out = [Check(PASS, "Ollama", f"answers at {base}")]
    for model in RECOMMENDED_MODELS:
        if _with_tag(model) in installed:
            out.append(Check(PASS, f"model {model}", "pulled"))
        else:
            out.append(Check(WARN, f"model {model}", "not pulled", f"ollama pull {model}"))
    return out


def run_checks(home: Path, env: Mapping[str, str], host: str = "127.0.0.1", port: int = 8765,
               accept_plain: bool = False, check_ollama: bool = False,
               ollama: Callable[..., tuple[bool, set[str]]] | None = None) -> list[Check]:
    """All checks. Read-only and offline unless check_ollama is set, which asks loopback only."""
    tls = bool(env.get("MAHIKI_TLS_CERT") and env.get("MAHIKI_TLS_KEY"))
    checks = _python() + _data_folder(home) + _admin(home, env) + _tls(env)
    checks += _bind(host, port, tls, accept_plain) + _proxies(env) + _packages() + _disk(home)
    checks += _databases(home) + _backup_state(home) + _devices(home, env) + _alerts(home)
    if check_ollama:
        checks += ollama_checks(env, ollama)
    else:
        checks.append(Check(PASS, "Ollama", "not checked (add --check-ollama to ask this machine)"))
    return checks


def render(checks: list[Check]) -> tuple[str, int]:
    lines = []
    for c in checks:
        lines.append(f"{c.status:<4}  {c.name}: {c.detail}")
        if c.fix and c.status != PASS:
            lines.append(f"      fix: {c.fix}")
    failed = sum(1 for c in checks if c.status == FAIL)
    warned = sum(1 for c in checks if c.status == WARN)
    lines.append(f"{len(checks)} checks: {failed} failed, {warned} warnings.")
    return "\n".join(lines), 1 if failed else 0

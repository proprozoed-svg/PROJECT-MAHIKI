"""`mahiki init --guided`: walks a new owner through the first setup in plain questions.

Steps: the data folder, an optional admin key file, the first user, and how other computers will
connect (TLS). `--dry-run` asks the same questions and prints what it would do, and changes nothing:
no folder, no file, no database, no key is made.

Keys are shown once and never logged. The admin key file is created with exclusive create, so an
existing file is never overwritten.
"""
from __future__ import annotations

import os
import secrets
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path

from .backup import load_key
from .admin_key import read_admin_key_file
from .service import ApiError

POSIX = os.name != "nt"
Out = Callable[[str], None]
Ask = Callable[[str], str]


def _yes(answer: str, default: bool) -> bool:
    text = answer.strip().lower()
    if not text:
        return default
    return text in ("y", "yes")


def _existing_users(home: Path) -> int:
    """Count users without creating anything: a missing database counts as no users."""
    db_path = home / "users.db"
    if not db_path.is_file():
        return 0
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def run_guided(home: Path, env: Mapping[str, str], *, dry_run: bool, name: str | None,
               service_factory: Callable[[Path], object] | None = None,
               ask: Ask = input, out: Out = print) -> int:
    out("MAHIKI guided setup" + (" (dry run: nothing will be changed)" if dry_run else ""))
    out("I will ask a few questions. Press Enter to take the answer in brackets.")
    out("")

    # 1. Data folder
    default_home = str(home)
    answer = ask(f"Where should MAHIKI keep its data? [{default_home}]: ").strip()
    home = Path(answer).expanduser() if answer else home
    folder_exists = home.is_dir()
    if not folder_exists:
        out(f"Would create the data folder {home}" if dry_run else f"Creating the data folder {home}")
    if not dry_run and not folder_exists:
        home.mkdir(parents=True, exist_ok=True)
        if POSIX:
            os.chmod(home, 0o700)
    out("")

    # 2. Admin key file (optional)
    key_path = None
    if _yes(ask("Do you want to add users over the network later? This needs an admin key file. [y/N]: "), False):
        default_key = str(home / "admin.key")
        answer = ask(f"Where should the admin key file go? [{default_key}]: ").strip()
        key_path = Path(answer).expanduser() if answer else Path(default_key)
        if key_path.exists():
            out(f"{key_path} already exists, so I will not overwrite it. Keeping it as it is.")
            key_path = None
        elif dry_run:
            out(f"Would create the admin key file {key_path} (readable by you only). "
                "A new key would be shown once.")
        else:
            key = "adm_" + secrets.token_urlsafe(32)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(key_path, flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(key + "\n")
            read_admin_key_file(key_path)  # proves the file meets the server's rules
            out(f"Created the admin key file {key_path}. Its key, shown once; save it now:")
            out(key)
    out("")

    # 3. First user
    existing = _existing_users(home)
    if existing:
        out(f"{existing} user(s) already exist, so no user is created here.")
    else:
        if not name:
            name = ask("Your name, for signing in: ").strip()
        if dry_run:
            out(f"Would create the first user {name or '(no name given)'}; their key would be shown once.")
        elif not name:
            out("No name given, so no user was created. Run this again, or use: mahiki adduser \"Your Name\"")
        else:
            if service_factory is None:
                from .models import build_models
                from .service import Service

                service = Service(home, build_models(), journal_key=load_key(None, create=True))
            else:
                service = service_factory(home)
            try:
                created = service.create_user(name)
                out(f"Created user {created['user']['name']}. Their key, shown once; save it now:")
                out(created["key"])
            except ApiError as exc:
                out(exc.message)
                return 1
            finally:
                service.close()
    out("")

    # 4. How others connect
    out("Who will connect to this server?")
    out("  1) Only this computer (the default; no certificate needed)")
    out("  2) Other computers on my network, and I already have a certificate and key")
    out("  3) Other computers on my network, and I will make a certificate later")
    choice = ask("Choose 1, 2 or 3 [1]: ").strip() or "1"
    out("")
    if choice == "2":
        cert = ask("Path to the certificate file (PEM): ").strip()
        key = ask("Path to the key file (PEM): ").strip()
        if not (Path(cert).is_file() and Path(key).is_file()):
            out("Those files were not found. Fix the paths, then run this again. Nothing is set up for TLS yet.")
            return 1
        serve = f"python3 -m mahiki serve --host ADDRESS --tls-cert {cert} --tls-key {key}"
    elif choice == "3":
        serve = "python3 -m mahiki serve --host ADDRESS --tls-cert CERT --tls-key KEY"
        out("Make the certificate and key with the openssl command in docs/SERVER.md, then use:")
        out(f"  {serve}")
    else:
        serve = "python3 -m mahiki serve"

    # 5. What to do next
    out("Next steps:")
    out(f"  Set the data folder for every command:  MAHIKI_HOME={home}")
    if key_path is not None:
        out(f"  Point the server at the key file:       MAHIKI_ADMIN_KEY_FILE={key_path}")
    out(f"  Start the server:                       {serve}")
    out("  Check the setup:                        python3 -m mahiki doctor")
    if dry_run:
        out("")
        out("Dry run: nothing was changed.")
    return 0

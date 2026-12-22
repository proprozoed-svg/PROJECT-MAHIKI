"""Backup and restore of the whole MAHIKI data folder.

- Snapshot: each SQLite file is copied with the SQLite backup API, so the copy is consistent even
  while the server writes. Journals (*.jsonl hash chains) are cut back to their last complete line.
  Other files are copied as they are.
- Archive: one zip with manifest.json (SHA-256 and size of every file) and the files under data/.
- Verified before it is kept: the zip is extracted into a temp folder and checked. Every database
  passes PRAGMA integrity_check, every journal chain verifies, and every file matches the manifest.
  A failed backup is never kept.
- Encryption (optional, --encrypt): scrypt from the standard library turns the passphrase into a key,
  then AES-256-GCM from the `cryptography` package encrypts the zip. That package is optional: without
  it, encrypted backups are refused with a message. See ARCHITECTURE.md.
- Restore: verifies the archive first, extracts beside the data folder, and only then swaps it in.
  Refuses when the data folder already holds data unless overwrite is given; the old folder is moved
  aside, never deleted.
- Retention: keeps the newest N backups that carry this module's file names. Nothing else is deleted.
- Not covered: a backup is not atomic across files (each file is copied at its own moment), and a
  person who rewrites the manifest and the archive together can hide a change when there is no
  encryption. See README NOT_BUILT.
"""
from __future__ import annotations

import calendar
import contextlib
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import unicodedata
import zipfile
import zlib
from pathlib import Path
from typing import Any

from . import logregister
from .chainlog import verify_log
from .journal import file_lock, head_ends_at, head_mac, read_head, verify_chain
from .journal import verify as verify_journal

BACKUP_PREFIX = "mahiki-backup-"
PLAIN_SUFFIX = ".zip"
ENCRYPTED_SUFFIX = ".zip.enc"
NAME_RE = re.compile(r"mahiki-backup-\d{8}-\d{6}(?:-[0-9a-f]{4})?\.zip(?:\.enc)?")
MAGIC = b"MAHIKI-BK1\n"
SALT_BYTES = 16
NONCE_BYTES = 12
SCRYPT_N = 2 ** 17  # ~128 MiB per derivation; a stolen file takes far longer to try passphrases against
SCRYPT_R = 8
SCRYPT_P = 1
MIN_PASSPHRASE = 12
JOURNAL_PATH = re.compile(r"auth\.jsonl|users/[^/]+/journal\.jsonl")  # the server's own; not a user's file so named
AUDIT_PATH = re.compile(r"(?:users/[^/]+|notify)/audit\.jsonl")  # signed by its own key, so it is copied with its head
CREDIT_PATH = re.compile(r"users/[^/]+/credit\.db")
CREDIT_HEAD = "credit.head.json"
DB_COPY_DEADLINE_S = 10  # a database held exclusively this long fails the backup instead of hanging it
KEY_NAME = "backup.key"  # the server's signing key: never copied into a backup
MAC_FIELD = "mac"
MAX_RESTORE_BYTES = 2 * 1024 ** 3  # total data a restore will write
MAX_MANIFEST_BYTES = 64 * 1024 ** 2
MAX_MEMBERS = 10_000  # files in one backup; checked before anything is written
CHUNK = 1 << 20
_DRIVE = re.compile(r"^[A-Za-z]:")
INSIDE_LOCK = ".mahiki.lock"  # see serverlock.inside_lock_path


def _is_internal(rel: str) -> bool:
    """Files MAHIKI itself makes and does not back up as files: SQLite's sidecars next to a .db (the .db is
    copied with SQLite's backup API instead), lock files, and the signed heads, which are written together
    with the log or ledger they belong to. A user's own file named draft.tmp or plan.head IS backed up."""
    if re.search(r"\.db-(journal|wal|shm)$", rel) or rel == INSIDE_LOCK:
        return True
    log = re.sub(r"\.(head|lock|head\.tmp|tmp)$", "", rel)
    if log != rel and (JOURNAL_PATH.fullmatch(log) or AUDIT_PATH.fullmatch(log)):
        return True
    return bool(re.fullmatch(r"users/[^/]+/credit\.head\.(json|json\.tmp|tmp)", rel))


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def name_problem(rel: str) -> str | None:
    """Why a member or manifest name is refused on every OS, or None. Refused everywhere, not only on
    Windows, so a backup made on one system restores on another."""
    if ":" in rel:
        return "colon in name"
    for part in rel.split("/"):
        if part.endswith(" ") or part.endswith("."):
            return "name ends with a dot or a space"
        if part.split(".")[0].rstrip(" ").upper() in _RESERVED:
            return "reserved device name"
    return None


def safe_rel(name: str) -> bool:
    """A relative, forward-slash path with no '..' part, no drive letter, no backslash, and no name
    that a file system elsewhere would refuse or misread."""
    if not name or name.startswith("/") or "\\" in name or _DRIVE.match(name):
        return False
    if ".." in name.split("/") or "" in name.split("/")[:-1]:
        return False
    return name_problem(name) is None


class BackupError(Exception):
    """A backup, archive or restore that failed a check. The message says which check."""


class RestoreRefused(BackupError):
    pass


def _aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise BackupError(
            "encryption needs the 'cryptography' package (pip install cryptography); "
            "without it, back up without --encrypt"
        ) from None
    return AESGCM


def _derive(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        passphrase.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
        dklen=32, maxmem=256 * 1024 * 1024,
    )


def _check_passphrase(passphrase: str) -> None:
    if len(passphrase) < MIN_PASSPHRASE:
        raise BackupError(f"passphrase must be at least {MIN_PASSPHRASE} characters")


def encrypt(raw: bytes, passphrase: str) -> bytes:
    _check_passphrase(passphrase)
    AESGCM = _aesgcm()
    salt, nonce = os.urandom(SALT_BYTES), os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(_derive(passphrase, salt)).encrypt(nonce, raw, MAGIC)
    return MAGIC + salt + nonce + ciphertext


# Format v2 (written now): streamed in 1 MiB chunks, so the ciphertext is never a second full copy.
#   MAGIC2 | salt (16) | nonce prefix (8) | then per chunk: length (4, big endian) | AES-GCM(chunk)
#   chunk nonce = prefix + chunk index (4); AAD = MAGIC2 + chunk index (8) + final flag (1).
#   The last chunk has final flag 1, so a cut-off or extended file fails. v1 (MAGIC) still opens.
MAGIC2 = b"MAHIKI-BK2\n"
CHUNK = 1 << 20


def _chunk_aad(index: int, final: bool) -> bytes:
    return MAGIC2 + index.to_bytes(8, "big") + (b"\x01" if final else b"\x00")


def encrypt_to(src, out, passphrase: str) -> None:
    """Write the v2 encrypted form of `src` (bytes, or a binary file object) to the open file `out`.

    Reads and writes one chunk at a time, so a large backup file is never held in memory whole."""
    _check_passphrase(passphrase)
    AESGCM = _aesgcm()
    reader = io.BytesIO(src) if isinstance(src, (bytes, bytearray)) else src
    salt, prefix = os.urandom(SALT_BYTES), os.urandom(8)
    aes = AESGCM(_derive(passphrase, salt))
    out.write(MAGIC2 + salt + prefix)
    piece = reader.read(CHUNK)
    index = 0
    while True:
        following = reader.read(CHUNK)
        final = following == b""
        sealed = aes.encrypt(prefix + index.to_bytes(4, "big"), piece, _chunk_aad(index, final))
        out.write(len(sealed).to_bytes(4, "big"))
        out.write(sealed)
        if final:
            return
        piece, index = following, index + 1


def decrypt_stream(src, out, passphrase: str) -> None:
    """Decrypt a v2 file object `src` into the file object `out`, one chunk at a time."""
    AESGCM = _aesgcm()
    head = src.read(len(MAGIC2) + SALT_BYTES + 8)
    if not head.startswith(MAGIC2) or len(head) < len(MAGIC2) + SALT_BYTES + 8:
        raise BackupError("not an encrypted MAHIKI backup")
    salt = head[len(MAGIC2):len(MAGIC2) + SALT_BYTES]
    prefix = head[len(MAGIC2) + SALT_BYTES:]
    aes = AESGCM(_derive(passphrase, salt))
    index = 0
    while True:
        size_bytes = src.read(4)
        if len(size_bytes) != 4:
            raise BackupError("encrypted backup is cut short; nothing restored")
        size = int.from_bytes(size_bytes, "big")
        if size < 16 or size > CHUNK + 16:
            raise BackupError("encrypted backup is damaged or changed; nothing restored")
        sealed = src.read(size)
        if len(sealed) != size:
            raise BackupError("encrypted backup is cut short; nothing restored")
        nonce = prefix + index.to_bytes(4, "big")
        try:
            out.write(aes.decrypt(nonce, sealed, _chunk_aad(index, False)))
            final = False
        except Exception:
            try:
                out.write(aes.decrypt(nonce, sealed, _chunk_aad(index, True)))
                final = True
            except Exception:
                raise BackupError("wrong passphrase, or the backup file was changed") from None
        index += 1
        if final:
            if src.read(1) != b"":
                raise BackupError("encrypted backup has data after its end; nothing restored")
            return


def decrypt_v2(blob: bytes, passphrase: str) -> bytes:
    AESGCM = _aesgcm()
    start = len(MAGIC2) + SALT_BYTES + 8
    if not blob.startswith(MAGIC2) or len(blob) < start:
        raise BackupError("not an encrypted MAHIKI backup")
    salt = blob[len(MAGIC2):len(MAGIC2) + SALT_BYTES]
    prefix = blob[len(MAGIC2) + SALT_BYTES:start]
    aes = AESGCM(_derive(passphrase, salt))
    out = bytearray()
    pos, index = start, 0
    while True:
        if pos + 4 > len(blob):
            raise BackupError("encrypted backup is cut short; nothing restored")
        size = int.from_bytes(blob[pos:pos + 4], "big")
        pos += 4
        if size < 16 or size > CHUNK + 16 or pos + size > len(blob):
            raise BackupError("encrypted backup is damaged or changed; nothing restored")
        sealed = blob[pos:pos + size]
        pos += size
        nonce = prefix + index.to_bytes(4, "big")
        try:
            out += aes.decrypt(nonce, sealed, _chunk_aad(index, False))
            final = False
        except Exception:
            try:
                out += aes.decrypt(nonce, sealed, _chunk_aad(index, True))
                final = True
            except Exception:  # wrong passphrase, or the file was changed
                raise BackupError("wrong passphrase, or the backup file was changed") from None
        index += 1
        if final:
            if pos != len(blob):
                raise BackupError("encrypted backup has data after its end; nothing restored")
            return bytes(out)


def is_encrypted(blob: bytes) -> bool:
    return blob.startswith(MAGIC) or blob.startswith(MAGIC2)


def decrypt(blob: bytes, passphrase: str) -> bytes:
    if blob.startswith(MAGIC2):
        return decrypt_v2(blob, passphrase)
    return _decrypt_v1(blob, passphrase)


def _decrypt_v1(blob: bytes, passphrase: str) -> bytes:
    AESGCM = _aesgcm()
    head = len(MAGIC) + SALT_BYTES + NONCE_BYTES
    if not blob.startswith(MAGIC) or len(blob) <= head:
        raise BackupError("not an encrypted MAHIKI backup")
    salt = blob[len(MAGIC):len(MAGIC) + SALT_BYTES]
    nonce = blob[len(MAGIC) + SALT_BYTES:head]
    try:
        return AESGCM(_derive(passphrase, salt)).decrypt(nonce, blob[head:], MAGIC)
    except Exception:  # InvalidTag: wrong passphrase, or the file was changed
        raise BackupError("wrong passphrase, or the backup file was changed") from None


_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _open_new_private(path: Path):
    """Create a NEW file for writing, mode 0600, the same way as _write_private."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NO_FOLLOW, 0o600)
    os.chmod(path, 0o600)
    return os.fdopen(fd, "wb")


def _write_private(path: Path, data: bytes) -> None:
    """Create a NEW file, mode 0600. Never follows a symlink and never overwrites: O_EXCL fails if
    anything, a link included, is already at that name."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NO_FOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(path, 0o600)  # the umask cannot widen it


def key_path() -> Path:
    """Where the server key lives: MAHIKI_BACKUP_KEY, else the OS config folder. Never the data folder,
    so someone who can write the data folder cannot also sign a backup with it."""
    given = os.environ.get("MAHIKI_BACKUP_KEY")
    if given:
        return Path(given)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "mahiki" / KEY_NAME


def load_key(home: str | Path | None, create: bool = False) -> bytes:
    """The server's signing key (see key_path). `home` is only used for messages."""
    path = key_path()
    if home is None and not path.is_file() and not create:
        raise BackupError("no server key given: pass the key file kept for this server (--key-file)")
    if path.is_file():
        data = path.read_bytes()
        if len(data) != 32:
            raise BackupError(f"{KEY_NAME} is not a 32-byte key; nothing done")
        return data
    if not create:
        raise BackupError(f"no server key at {path}: give --key-file with the key file kept for this server")
    path.parent.mkdir(parents=True, exist_ok=True)
    key = os.urandom(32)
    _write_private(path, key)
    return key


# --- admin changes: kept OUTSIDE the backup, so a restore cannot undo them ----------------------

RESET_LOG = "key-resets.log"
RESTORED_TASK = "stopped by a restore; start it again if you still need it"


def reset_log_path() -> Path:
    return key_path().parent / RESET_LOG


def record_change(event: str, **fields: str) -> None:
    """Append one change that a restore must not undo: a new key, a disabled, enabled or deleted account, a
    revoked device, a new admin key. Keys appear only as hashes. The change itself always goes ahead: when the
    line cannot be written the owner is told, because locking someone out matters more than the log."""
    line = json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event, **fields},
                      sort_keys=True)
    try:
        path = reset_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _NO_FOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        print(f"Warning: this change could not be noted for later restores ({exc}). "
              "After restoring an older backup, make the change again.", file=sys.stderr)


HOME_ID = "home.id"


def home_id(home: str | Path) -> str:
    """Tells one server's data from another's. Kept in home.id, so that starting a new login journal (recovery) does
    not change it. Data from before that file existed is named by the hash of the first line of its login journal."""
    try:
        saved = (Path(home) / HOME_ID).read_text(encoding="ascii").strip()
        if re.fullmatch(r"[0-9a-f]{64}", saved):
            return saved
    except (OSError, ValueError):
        pass
    try:
        with (Path(home) / "auth.jsonl").open("rb") as fh:
            first = fh.readline()
    except OSError:
        return ""
    return hashlib.sha256(first).hexdigest() if first.endswith(b"\n") else ""


def pin_home_id(home: str | Path) -> None:
    """Write home.id once: the id this data already has, or a new one for an empty home."""
    path = Path(home) / HOME_ID
    if not os.path.lexists(path):
        with contextlib.suppress(FileExistsError):  # another process was first
            _write_private(path, (home_id(home) or os.urandom(32).hex()).encode("ascii") + b"\n")


def settle_home(home: str | Path) -> None:
    """Give the data its id, and when the folder was moved or renamed, bring along the records of where its logs ended.
    If home.id is gone or was swapped, the folder is recognised by its accounts."""
    home = Path(home)
    ids: set[str] = set()
    accounts = home / "users.db"
    if accounts.is_file():
        with contextlib.suppress(sqlite3.Error), \
                contextlib.closing(sqlite3.connect(f"{accounts.absolute().as_uri()}?mode=ro", uri=True)) as db:
            ids = {row[0] for row in db.execute("SELECT id FROM users")}
    pin_home_id(home)
    logregister.settle(home, home_id(home), ids)


def _archive_created(raw) -> str:
    with zipfile.ZipFile(raw if isinstance(raw, Path) else io.BytesIO(raw)) as zf:
        return str(json.loads(zf.read("manifest.json")).get("created_utc", ""))


def _changes_since(backup_created: str) -> list[dict[str, Any]]:
    path = reset_log_path()
    if not path.is_file():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
            # The same second counts: applying a change that the backup already has is harmless.
            if entry.get("at", "") >= backup_created:
                entries.append(entry)
        except (ValueError, AttributeError, TypeError):
            raise BackupError(f"the key-reset log is damaged ({path}); nothing restored") from None
    return entries


def reapply_resets(home: Path, backup_created: str, notes: list[str] | None = None) -> int:
    """Put back every admin change made after the backup, then end every session. Returns how many were put back.

    A deleted account returns disabled, not gone: a restore may be meant to bring it back, and that is for the
    owner to decide. Tasks that were active in the backup are cancelled (dry runs, which change nothing, stay), because
    they may have finished since, and a second run could repeat something that was approved once."""
    home = Path(home)
    users_db = home / "users.db"
    if not users_db.is_file():
        return 0
    notes = notes if notes is not None else []
    this_home, reapplied = home_id(home), 0
    conn = sqlite3.connect(str(users_db))
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
        if "disabled" not in columns:  # a backup made by an older version
            conn.execute("ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")
        for entry in _changes_since(backup_created):  # oldest first, so the newest change wins
            event, user, changed = entry.get("event", "key_reset"), entry.get("user"), 0
            if event == "key_reset":
                changed = conn.execute("UPDATE users SET key_hash = ? WHERE id = ?",
                                       (entry["key_hash"], user)).rowcount
            elif event in ("user_disabled", "user_enabled", "user_deleted"):
                changed = conn.execute("UPDATE users SET disabled = ? WHERE id = ?",
                                       (int(event != "user_enabled"), user)).rowcount
                if changed and event == "user_deleted":
                    notes.append(f"account {user[:12]} was deleted after this backup: it is back, but disabled")
            elif event == "device_revoked" and "devices" in tables:
                changed = conn.execute("UPDATE devices SET revoked = 1 WHERE id = ?", (entry["device"],)).rowcount
            elif event == "admin_key" and this_home and entry.get("home") == this_home:
                _write_private_over(home / "admin.json", json.dumps({"digest": entry["key_hash"]}).encode())
                _write_private_over(home / "admin.rotated", b"rotated\n")
                changed = 1
            reapplied += changed
        conn.execute("UPDATE users SET session_gen = session_gen + 1")  # ends every session
        conn.commit()
    finally:
        conn.close()
    if reapplied:
        notes.append(f"{reapplied} account, device or key change(s) made after this backup were kept")
    stopped = _stop_restored_tasks(home / "background.db")
    if stopped:
        notes.append(f"{stopped} task(s) that were active in this backup were stopped, so nothing runs twice")
    dropped = _drop_restored_alerts(home / "notify" / "outbox.db")
    if dropped:
        notes.append(f"{dropped} waiting alert(s) in this backup were dropped, so none is sent twice")
    return reapplied


def _drop_restored_alerts(db_path: Path) -> int:
    """Alerts that were waiting when the backup was made were probably sent since."""
    if not db_path.is_file():
        return 0
    conn = sqlite3.connect(str(db_path))
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'outbox'").fetchone():
            return 0
        dropped = conn.execute("UPDATE outbox SET state = 'failed', body = '', to_number = '', last_error = ?"
                               " WHERE state = 'queued'", ("dropped by a restore",)).rowcount
        conn.commit()
        return dropped
    finally:
        conn.close()


def _write_private_over(path: Path, data: bytes) -> None:
    path.unlink(missing_ok=True)
    _write_private(path, data)


def _stop_restored_tasks(db_path: Path) -> int:
    if not db_path.is_file():
        return 0
    conn = sqlite3.connect(str(db_path))
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'bg_tasks'").fetchone():
            return 0
        stopped = conn.execute("UPDATE bg_tasks SET state = 'cancelled', in_flight = 0, pending = NULL, detail = ?"
                               " WHERE dry_run = 0 AND state IN ('queued', 'running', 'needs_approval')",
                               (RESTORED_TASK,)).rowcount
        conn.commit()
        return stopped
    finally:
        conn.close()


def _carry_switches(old: Path, new: Path, notes: list[str]) -> None:
    """A stop that is on in the folder being replaced stays on: a restore never turns safety off."""
    from . import safe_mode

    if safe_mode.read(old)["engaged"]:
        safe_mode.write(new, True, "restore")
        notes.append("safe mode was on and stays on")
    if (old / "bans.json").is_file():  # who is banned now, not who was when the backup was made
        _write_private_over(new / "bans.json", (old / "bans.json").read_bytes())
        notes.append("bans on addresses stay as they were")
    if _kill_is_on(old / "background.db") and (new / "background.db").is_file():
        conn = sqlite3.connect(str(new / "background.db"))
        try:
            conn.execute("UPDATE bg_kill SET engaged = 1, changed = ?, by_whom = 'restore' WHERE id = 1",
                         (time.time(),))
            conn.commit()
        finally:
            conn.close()
        notes.append("the kill switch was on and stays on")


def _kill_is_on(db_path: Path) -> bool:
    if not db_path.is_file():
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT engaged FROM bg_kill WHERE id = 1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False  # the old folder may be the damaged one that this restore replaces
    return bool(row and row[0])


def _restore_key(home: Path, key: bytes | None) -> bytes:
    return key if key is not None else load_key(home)


def _mac(key: bytes, manifest: dict[str, Any]) -> str:
    body = {k: v for k, v in manifest.items() if k != MAC_FIELD}
    return hmac.new(key, json.dumps(body, sort_keys=True).encode("utf-8"), hashlib.sha256).hexdigest()


def _secure_tree(root: Path) -> None:
    os.chmod(root, 0o700)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames:
            os.chmod(Path(dirpath) / name, 0o700)
        for name in filenames:
            os.chmod(Path(dirpath) / name, 0o600)


def _partial_name(name: str) -> str:
    return f".{name}.{os.urandom(6).hex()}.partial"  # unpredictable: a planted link cannot match it


def _stamp(clock) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime(clock()))


# --- snapshot -----------------------------------------------------------

SQLITE_MAGIC = b"SQLite format 3\x00"


def _is_sqlite(path: Path) -> bool:
    with path.open("rb") as fh:
        return fh.read(16) == SQLITE_MAGIC


def _snapshot(home: Path, out: Path, skip: Path | None,
              report: list[str] | None = None, key: bytes | None = None) -> dict[str, dict[str, Any]]:
    """Copy the data folder into `out`. Returns {relative path: {sha256, bytes}}.

    Skipped items are named in `report` (symlinks, hard links to files elsewhere). A file named *.db
    that is not SQLite (a user's own file) is copied as bytes, so it cannot break the backup.
    """
    entries: dict[str, dict[str, Any]] = {}
    for path, lines in logregister.missing(home).items():
        raise BackupError(f"{path} was deleted ({lines} lines): run `python -m mahiki quarantine-auth-log`, then back up "
                          "again; nothing kept")
    for dirpath, dirnames, filenames in os.walk(home, followlinks=False):
        here = Path(dirpath)
        if skip is not None and here.resolve() == skip:
            dirnames[:] = []
            continue
        for name in list(dirnames):
            if (here / name).is_symlink():  # a symlinked folder is listed here, not in filenames
                dirnames.remove(name)
                if report is not None:
                    report.append("skipped symlink (not followed, not copied): "
                                  f"{(here / name).relative_to(home).as_posix()}")
        for name in filenames:
            src = here / name
            rel = src.relative_to(home).as_posix()
            if src.is_symlink():
                if report is not None:
                    report.append(f"skipped symlink (not followed, not copied): {rel}")
                continue
            if name == KEY_NAME and here == home:
                continue  # the signing key stays out of every backup
            if _is_internal(rel):
                if report is not None and ".db-" in name:
                    report.append(f"not copied (SQLite sidecar file, the database is copied instead): {rel}")
                continue
            info = src.stat()
            if not stat.S_ISREG(info.st_mode):  # a pipe would hang the backup, a socket or device has no content
                if report is not None:
                    report.append(f"skipped (not a regular file): {rel}")
                continue
            if info.st_nlink > 1:
                if report is not None:
                    report.append(f"skipped file with more than one hard link (not copied): {rel}")
                continue
            dst = out / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith(".db") and not _is_sqlite(src):
                shutil.copyfile(src, dst)  # not a database: copied as the bytes it is
            elif name.endswith(".db"):
                with_head = CREDIT_PATH.fullmatch(rel) and (here / CREDIT_HEAD).is_file()
                # A writer signs the ledger's head before it lets go of the write lock, so holding that lock
                # while both are copied gives a pair that agrees.
                gate = sqlite3.connect(str(src), timeout=DB_COPY_DEADLINE_S, isolation_level=None) if with_head else None
                source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5)  # never hang on a lock
                deadline = time.monotonic() + DB_COPY_DEADLINE_S

                def give_up(_status, _left, _total):
                    # SQLite's backup retries a busy database forever; the progress hook ends it.
                    if time.monotonic() > deadline:
                        raise TimeoutError(name)

                try:
                    if gate is not None:
                        try:
                            gate.execute("BEGIN IMMEDIATE")
                        except sqlite3.OperationalError:
                            raise BackupError(f"{name} stayed locked for {DB_COPY_DEADLINE_S} s; backup given up, "
                                              "nothing kept") from None
                        head_body = (here / CREDIT_HEAD).read_bytes()
                        (dst.parent / CREDIT_HEAD).write_bytes(head_body)
                        entries[f"{Path(rel).parent.as_posix()}/{CREDIT_HEAD}"] = _entry(head_body)
                    target = sqlite3.connect(str(dst))
                    try:
                        source.backup(target, pages=-1, sleep=0.1, progress=give_up)  # consistent, even with a writer
                    except TimeoutError:
                        raise BackupError(f"{name} stayed locked for {DB_COPY_DEADLINE_S} s; backup given up, "
                                          "nothing kept") from None
                    finally:
                        target.close()
                finally:
                    source.close()
                    if gate is not None:
                        gate.close()  # ends the empty write transaction
            elif JOURNAL_PATH.fullmatch(rel) or AUDIT_PATH.fullmatch(rel):
                with file_lock(src.with_name(name + ".lock")):  # no line is being written while both are read
                    data = src.read_bytes()
                    head_file = src.with_name(name + ".head")
                    if head_file.exists() and not head_file.is_file():
                        raise BackupError(f"the head of {rel} is not a regular file; nothing kept")
                    head_body = head_file.read_bytes() if head_file.is_file() else None
                    if JOURNAL_PATH.fullmatch(rel):
                        data = data[:data.rfind(b"\n") + 1]  # drop a line cut off by a crash
                        head = _checked_head(src, data, key)
                        head_body = json.dumps(head).encode("utf-8") if head is not None else None
                    elif head_body is not None and not verify_log(src)[0]:
                        raise BackupError(f"{rel} does not match its signed head; nothing kept")
                dst.write_bytes(data)
                if head_body is not None:
                    dst.with_name(name + ".head").write_bytes(head_body)
                    entries[rel + ".head"] = _entry(head_body)
            else:
                try:
                    shutil.copyfile(src, dst)
                except FileNotFoundError:
                    if src.exists():
                        raise
                    if report is not None:
                        report.append(f"deleted while the backup ran (not copied): {rel}")
                    continue
            entries[rel] = _entry(dst.read_bytes())
    return entries


def _entry(body: bytes) -> dict[str, Any]:
    return {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}


def _digest_of_line(data: bytes, number: int) -> str | None:
    lines = data.splitlines()
    return hashlib.sha256(lines[number - 1]).hexdigest() if len(lines) >= number else None


def _checked_head(journal: Path, data: bytes, key: bytes | None) -> dict[str, Any] | None:
    """The settled head for a journal's whole lines. Refuses a journal that lost lines, gained lines the
    server did not write, or was rewritten, so a backup never blesses a change. Call with its lock held."""
    name = journal.name
    head = read_head(journal)
    if head is None and journal.with_name(name + ".head").exists():
        raise BackupError(f"the head of {name} is unreadable; nothing kept")
    try:
        whole, seq, digest = verify_chain(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise BackupError(f"{name} is not valid text; nothing kept") from None
    wrong = logregister.problem(journal, seq, digest, lambda n: _digest_of_line(data, n)) if key is not None else None
    if wrong:
        raise BackupError(f"{name}: {wrong}; nothing kept")
    if not whole:
        raise BackupError(f"{name} hash chain is broken; nothing kept")
    if head is None:
        if seq:
            raise BackupError(f"{name} has lines but no head file; a deleted head is refused, nothing kept")
        return None
    if key is not None and "mac" not in head:
        raise BackupError(f"the head of {name} is not signed by the server key; after an upgrade run "
                          "`python -m mahiki sign-journals` once, then back up again; nothing kept")
    if head["seq"] > seq:
        raise BackupError(f"{name} lost its last lines (its head says {head['seq']}, the file has {seq}); nothing kept")
    if not head_ends_at(head, name, seq, digest):
        raise BackupError(f"{name} does not match its head; nothing kept")
    if not head_ends_at(head, name, seq, digest, key):
        raise BackupError(f"the head of {name} is not signed by this server; nothing kept")
    settled = {"seq": seq, "hash": digest}
    if key is not None:
        settled["mac"] = head_mac(key, name, seq, digest)
    return settled


def _manifest(entries: dict[str, dict[str, Any]], clock) -> dict[str, Any]:
    return {
        "format": "mahiki-backup",
        "version": 1,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock())),
        "files": entries,
    }


def _zip_to(manifest: dict[str, Any], data_dir: Path, out: Path) -> None:
    """Write the backup zip to a NEW file on disk (never held in memory whole)."""
    with zipfile.ZipFile(out, "x", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        for rel in sorted(manifest["files"]):
            zf.write(data_dir / rel, f"data/{rel}")


# --- verify ---------------------------------------------------------------

def verify_tree(data: Path, manifest: dict[str, Any], key: bytes | None = None) -> None:
    """Raise BackupError unless the extracted folder matches the manifest and passes every check."""
    files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(files, dict) or manifest.get("format") != "mahiki-backup":
        raise BackupError("manifest is missing or not a MAHIKI backup")
    if not files:
        raise BackupError("backup has no files; it is not a backup")
    for rel, meta in files.items():
        if not isinstance(rel, str) or not safe_rel(rel) or rel.startswith("data/"):
            raise BackupError(f"unsafe path in manifest: {rel!r}")
        if (not isinstance(meta, dict) or not isinstance(meta.get("bytes"), int)
                or isinstance(meta.get("bytes"), bool) or not isinstance(meta.get("sha256"), str)):
            raise BackupError(f"manifest entry is malformed: {rel}")
    present = {p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()}
    extra = present - set(files)
    if extra:
        raise BackupError(f"unexpected file in backup: {sorted(extra)[0]}")
    for rel, meta in files.items():
        path = data / rel
        if not path.is_file():
            raise BackupError(f"missing file in backup: {rel}")
        body = path.read_bytes()
        if len(body) != meta["bytes"] or hashlib.sha256(body).hexdigest() != meta["sha256"]:
            raise BackupError(f"file changed since the backup was made: {rel}")
    for rel in files:
        path = data / rel
        if rel.endswith(".db") and _is_sqlite(path):
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                extra = db.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'view')").fetchall()
                if extra:
                    raise BackupError(f"database has a trigger or view that MAHIKI never creates ({extra[0][0]}): {rel}")
                result = db.execute("PRAGMA integrity_check").fetchone()[0]
            except sqlite3.DatabaseError:
                result = "unreadable"
            finally:
                db.close()
            if result != "ok":
                raise BackupError(f"database failed its integrity check: {rel}")
        if JOURNAL_PATH.fullmatch(rel):
            ok, _ = verify_journal(path, key)
            if not ok:
                raise BackupError(f"journal hash chain is broken: {rel}")


def _read_limited(zf: zipfile.ZipFile, info, limit: int) -> bytes:
    """Read one member, stopping as soon as it passes `limit` (the header's size can lie)."""
    out = bytearray()
    with zf.open(info) as src:
        while chunk := src.read(CHUNK):
            out += chunk
            if len(out) > limit:
                raise BackupError(f"archive member is larger than the limit: {info.filename}")
    return bytes(out)


def _extract(raw, root: Path, key: bytes | None = None) -> Path:  # bytes, or a Path to a zip on disk
    try:
        return _extract_checked(raw, root, key)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError) as exc:
        raise BackupError(f"archive is damaged or unreadable: {exc}") from None
    except OSError as exc:
        raise BackupError(f"could not write the restore or check folder: {exc}") from None


def _extract_checked(raw: bytes, root: Path, key: bytes | None = None) -> Path:
    """Extract a zip into root/data after checking every member. Returns the data folder.

    Refused: absolute, drive-letter, backslash or ".." names; symlinks; duplicate names; anything
    outside data/ and manifest.json; more than MAX_RESTORE_BYTES in total (checked on the declared
    sizes and again while reading). Nothing is written until every name has passed.
    """
    try:
        zf = zipfile.ZipFile(raw if isinstance(raw, Path) else io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise BackupError("archive is not a valid zip file") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_MEMBERS:
            raise BackupError(f"too many members in the archive (limit {MAX_MEMBERS}); nothing written")
        names = [i.filename for i in infos]
        if len(set(names)) != len(names):
            raise BackupError("archive has a duplicate entry")
        files = {n for n, i in zip(names, infos) if not i.is_dir() and n != "manifest.json"}
        folders = {n.rstrip("/") for n, i in zip(names, infos) if i.is_dir()}
        seen: dict[str, str] = {}
        for n in files | folders:
            folded = unicodedata.normalize("NFC", n).casefold()
            if folded in seen and seen[folded] != n:
                raise BackupError(f"names collide on some systems: {seen[folded]} and {n}; nothing written")
            seen[folded] = n
        if files & folders:
            raise BackupError(f"names collide: {sorted(files & folders)[0]} is both a file and a folder")
        for n in files:
            parts = n.split("/")
            for k in range(1, len(parts)):
                if "/".join(parts[:k]) in files:
                    raise BackupError(f"names collide: {'/'.join(parts[:k])} is both a file and a folder")
        declared = 0
        for info in infos:
            name = info.filename
            if not safe_rel(name.rstrip("/")) or "\\" in name:
                raise BackupError(f"unsafe path in archive: {name}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise BackupError(f"symlink in archive refused: {name}")
            if name != "manifest.json" and not info.is_dir() and not name.startswith("data/"):
                raise BackupError(f"unexpected entry in archive: {name}")
            declared += info.file_size
        if declared > MAX_RESTORE_BYTES:
            raise BackupError(f"backup is larger than the restore limit ({MAX_RESTORE_BYTES} bytes)")
        try:
            manifest = json.loads(_read_limited(zf, zf.getinfo("manifest.json"), MAX_MANIFEST_BYTES))
        except (KeyError, ValueError):
            raise BackupError("archive has no readable manifest") from None
        key = key if key is not None else load_key(None)
        if not isinstance(manifest, dict) or not hmac.compare_digest(str(manifest.get(MAC_FIELD, "")),
                                                                      _mac(key, manifest)):
            raise BackupError("the backup is not signed by this server's key: it was changed, or made by another server")
        data = root / "data"
        written = 0
        for info in infos:
            if info.filename == "manifest.json" or info.is_dir():
                continue
            target = root / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NO_FOLLOW, 0o600)
            with zf.open(info) as src, os.fdopen(fd, "wb") as dst:
                while chunk := src.read(CHUNK):
                    written += len(chunk)
                    if written > MAX_RESTORE_BYTES:
                        raise BackupError("archive expands beyond the restore limit")
                    dst.write(chunk)
    if data.is_dir():
        _secure_tree(data)
    verify_tree(data, manifest, key)
    return data


@contextlib.contextmanager
def plain_archive(path: Path, passphrase: str | None):
    """Yield a path to the PLAIN zip. Encrypted input is decrypted to a temp file, one chunk at a time,
    and that file is removed when the block ends. Plain input is yielded as it is."""
    if not path.is_file():
        raise BackupError(f"no backup file at {path}")
    with open(path, "rb") as fh:
        head = fh.read(len(MAGIC2))
    if head.startswith(MAGIC2) or head.startswith(MAGIC):
        if not passphrase:
            raise BackupError("this backup is encrypted: give the passphrase")
        with tempfile.TemporaryDirectory(prefix="mahiki-plain-") as work:
            plain = Path(work) / "archive.zip"
            with open(path, "rb") as enc, open(plain, "xb") as out:
                if head.startswith(MAGIC2):
                    decrypt_stream(enc, out, passphrase)
                else:  # v1 is read whole, as it always was
                    out.write(_decrypt_v1(enc.read(), passphrase))
            yield plain
        return
    if path.name.endswith(ENCRYPTED_SUFFIX):
        raise BackupError("this file is named as encrypted but is not; refusing it")
    if passphrase:
        raise BackupError("a passphrase was given, but this backup is not encrypted; refusing it")
    yield path


def _read_archive(path: Path, passphrase: str | None) -> bytes:
    if not path.is_file():
        raise BackupError(f"no backup file at {path}")
    blob = path.read_bytes()
    if is_encrypted(blob):
        if not passphrase:
            raise BackupError("this backup is encrypted: give the passphrase")
        return decrypt(blob, passphrase)
    if path.name.endswith(ENCRYPTED_SUFFIX):
        raise BackupError("this file is named as encrypted but is not; refusing it")
    if passphrase:
        raise BackupError("a passphrase was given, but this backup is not encrypted; refusing it")
    return blob


# --- backup ---------------------------------------------------------------

def create_backup(home: str | Path, dest: str | Path, keep: int | None = None,
                  passphrase: str | None = None, clock=time.time, report: list[str] | None = None,
                  key: bytes | None = None) -> Path:
    home, dest = Path(home), Path(dest)
    signing = key if key is not None else load_key(home, create=True)  # one key for heads, manifest and checks
    if not home.is_dir() or not any(home.iterdir()):
        raise BackupError(f"nothing to back up: {home} is empty or missing")
    if keep is not None and keep < 1:
        raise BackupError("keep must be at least 1")
    if passphrase is not None:
        _check_passphrase(passphrase)
        _aesgcm()  # fail early if the package is missing
    home_real, dest_real = home.resolve(), dest.resolve()
    if dest_real == home_real or home_real in dest_real.parents:
        raise BackupError("the backup folder must not be the data folder or inside it; nothing written")
    if dest.exists() and not dest.is_dir():
        raise BackupError(f"{dest} is a file, not a folder; nothing written")
    created = not dest.exists()
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(f"cannot create the backup folder: {exc}") from None
    if created:
        os.chmod(dest, 0o700)
    skip = dest_real
    stamp = _stamp(clock)
    suffix = ENCRYPTED_SUFFIX if passphrase else PLAIN_SUFFIX
    name = f"{BACKUP_PREFIX}{stamp}{suffix}"
    if os.path.lexists(dest / name):
        name = f"{BACKUP_PREFIX}{stamp}-{os.urandom(2).hex()}{suffix}"
    final = dest / name
    with tempfile.TemporaryDirectory(prefix="mahiki-backup-stage-") as stage_name:
        stage = Path(stage_name)
        try:
            entries = _snapshot(home, stage / "data", skip, report, signing)
        except (OSError, sqlite3.Error) as exc:
            raise BackupError(f"could not read the data folder: {exc}; nothing kept") from None
        if not entries:
            raise BackupError("nothing to back up: no files were found in the data folder")
        signed = _manifest(entries, clock)
        signed[MAC_FIELD] = _mac(signing, signed)
        plain = stage / "archive.zip"
        _zip_to(signed, stage / "data", plain)  # on disk; the zip is not built in memory
        # Verify the artifact itself: extract it into a fresh folder and run every check.
        with tempfile.TemporaryDirectory(prefix="mahiki-backup-check-") as check:
            try:
                _extract(plain, Path(check), signing)
            except BackupError as exc:
                raise BackupError(f"backup failed verification, nothing kept: {exc}") from None
        partial = dest / _partial_name(final.name)
        try:
            with open(plain, "rb") as src, _open_new_private(partial) as fh:
                if passphrase:
                    encrypt_to(src, fh, passphrase)  # streamed chunk by chunk
                else:
                    shutil.copyfileobj(src, fh, CHUNK)
            if passphrase:
                # Round trip from the file: decrypt it back to the same bytes, checked by SHA-256.
                with open(partial, "rb") as enc, tempfile.TemporaryFile() as back:
                    decrypt_stream(enc, back, passphrase)
                    back.seek(0)
                    if _sha256_stream(back) != _sha256_of(plain):
                        raise BackupError("encrypted backup failed its round-trip check, nothing kept")
            os.replace(partial, final)
        except OSError as exc:
            partial.unlink(missing_ok=True)  # no half-written file is left behind
            raise BackupError(f"could not write the backup (disk full or no permission?): {exc}; nothing kept") from None
        except BackupError:
            partial.unlink(missing_ok=True)
            raise
    if keep is not None:
        apply_retention(dest, keep, now=clock(), protect=final)  # the file just written is never deleted
    return final


FUTURE_SLACK_S = 300  # a clock may run a little ahead; a day is too much to trust


def _name_time(name: str) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(name[len(BACKUP_PREFIX):len(BACKUP_PREFIX) + 15],
                                                   "%Y%m%d-%H%M%S")))
    except ValueError:
        return None


def _looks_like_backup(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as fh:
        head = fh.read(len(MAGIC2))
    head = head[:len(MAGIC)] if head.startswith(MAGIC) else head
    if path.name.endswith(ENCRYPTED_SUFFIX):
        return head in (MAGIC, MAGIC2)
    return zipfile.is_zipfile(path)


def apply_retention(dest: str | Path, keep: int, now: float | None = None,
                    protect: Path | None = None) -> list[Path]:
    """Delete all but the newest `keep` real backups with this module's names. Returns what was deleted.

    Only files that look like backups count. A name dated later than `now` (plus a day) is ignored,
    so junk with future dates can never push a real backup out. Anything not counted is never deleted.
    """
    if keep < 1:
        raise BackupError("keep must be at least 1")
    now = time.time() if now is None else now
    counted: list[tuple[float, str, Path]] = []
    for path in Path(dest).iterdir():
        if not NAME_RE.fullmatch(path.name):
            continue
        when = _name_time(path.name)
        if when is None or when > now + FUTURE_SLACK_S or not _looks_like_backup(path):
            continue
        counted.append((when, path.name, path))
    counted.sort()
    protected = [c for c in counted if c[2] == protect]
    others = [c for c in counted if c[2] != protect]
    room = max(keep - len(protected), 0)  # the protected file counts toward keep
    if len(others) <= room:
        doomed_entries = []
    elif room == 0:
        doomed_entries = others
    else:
        doomed_entries = others[:-room]
    doomed = [path for _, _, path in doomed_entries]
    for path in doomed:
        path.unlink()
    return doomed


# --- restore --------------------------------------------------------------

def _has_data(home: Path) -> bool:
    return home.is_dir() and any(item.name != INSIDE_LOCK for item in home.iterdir())


def restore_backup(archive: str | Path, home: str | Path, passphrase: str | None = None,
                   overwrite: bool = False, clock=time.time, key: bytes | None = None,
                   notes: list[str] | None = None) -> Path | None:
    """Restore into `home`. Returns the path the old folder was moved to, if there was one.

    Refused while a server (or another restore) holds the data folder's lock. A marker is written
    before the first move and removed after the last, so a crash in between blocks the next start.
    `notes` collects what the owner should know about the restored data.
    """
    from .serverlock import DataLock, LockHeld, clear_marker, write_marker

    home = Path(home)
    try:
        lock = DataLock(home).acquire()
    except LockHeld as exc:
        raise RestoreRefused(f"{exc}. Stop the server first; nothing was changed.") from None
    try:
        with plain_archive(Path(archive), passphrase) as plain:
            return _restore_plain(plain, home, overwrite, clock, key, notes if notes is not None else [])
    except PermissionError as exc:
        raise BackupError(f"this account may not write to {exc.filename or home.parent}. A restore moves the whole data "
                          "folder, so run it as an account that can write in the folder above it, then give the "
                          "restored files back to the server's account") from None
    finally:
        lock.release()


def _restore_plain(raw: Path, home: Path, overwrite: bool, clock, key: bytes | None,
                   notes: list[str]) -> Path | None:
    from .recovery import record_logs
    from .serverlock import clear_marker, write_marker

    if _has_data(home) and not overwrite:
        raise RestoreRefused(f"{home} already has data; restore refuses to overwrite it (use --overwrite)")
    parent = home.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".mahiki-restore-", dir=parent))
    try:
        used = _restore_key(home, key)
        data = _extract(raw, staging, key=used)  # verified before `home` is touched
        # Also before the move, so the data never sits in place with an old key or a revoked device working.
        reapply_resets(data, _archive_created(raw), notes)
        if _has_data(home):
            _carry_switches(home, data, notes)
        aside = None
        if home.exists():
            if _has_data(home):
                aside = home.with_name(f"{home.name}.replaced-{_stamp(clock)}")
                write_marker(home, str(aside))  # a crash from here on is reported at the next start
                os.replace(home, aside)
            else:
                (home / INSIDE_LOCK).unlink(missing_ok=True)
                home.rmdir()
        logregister.forget_under(home)  # the owner's choice: the restored logs may be shorter than the last ones
        os.replace(data, home)
        record_logs(home)
        logregister.bind(home, home_id(home))  # this copy stands on its own, whatever another folder's logs hold
        clear_marker(home)
        return aside
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# --- check, verify, plan ----------------------------------------------------

def _sha256_of(path: Path) -> str:
    with open(path, "rb") as fh:
        return _sha256_stream(fh)


def _sha256_stream(fh) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: fh.read(CHUNK), b""):
        digest.update(block)
    return digest.hexdigest()


def plan_restore(archive: str | Path, home: str | Path, passphrase: str | None = None,
                 key: bytes | None = None) -> dict[str, Any]:
    """What a restore would do, without writing to `home`. The archive is still fully verified."""
    with plain_archive(Path(archive), passphrase) as plain:
        return _plan_plain(plain, Path(home), key)


def _plan_plain(raw: Path, home: Path, key: bytes | None) -> dict[str, Any]:
    in_home = {p.relative_to(home).as_posix(): p for p in home.rglob("*") if p.is_file()} if home.is_dir() else {}
    new, changed, same = [], [], []
    with tempfile.TemporaryDirectory(prefix="mahiki-restore-check-") as tmp:
        data = _extract(raw, Path(tmp), _restore_key(Path(home), key))  # verified; the temp copy is removed when done
        in_backup = {p.relative_to(data).as_posix(): p for p in data.rglob("*") if p.is_file()}
        for rel in sorted(in_backup):
            if rel not in in_home:
                new.append(rel)
            elif _sha256_of(in_backup[rel]) == _sha256_of(in_home[rel]):
                same.append(rel)
            else:
                changed.append(rel)
    return {
        "home": str(home),
        "home_has_data": _has_data(home),
        "new": new,
        "changed": changed,
        "same": same,
        "only_in_home": sorted(set(in_home) - set(in_backup)),
    }


def verify_backups(path: str | Path, passphrase: str | None = None,
                   key: bytes | None = None, home: str | Path | None = None) -> list[tuple[str, bool, str]]:
    """Check one backup file, or every backup with this module's names in a folder. Writes nothing
    into the folder: each archive is extracted into a temp folder and checked there."""
    p = Path(path)
    if p.is_file():
        targets = [p]
    elif p.is_dir():
        targets = sorted(q for q in p.iterdir() if q.is_file() and NAME_RE.fullmatch(q.name))
        if not targets:
            raise BackupError(f"no backups in {p}")
    else:
        raise BackupError(f"no such file or folder: {p}")
    results: list[tuple[str, bool, str]] = []
    for target in targets:
        try:
            with plain_archive(target, passphrase) as raw:
                with tempfile.TemporaryDirectory(prefix="mahiki-verify-") as tmp:
                    _extract(raw, Path(tmp), key if key is not None else load_key(home))
            results.append((target.name, True, "ok"))
        except BackupError as exc:
            results.append((target.name, False, str(exc)))
    return results


# --- offsite copy ---------------------------------------------------------

def copy_offsite(archive: str | Path, offsite: str | Path, keep: int | None = None,
                 passphrase: str | None = None, now: float | None = None, home: str | Path | None = None,
                 key: bytes | None = None, same_disk_ok: bool = False) -> Path:
    """Copy a finished backup into a second folder (for example a mounted drive) and check the copy.

    - The folder must already exist. If a drive is not mounted, the path is an empty folder on the
      local disk, and writing there would look like a good copy. So nothing is created.
    - The copy is compared by SHA-256 with its source, then checked the same way as any backup.
    - A failed copy is removed. The local backup is never touched.
    - Refused on the same disk as the local backup (an empty unmounted mount point looks like that),
      unless same_disk_ok is given.
    - Local copy only. No network code here: the folder can be a mount, a synced folder, or a USB drive.
    """
    source, target_dir = Path(archive), Path(offsite)
    now = time.time() if now is None else now
    if not target_dir.is_dir():
        raise BackupError(f"offsite folder does not exist (is the drive mounted?): {target_dir}")
    if home is not None and (target_dir.resolve() == Path(home).resolve()
                             or Path(home).resolve() in target_dir.resolve().parents):
        raise BackupError("the offsite folder must not be the data folder or inside it")
    if target_dir.resolve() == source.parent.resolve():
        raise BackupError("the offsite folder must be a different folder from the local backup folder")
    if not same_disk_ok and target_dir.stat().st_dev == source.parent.stat().st_dev:
        # An unmounted drive leaves an empty folder on the local disk. A copy there is no offsite copy.
        raise BackupError("the offsite folder is on the same disk as the local backup, so a disk failure "
                          "would take both. Mount the drive first, or pass --offsite-same-disk if that is deliberate.")
    target = target_dir / source.name
    if os.path.lexists(target):
        raise BackupError(f"{target.name} already exists in the offsite folder; nothing copied")
    partial = target_dir / _partial_name(target.name)
    try:
        _write_private(partial, source.read_bytes())
        if _sha256_of(partial) != _sha256_of(source):
            raise BackupError("offsite copy does not match its source (hash differs)")
        failed = [name for name, ok, message in verify_backups(partial, passphrase, key, home) if not ok]
        if failed:
            raise BackupError(f"offsite copy failed verification: {failed[0]}")
        os.replace(partial, target)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise BackupError(f"could not write the offsite copy (disk full or no permission?): {exc}") from None
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    if keep is not None:
        apply_retention(target_dir, keep, now=now, protect=target)
    return target

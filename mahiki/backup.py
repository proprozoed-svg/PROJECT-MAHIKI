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

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from .journal import verify as verify_journal

BACKUP_PREFIX = "mahiki-backup-"
PLAIN_SUFFIX = ".zip"
ENCRYPTED_SUFFIX = ".zip.enc"
NAME_RE = re.compile(r"mahiki-backup-\d{8}-\d{6}(?:-[0-9a-f]{4})?\.zip(?:\.enc)?")
MAGIC = b"MAHIKI-BK1\n"
SALT_BYTES = 16
NONCE_BYTES = 12
SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
MIN_PASSPHRASE = 8
JOURNALS = ("journal.jsonl", "auth.jsonl")
SKIP_SUFFIXES = ("-journal", "-wal", "-shm", ".tmp", ".partial")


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
        dklen=32, maxmem=128 * 1024 * 1024,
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


def decrypt(blob: bytes, passphrase: str) -> bytes:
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


def _stamp(clock) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime(clock()))


# --- snapshot -----------------------------------------------------------

def _snapshot(home: Path, out: Path, skip: Path | None) -> dict[str, dict[str, Any]]:
    """Copy the data folder into `out`. Returns {relative path: {sha256, bytes}}."""
    entries: dict[str, dict[str, Any]] = {}
    for dirpath, dirnames, filenames in os.walk(home, followlinks=False):
        here = Path(dirpath)
        if skip is not None and here.resolve() == skip:
            dirnames[:] = []
            continue
        for name in filenames:
            src = here / name
            if src.is_symlink() or name.endswith(SKIP_SUFFIXES):
                continue
            rel = src.relative_to(home).as_posix()
            dst = out / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith(".db"):
                source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
                try:
                    target = sqlite3.connect(str(dst))
                    try:
                        source.backup(target)  # one step: a consistent copy, even with a writer
                    finally:
                        target.close()
                finally:
                    source.close()
            elif name.endswith(".jsonl"):
                data = src.read_bytes()
                cut = data.rfind(b"\n") + 1  # drop a line still being written
                dst.write_bytes(data[:cut])
            else:
                shutil.copyfile(src, dst)
            body = dst.read_bytes()
            entries[rel] = {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
    return entries


def _manifest(entries: dict[str, dict[str, Any]], clock) -> dict[str, Any]:
    return {
        "format": "mahiki-backup",
        "version": 1,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock())),
        "files": entries,
    }


def _zip(manifest: dict[str, Any], data_dir: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        for rel in sorted(manifest["files"]):
            zf.write(data_dir / rel, f"data/{rel}")
    return buf.getvalue()


# --- verify ---------------------------------------------------------------

def verify_tree(data: Path, manifest: dict[str, Any]) -> None:
    """Raise BackupError unless the extracted folder matches the manifest and passes every check."""
    files = manifest.get("files")
    if not isinstance(files, dict) or manifest.get("format") != "mahiki-backup":
        raise BackupError("manifest is missing or not a MAHIKI backup")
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
        if rel.endswith(".db"):
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                result = db.execute("PRAGMA integrity_check").fetchone()[0]
            except sqlite3.DatabaseError:
                result = "unreadable"
            finally:
                db.close()
            if result != "ok":
                raise BackupError(f"database failed its integrity check: {rel}")
        if Path(rel).name in JOURNALS:
            ok, _ = verify_journal(path)
            if not ok:
                raise BackupError(f"journal hash chain is broken: {rel}")


def _extract(raw: bytes, root: Path) -> Path:
    """Extract a zip into root/data after checking every member name. Returns the data folder."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise BackupError("archive is not a valid zip file") from None
    with zf:
        for info in zf.infolist():
            name = info.filename
            if name.startswith("/") or ".." in Path(name).parts or "\\" in name:
                raise BackupError(f"unsafe path in archive: {name}")
        try:
            manifest = json.loads(zf.read("manifest.json"))
        except (KeyError, ValueError):
            raise BackupError("archive has no readable manifest") from None
        data = root / "data"
        for info in zf.infolist():
            if info.filename == "manifest.json" or info.is_dir():
                continue
            if not info.filename.startswith("data/"):
                raise BackupError(f"unexpected entry in archive: {info.filename}")
            target = root / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
    verify_tree(data, manifest)
    return data


def _read_archive(path: Path, passphrase: str | None) -> bytes:
    if not path.is_file():
        raise BackupError(f"no backup file at {path}")
    blob = path.read_bytes()
    if blob.startswith(MAGIC):
        if not passphrase:
            raise BackupError("this backup is encrypted: give the passphrase")
        return decrypt(blob, passphrase)
    return blob


# --- backup ---------------------------------------------------------------

def create_backup(home: str | Path, dest: str | Path, keep: int | None = None,
                  passphrase: str | None = None, clock=time.time) -> Path:
    home, dest = Path(home), Path(dest)
    if not home.is_dir() or not any(home.iterdir()):
        raise BackupError(f"nothing to back up: {home} is empty or missing")
    if keep is not None and keep < 1:
        raise BackupError("keep must be at least 1")
    if passphrase is not None:
        _check_passphrase(passphrase)
        _aesgcm()  # fail early if the package is missing
    dest.mkdir(parents=True, exist_ok=True)
    skip = dest.resolve()
    stamp = _stamp(clock)
    name = f"{BACKUP_PREFIX}{stamp}{ENCRYPTED_SUFFIX if passphrase else PLAIN_SUFFIX}"
    if (dest / name).exists():
        name = f"{BACKUP_PREFIX}{stamp}-{os.urandom(2).hex()}{ENCRYPTED_SUFFIX if passphrase else PLAIN_SUFFIX}"
    final = dest / name
    with tempfile.TemporaryDirectory(prefix="mahiki-backup-stage-") as stage_name:
        stage = Path(stage_name)
        entries = _snapshot(home, stage / "data", skip)
        raw = _zip(_manifest(entries, clock), stage / "data")
        # Verify the artifact itself: extract it into a fresh folder and run every check.
        with tempfile.TemporaryDirectory(prefix="mahiki-backup-check-") as check:
            try:
                _extract(raw, Path(check))
            except BackupError as exc:
                raise BackupError(f"backup failed verification, nothing kept: {exc}") from None
        blob = encrypt(raw, passphrase) if passphrase else raw
        if passphrase and decrypt(blob, passphrase) != raw:
            raise BackupError("encrypted backup failed its round-trip check, nothing kept")
    partial = final.with_name("." + final.name + ".partial")
    partial.write_bytes(blob)
    os.replace(partial, final)
    if keep is not None:
        apply_retention(dest, keep)
    return final


def apply_retention(dest: str | Path, keep: int) -> list[Path]:
    """Delete all but the newest `keep` backups with this module's names. Returns what was deleted."""
    if keep < 1:
        raise BackupError("keep must be at least 1")
    backups = sorted(p for p in Path(dest).iterdir() if p.is_file() and NAME_RE.fullmatch(p.name))
    doomed = backups[:-keep] if len(backups) > keep else []
    for path in doomed:
        path.unlink()
    return doomed


# --- restore --------------------------------------------------------------

def _has_data(home: Path) -> bool:
    return home.is_dir() and any(home.iterdir())


def restore_backup(archive: str | Path, home: str | Path, passphrase: str | None = None,
                   overwrite: bool = False, clock=time.time) -> Path | None:
    """Restore into `home`. Returns the path the old folder was moved to, if there was one."""
    home = Path(home)
    if _has_data(home) and not overwrite:
        raise RestoreRefused(f"{home} already has data; restore refuses to overwrite it (use --overwrite)")
    raw = _read_archive(Path(archive), passphrase)
    parent = home.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".mahiki-restore-", dir=parent))
    try:
        data = _extract(raw, staging)  # verified before anything in `home` is touched
        aside = None
        if home.exists():
            if _has_data(home):
                aside = home.with_name(f"{home.name}.replaced-{_stamp(clock)}")
                os.replace(home, aside)
            else:
                home.rmdir()
        os.replace(data, home)
        return aside
    finally:
        shutil.rmtree(staging, ignore_errors=True)

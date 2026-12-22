"""Shared helpers for the backup red-team suite. Everything runs in temp folders."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

from mahiki import backup as B
from mahiki.adapters import ScriptedModel
from mahiki.journal import Journal
from mahiki.service import Service
from tests.support import good_responder

REPO = Path(__file__).resolve().parents[2]


def proof(*parts) -> None:
    """One proof line, collected by conftest.py into the report."""
    print("PROOF:", " ".join(str(p) for p in parts))


def service(home: Path) -> Service:
    return Service(home, ScriptedModel(good_responder), journal_key=B.load_key(None, create=True))


def make_home(home: Path, name: str = "Asha", audit: bool = False) -> tuple[str, str]:
    """A real data folder with one user, a chat and a fact. Returns (user id, key).
    audit=True also runs one real gateway audit write, as any tool call does."""
    svc = service(home)
    try:
        made = svc.create_user(name)
        user = svc.users.get(made["user"]["id"])
        cid = svc.new_conversation(user)["id"]
        svc.chat(user, "remember the blue door", conversation=cid)
        with svc.workspaces.locked(user.id) as ws:
            entry = ws.memory.write("blue door fact", source="test", author="user")
            ws.memory.accept(entry.id)
            if audit:
                ws.gateway._audit("t1", "file.write", "allow", {"path": "x"})
        return user.id, made["key"]
    finally:
        svc.close()


def add_user(home: Path, name: str) -> tuple[str, str]:
    svc = service(home)
    try:
        made = svc.create_user(name)
        return made["user"]["id"], made["key"]
    finally:
        svc.close()


def journal_home(home: Path, n: int = 5) -> Path:
    """Smallest data folder the module accepts: an auth.jsonl hash chain."""
    home.mkdir(parents=True, exist_ok=True)
    j = Journal(home / "auth.jsonl", B.load_key(None, create=True))  # signed heads, as the server writes them
    for _ in range(n):
        j.append("x", "login")
    return home


def manifest_for(files: dict[str, bytes]) -> dict:
    return {"format": "mahiki-backup", "version": 1, "created_utc": "2026-12-21T00:00:00Z",
            "files": {rel: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)} for rel, b in files.items()}}


def zip_of(members: list[tuple[str, bytes]], manifest: dict | None = None, mode_of=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if manifest is not None:
            zf.writestr("manifest.json", json.dumps(manifest))
        for name, body in members:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if mode_of and name in mode_of:
                info.external_attr = (mode_of[name] & 0xFFFF) << 16
            zf.writestr(info, body)
    return buf.getvalue()


def forged_backup(files: dict[str, bytes], extra_members=None, manifest=None) -> bytes:
    """A self-consistent backup: data/<rel> members plus a matching manifest."""
    members = [(f"data/{rel}", body) for rel, body in files.items()] + list(extra_members or [])
    return zip_of(members, manifest if manifest is not None else manifest_for(files))


def read_backup(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as zf:
        return {i.filename: zf.read(i) for i in zf.infolist()}


def rewrite_backup(path: Path, files: dict[str, bytes]) -> None:
    """Replace data/ files and recompute the manifest, as an attacker with the folder can."""
    members = read_backup(path)
    manifest = json.loads(members.pop("manifest.json"))
    for rel, body in files.items():
        members[f"data/{rel}"] = body
        manifest["files"][rel] = {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}
    path.write_bytes(zip_of(list(members.items()), manifest))


def cli(args: list[str], home: Path, env_extra: dict | None = None, umask: int = 0o022,
        timeout: int = 120) -> subprocess.CompletedProcess:
    """Run `python -m mahiki ...` as a separate process, the way an operator or cron does."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MAHIKI_")}
    env["MAHIKI_HOME"] = str(home)
    if os.environ.get("MAHIKI_BACKUP_KEY"):  # the test's own key location, the same one the test made
        env["MAHIKI_BACKUP_KEY"] = os.environ["MAHIKI_BACKUP_KEY"]
    for name in ("MAHIKI_AUDIT_KEY", "MAHIKI_CREDIT_KEY"):  # likewise: one server has one set of keys
        if os.environ.get(name):
            env[name] = os.environ[name]
    env.update(env_extra or {})
    return subprocess.run([sys.executable, "-m", "mahiki", *args], cwd=REPO, env=env, capture_output=True,
                          text=True, timeout=timeout, preexec_fn=lambda: os.umask(umask))


def short(text: str, n: int = 160) -> str:
    text = " | ".join(line for line in text.strip().splitlines() if line.strip())
    return text if len(text) <= n else text[: n - 3] + "..."


def last_line(text: str) -> str:
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return lines[-1] if lines else ""


def tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


__all__ = ["B", "REPO", "proof", "service", "make_home", "add_user", "journal_home", "manifest_for", "zip_of",
           "forged_backup", "read_backup", "rewrite_backup", "cli", "short", "last_line", "tree"]

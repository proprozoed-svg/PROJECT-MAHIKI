"""agent-guard: keep coding agents from destroying work.

  check     classify a shell command; exit 2 if it would discard work
  snapshot  save uncommitted changes (tracked diff + untracked files) for a git repo
  backup    copy files or folders (full content) before a risky step; works without git
  run       back up the folder, then run a command (for scripts that may delete files)
  restore   put a snapshot or backup back; never overwrites unless --force
  list      show snapshots and backups
  hook      Claude Code PreToolUse hook (reads JSON on stdin)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ALLOW_ENV = "AGENT_GUARD_ALLOW"  # e.g. AGENT_GUARD_ALLOW=git-restore,rm-recursive (human opt-in)
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TREE_BYTES = 500 * 1024 * 1024
TREE_BACKUP_COOLDOWN_S = 120
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "build", "dist", ".agent-guard"}

# git global options (-C dir, -c k=v, --git-dir=x, --no-pager) may sit between "git" and the subcommand.
GIT = r"\bgit\b(?:\s+(?:-C\s+\S+|-c\s+\S+|--[\w-]+(?:=\S+)?))*\s+"

# rule id -> (regex, why it is dangerous). Matched per simple command.
RULES: list[tuple[str, str, str]] = [
    ("git-reset-hard", GIT + r"reset\b.*--hard\b",
     "git reset --hard throws away uncommitted changes"),
    ("git-checkout-discard", GIT + r"checkout\s+(?:-f\b|--\s|\.(?:\s|$))",
     "git checkout here overwrites working-tree files"),
    ("git-restore", GIT + r"restore\b(?!.*--staged\b)",
     "git restore overwrites working-tree files"),
    ("git-clean", GIT + r"clean\b.*-[a-zA-Z]*[fF]",
     "git clean deletes untracked files"),
    ("git-stash-drop", GIT + r"stash\s+(?:drop|clear)\b",
     "dropping a stash loses saved work"),
    ("git-force-push", GIT + r"push\b(?!.*--force-with-lease)(?=.*(?:\s--force\b|\s-f\b))",
     "force push rewrites remote history"),
    ("rm-recursive", r"\brm\s+(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive\b)",
     "recursive delete"),
    ("find-delete", r"\bfind\b.*\s-delete\b", "find -delete removes files in bulk"),
    ("shred", r"\bshred\b", "shred destroys files unrecoverably"),
    ("truncate-zero", r"\btruncate\s+-s\s*0\b", "truncate -s 0 empties files"),
]

# Commands that may delete files through a script or tool. The hook backs up the folder first.
RISKY_WORDS = re.compile(
    r"\b(rm|rmdir|unlink|del|find|shred|truncate|mv|python3?|node|bash|sh|pwsh|powershell)\b")

_SPLIT = re.compile(r"&&|\|\||;|\|")


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    rule: str = ""
    command: str = ""
    reason: str = ""


def _allowed_rules() -> set[str]:
    raw = os.environ.get(ALLOW_ENV, "")
    return {r.strip() for r in raw.split(",") if r.strip()}


def check(command: str) -> Verdict:
    """Return the first destructive rule a shell command trips, or an allowed verdict."""
    allow = _allowed_rules()
    for piece in _SPLIT.split(command):
        piece = piece.strip()
        if not piece:
            continue
        for rule_id, pattern, reason in RULES:
            if rule_id in allow:
                continue
            if re.search(pattern, piece):
                return Verdict(False, rule_id, piece, reason)
    return Verdict(True)


# ---------- locations ----------

def _git(args: list[str], cwd: Path, check_ok: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=check_ok)


def _git_root(cwd: Path) -> Path | None:
    proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


def _root_for(cwd: Path) -> Path:
    """Git repo root if inside one, otherwise the folder itself."""
    return _git_root(cwd) or cwd.resolve()


def _snap_root(root: Path) -> Path:
    if _git_root(root) is None:
        return root / ".agent-guard" / "snapshots"
    git_dir = Path(_git(["rev-parse", "--git-dir"], root).stdout.strip())
    if not git_dir.is_absolute():
        git_dir = root / git_dir
    return git_dir / "agent-guard" / "snapshots"


def _stamp(label: str) -> str:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{stamp}-{label}" if label else stamp


def _write_untracked(files: list[str], root: Path, dest: Path) -> tuple[list[str], list[str]]:
    saved, skipped = [], []
    for rel in files:
        src = root / rel
        if not src.is_file():
            continue
        if src.stat().st_size > MAX_FILE_BYTES:
            skipped.append(rel)
            continue
        target = dest / "untracked" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        saved.append(rel)
    return saved, skipped


def _write_meta(dest: Path, kind: str, root: Path, head: str, patch_bytes: int,
                saved: list[str], skipped: list[str]) -> None:
    meta = {
        "kind": kind,
        "created": dt.datetime.now(dt.timezone.utc).isoformat(),
        "root": str(root),
        "head": head,
        "tracked_patch_bytes": patch_bytes,
        "files_saved": len(saved),
        "files_skipped_size_or_cap": skipped,
    }
    (dest / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


# ---------- snapshots (git: tracked diff + untracked files) ----------

def snapshot(cwd: Path, label: str = "") -> Path:
    repo = _git_root(cwd)
    if repo is None:
        raise SystemExit("agent-guard: not inside a git repository (use `agent-guard backup`)")
    dest = _snap_root(repo) / _stamp(label)
    (dest / "untracked").mkdir(parents=True)

    head = _git(["rev-parse", "--verify", "-q", "HEAD"], repo, check_ok=False).stdout.strip()
    if head:
        patch = _git(["diff", "HEAD", "--binary"], repo).stdout
    else:  # brand-new repo with no commits yet
        patch = _git(["diff", "--cached", "--binary"], repo).stdout + \
                _git(["diff", "--binary"], repo).stdout
    (dest / "tracked.patch").write_text(patch, encoding="utf-8")

    untracked = _git(["ls-files", "--others", "--exclude-standard", "-z"], repo).stdout
    saved, skipped = _write_untracked([r for r in untracked.split("\0") if r], repo, dest)
    _write_meta(dest, "git", repo, head, len(patch.encode("utf-8")), saved, skipped)
    return dest


# ---------- backups (any folder, full file content, works without git) ----------

def _tree_files(paths: list[Path], root: Path) -> list[str]:
    found: set[str] = set()
    base = root.resolve()
    for p in paths:
        p = p if p.is_absolute() else (root / p)
        if p.is_file():
            found.add(str(p.resolve().relative_to(base)))
            continue
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                found.add(str((Path(dirpath) / name).resolve().relative_to(base)))
    return sorted(found)


def backup(cwd: Path, paths: list[str] | None = None, label: str = "") -> Path:
    root = _root_for(cwd)
    files = _tree_files([Path(p) for p in (paths or ["."])], root)
    dest = _snap_root(root) / _stamp(label or "backup")
    (dest / "untracked").mkdir(parents=True)
    total, kept, over_cap = 0, [], []
    for rel in files:
        size = (root / rel).stat().st_size
        if total + size > MAX_TREE_BYTES:
            over_cap.append(rel)
            continue
        total += size
        kept.append(rel)
    saved, too_big = _write_untracked(kept, root, dest)
    _write_meta(dest, "backup", root, "", 0, saved, too_big + over_cap)
    return dest


def list_snapshots(cwd: Path) -> list[Path]:
    base = _snap_root(_root_for(cwd))
    if not base.exists():
        return []
    return sorted(p for p in base.iterdir() if p.is_dir())


def _latest_backup(root: Path) -> Path | None:
    hits = [s for s in list_snapshots(root) if s.name.endswith("-hook-tree")]
    return hits[-1] if hits else None


# ---------- restore ----------

def restore(cwd: Path, name: str | None, force: bool = False) -> Path:
    root = _root_for(cwd)
    snaps = list_snapshots(cwd)
    if not snaps:
        raise SystemExit("agent-guard: no snapshots or backups here")
    if name is None:
        chosen = snaps[-1]
    else:
        matches = [s for s in snaps if s.name == name or s.name.endswith(name)]
        if len(matches) != 1:
            raise SystemExit(f"agent-guard: '{name}' matches {len(matches)} snapshots")
        chosen = matches[0]

    patch_file = chosen / "tracked.patch"
    has_patch = patch_file.exists() and patch_file.stat().st_size > 0
    if has_patch:
        proc = subprocess.run(["git", "apply", "--binary", str(patch_file)],
                              cwd=root, capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit("agent-guard: patch did not apply cleanly, nothing else changed.\n"
                             + proc.stderr)

    restored = []
    for src in (chosen / "untracked").rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(chosen / "untracked")
        target = root / rel
        if target.exists() and not force:
            continue  # never overwrite a file that exists now unless asked
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        restored.append(str(rel))
    print(f"restored {chosen.name}: tracked patch {'applied' if has_patch else 'empty'}, "
          f"{len(restored)} file(s) written"
          + ("" if force else " (existing files kept)"))
    return chosen


# ---------- CLI ----------

def _strip_sep(parts: list[str]) -> list[str]:
    return parts[1:] if parts and parts[0] == "--" else parts


def _cmd_check(args: argparse.Namespace) -> int:
    v = check(" ".join(_strip_sep(list(args.command))))
    if v.allowed:
        print("allowed")
        return 0
    print(f"BLOCKED [{v.rule}] {v.reason}\n  command piece: {v.command}\n"
          f"  To allow once a human can run: {ALLOW_ENV}={v.rule} <command>")
    return 2


def _cmd_snapshot(args: argparse.Namespace) -> int:
    print(snapshot(Path.cwd(), args.label or ""))
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    print(backup(Path.cwd(), args.paths or None, args.label or ""))
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    dest = backup(Path.cwd(), None, "run")
    print(f"agent-guard: backed up folder to {dest.name}", file=sys.stderr)
    return subprocess.run(_strip_sep(list(args.command))).returncode


def _cmd_restore(args: argparse.Namespace) -> int:
    restore(Path.cwd(), args.name, force=args.force)
    return 0


def _cmd_list(_: argparse.Namespace) -> int:
    for p in list_snapshots(Path.cwd()):
        print(p.name)
    return 0


def _cmd_hook(_: argparse.Namespace) -> int:
    """Claude Code PreToolUse hook. Exit 2 blocks the tool call and shows stderr to the model."""
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0  # never break the agent on a malformed event
    if payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command", "")
    cwd = Path(payload.get("cwd") or os.getcwd())

    # Commands that can delete through a script or tool: back up the folder first.
    # Rate-limited so a busy session does not copy the repo on every call.
    if RISKY_WORDS.search(command):
        last = _latest_backup(cwd)
        recent = last is not None and (time.time() - last.stat().st_mtime) < TREE_BACKUP_COOLDOWN_S
        if not recent:
            try:
                backup(cwd, None, "hook-tree")
            except OSError:
                pass  # a failed backup must not block the agent's own work

    v = check(command)
    if v.allowed:
        return 0
    try:
        snapshot(cwd, "blocked")
        saved = " A snapshot of uncommitted work was saved (agent-guard restore)."
    except SystemExit:
        saved = ""
    print(f"agent-guard blocked this command [{v.rule}]: {v.reason}. Ask the user before "
          f"running it.{saved}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="agent-guard", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="classify a command (exit 2 if destructive)")
    c.add_argument("command", nargs=argparse.REMAINDER)
    c.set_defaults(fn=_cmd_check)

    s = sub.add_parser("snapshot", help="save uncommitted work in this git repo")
    s.add_argument("--label", default="")
    s.set_defaults(fn=_cmd_snapshot)

    b = sub.add_parser("backup", help="copy files/folders in full (works without git)")
    b.add_argument("paths", nargs="*", help="default: whole folder")
    b.add_argument("--label", default="")
    b.set_defaults(fn=_cmd_backup)

    rn = sub.add_parser("run", help="back up the folder, then run a command")
    rn.add_argument("command", nargs=argparse.REMAINDER)
    rn.set_defaults(fn=_cmd_run)

    r = sub.add_parser("restore", help="restore a snapshot or backup (default: newest)")
    r.add_argument("name", nargs="?")
    r.add_argument("--force", action="store_true", help="overwrite existing files")
    r.set_defaults(fn=_cmd_restore)

    sub.add_parser("list", help="list snapshots and backups").set_defaults(fn=_cmd_list)
    sub.add_parser("hook", help="Claude Code PreToolUse hook (stdin JSON)").set_defaults(fn=_cmd_hook)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

"""agent-guard: keep coding agents from destroying uncommitted work.

Three jobs:
  check     classify a shell command; exit 2 if it would discard work
  snapshot  save uncommitted changes (tracked diff + untracked files) to .git/agent-guard
  restore   put a snapshot back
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
from dataclasses import dataclass
from pathlib import Path

ALLOW_ENV = "AGENT_GUARD_ALLOW"  # e.g. AGENT_GUARD_ALLOW=git-restore,rm-recursive (human opt-in)
MAX_UNTRACKED_BYTES = 50 * 1024 * 1024

# rule id -> (regex, why it is dangerous). Matched per simple command.
RULES: list[tuple[str, str, str]] = [
    ("git-reset-hard", r"\bgit\s+reset\b.*--hard\b",
     "git reset --hard throws away uncommitted changes"),
    ("git-checkout-discard", r"\bgit\s+checkout\s+(?:-f\b|--\s|\.(?:\s|$))",
     "git checkout here overwrites working-tree files"),
    ("git-restore", r"\bgit\s+restore\b(?!.*--staged\b)",
     "git restore overwrites working-tree files"),
    ("git-clean", r"\bgit\s+clean\b.*-[a-zA-Z]*[fF]",
     "git clean deletes untracked files"),
    ("git-stash-drop", r"\bgit\s+stash\s+(?:drop|clear)\b",
     "dropping a stash loses saved work"),
    ("git-force-push", r"\bgit\s+push\b(?!.*--force-with-lease)(?=.*(?:\s--force\b|\s-f\b))",
     "force push rewrites remote history"),
    ("rm-recursive", r"\brm\s+(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive\b)",
     "recursive delete"),
    ("find-delete", r"\bfind\b.*\s-delete\b", "find -delete removes files in bulk"),
    ("shred", r"\bshred\b", "shred destroys files unrecoverably"),
    ("truncate-zero", r"\btruncate\s+-s\s*0\b", "truncate -s 0 empties files"),
]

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


# ---------- snapshots ----------

def _git(args: list[str], cwd: Path, check_ok: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=check_ok)


def _repo_root(cwd: Path) -> Path:
    try:
        out = _git(["rev-parse", "--show-toplevel"], cwd).stdout.strip()
    except subprocess.CalledProcessError:
        raise SystemExit("agent-guard: not inside a git repository")
    return Path(out)


def _snap_root(repo: Path) -> Path:
    git_dir = _git(["rev-parse", "--git-dir"], repo).stdout.strip()
    git_dir_path = Path(git_dir)
    if not git_dir_path.is_absolute():
        git_dir_path = repo / git_dir_path
    return git_dir_path / "agent-guard" / "snapshots"


def snapshot(cwd: Path, label: str = "") -> Path:
    repo = _repo_root(cwd)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    name = f"{stamp}-{label}" if label else stamp
    dest = _snap_root(repo) / name
    (dest / "untracked").mkdir(parents=True)

    head = _git(["rev-parse", "--verify", "-q", "HEAD"], repo, check_ok=False).stdout.strip()
    if head:
        patch = _git(["diff", "HEAD", "--binary"], repo).stdout
    else:  # brand-new repo with no commits yet
        patch = _git(["diff", "--cached", "--binary"], repo).stdout + \
                _git(["diff", "--binary"], repo).stdout
    (dest / "tracked.patch").write_text(patch, encoding="utf-8")

    untracked_raw = _git(["ls-files", "--others", "--exclude-standard", "-z"], repo).stdout
    saved, skipped = [], []
    for rel in filter(None, untracked_raw.split("\0")):
        src = repo / rel
        if not src.is_file():
            continue
        if src.stat().st_size > MAX_UNTRACKED_BYTES:
            skipped.append(rel)
            continue
        target = dest / "untracked" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        saved.append(rel)

    meta = {
        "created": dt.datetime.now(dt.timezone.utc).isoformat(),
        "repo": str(repo),
        "head": head,
        "tracked_patch_bytes": len(patch.encode("utf-8")),
        "untracked_saved": saved,
        "untracked_skipped_too_big": skipped,
    }
    (dest / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return dest


def list_snapshots(cwd: Path) -> list[Path]:
    root = _snap_root(_repo_root(cwd))
    if not root.exists():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir())


def restore(cwd: Path, name: str | None, force: bool = False) -> Path:
    repo = _repo_root(cwd)
    snaps = list_snapshots(cwd)
    if not snaps:
        raise SystemExit("agent-guard: no snapshots in this repo")
    if name is None:
        chosen = snaps[-1]
    else:
        matches = [s for s in snaps if s.name == name or s.name.endswith(name)]
        if len(matches) != 1:
            raise SystemExit(f"agent-guard: '{name}' matches {len(matches)} snapshots")
        chosen = matches[0]

    patch_file = chosen / "tracked.patch"
    if patch_file.stat().st_size:
        proc = subprocess.run(["git", "apply", "--binary", str(patch_file)],
                              cwd=repo, capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit("agent-guard: patch did not apply cleanly, nothing else changed.\n"
                             + proc.stderr)

    restored = []
    for src in (chosen / "untracked").rglob("*"):
        if not src.is_file():
            continue
        rel = src.relative_to(chosen / "untracked")
        target = repo / rel
        if target.exists() and not force:
            continue  # never overwrite a file that exists now unless asked
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        restored.append(str(rel))
    print(f"restored {chosen.name}: tracked patch {'applied' if patch_file.stat().st_size else 'empty'}, "
          f"{len(restored)} untracked file(s) written")
    return chosen


# ---------- CLI ----------

def _cmd_check(args: argparse.Namespace) -> int:
    parts = list(args.command)
    if parts and parts[0] == "--":
        parts = parts[1:]
    command = " ".join(parts)
    v = check(command)
    if v.allowed:
        print("allowed")
        return 0
    print(f"BLOCKED [{v.rule}] {v.reason}\n  command piece: {v.command}\n"
          f"  To allow once a human can run: {ALLOW_ENV}={v.rule} <command>")
    return 2


def _cmd_snapshot(args: argparse.Namespace) -> int:
    dest = snapshot(Path.cwd(), args.label or "")
    print(dest)
    return 0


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
    v = check(command)
    if v.allowed:
        return 0
    try:
        snapshot(Path(payload.get("cwd") or os.getcwd()), "blocked")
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

    s = sub.add_parser("snapshot", help="save uncommitted work in this repo")
    s.add_argument("--label", default="")
    s.set_defaults(fn=_cmd_snapshot)

    r = sub.add_parser("restore", help="restore a snapshot (default: newest)")
    r.add_argument("name", nargs="?")
    r.add_argument("--force", action="store_true", help="overwrite existing untracked files")
    r.set_defaults(fn=_cmd_restore)

    sub.add_parser("list", help="list snapshots").set_defaults(fn=_cmd_list)
    sub.add_parser("hook", help="Claude Code PreToolUse hook (stdin JSON)").set_defaults(fn=_cmd_hook)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

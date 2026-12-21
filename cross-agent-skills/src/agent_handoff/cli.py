"""agent-handoff: keep the goal, decisions and next step alive across context compaction.

  save   write the handoff note (goal, decisions, open files, next step)
  show   print the current note
  hook   Claude Code hooks:
           pre-compact    read the transcript and save a note automatically
           session-start  print the note so it lands in the context after compaction

The note lives at .agent-handoff/handoff.md in the project folder.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

NOTE_DIR = ".agent-handoff"
NOTE_FILE = "handoff.md"
MAX_OPEN_FILES = 15
MAX_GOAL_CHARS = 400


def note_path(root: Path) -> Path:
    return root / NOTE_DIR / NOTE_FILE


def render(goal: str, decisions: list[str], open_files: list[str], next_step: str,
           source: str) -> str:
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Handoff note",
        f"saved: {now} (source: {source})",
        "",
        "## Goal",
        goal.strip() or "(not recorded)",
        "",
        "## Decisions made",
    ]
    lines += [f"- {d}" for d in decisions] or ["- (none recorded)"]
    lines += ["", "## Open files"]
    lines += [f"- {f}" for f in open_files] or ["- (none recorded)"]
    lines += ["", "## Next step", next_step.strip() or "(not recorded)", ""]
    return "\n".join(lines)


def save(root: Path, goal: str, decisions: list[str], open_files: list[str],
         next_step: str, source: str = "manual") -> Path:
    path = note_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(goal, decisions, open_files, next_step, source), encoding="utf-8")
    return path


# ---------- reading a Claude Code transcript (JSONL) ----------

def _blocks(message: dict) -> list:
    content = message.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content if isinstance(content, list) else []


def read_transcript(path: Path) -> tuple[str, list[str]]:
    """Return (first real user request, recent file paths touched by tools).

    The format is not a public contract. Unknown lines are skipped, so a changed
    format yields an empty goal and file list rather than an error.
    """
    goal = ""
    files: list[str] = []
    if not path.exists():
        return goal, files
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        if not isinstance(message, dict):
            continue
        for block in _blocks(message):
            if not isinstance(block, dict):
                continue
            if entry.get("type") == "user" and block.get("type") == "text" and not goal:
                text = (block.get("text") or "").strip()
                if text and not text.startswith("<"):
                    goal = text[:MAX_GOAL_CHARS]
            if block.get("type") == "tool_use":
                tool_input = block.get("input") or {}
                p = tool_input.get("file_path") or tool_input.get("path")
                if isinstance(p, str) and p:
                    if p in files:
                        files.remove(p)
                    files.append(p)
    return goal, files[-MAX_OPEN_FILES:]


# ---------- CLI ----------

def _cmd_save(args: argparse.Namespace) -> int:
    path = save(Path(args.root).resolve(), args.goal, args.decision or [], args.open or [],
                args.next or "", source="manual")
    print(path)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    path = note_path(Path(args.root).resolve())
    if not path.exists():
        print("no handoff note saved yet", file=sys.stderr)
        return 1
    print(path.read_text(encoding="utf-8"))
    return 0


def _cmd_hook(args: argparse.Namespace) -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0  # never break the agent on a malformed event
    cwd = Path(payload.get("cwd") or ".").resolve()
    if args.event == "pre-compact":
        goal, files = read_transcript(Path(payload.get("transcript_path") or ""))
        prev = note_path(cwd)
        # Keep a manual goal and decisions if a note exists; refresh files and goal.
        decisions: list[str] = []
        next_step = ""
        if prev.exists():
            decisions, next_step = _keep_manual_sections(prev.read_text(encoding="utf-8"))
        save(cwd, goal or "(not recorded)", decisions, files, next_step,
             source=f"pre-compact ({payload.get('trigger', 'auto')})")
        return 0
    if args.event == "session-start":
        path = note_path(cwd)
        if path.exists():
            print("Context was compacted. Your saved handoff note follows; resume from it.\n")
            print(path.read_text(encoding="utf-8"))
        return 0
    return 0


def _keep_manual_sections(text: str) -> tuple[list[str], str]:
    decisions, next_step, section = [], "", ""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if section == "Decisions made" and line.startswith("- ") and "(none recorded)" not in line:
            decisions.append(line[2:])
        if section == "Next step" and line.strip() and "(not recorded)" not in line:
            next_step = (next_step + "\n" + line).strip()
    return decisions, next_step


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="agent-handoff", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", default=".", help="project folder (default: current directory)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("save", help="write the handoff note")
    s.add_argument("--goal", required=True)
    s.add_argument("--decision", action="append", help="repeatable")
    s.add_argument("--open", action="append", help="open file, repeatable")
    s.add_argument("--next", help="the next step, one line")
    s.set_defaults(fn=_cmd_save)

    sub.add_parser("show", help="print the note").set_defaults(fn=_cmd_show)

    h = sub.add_parser("hook", help="Claude Code hook (stdin JSON)")
    h.add_argument("event", choices=["pre-compact", "session-start"])
    h.set_defaults(fn=_cmd_hook)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

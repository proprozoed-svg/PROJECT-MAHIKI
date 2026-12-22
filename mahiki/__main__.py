"""Chat with MAHIKI in the terminal: python -m mahiki"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .context import ChatSession
from .core import Core
from .gateway import ToolGateway
from .memory import UNSURE_ENV, Memory, load_unsure_below
from .models import build_models
from .rules import load_rules
from .skills import SkillRegistry
from .store import TaskStore


def main() -> int:
    home = Path(os.environ.get("MAHIKI_HOME", Path.home() / ".mahiki"))
    home.mkdir(parents=True, exist_ok=True)
    rules = load_rules(home / "RULES.md")  # loaded once per session, under 200 lines
    core = Core(
        TaskStore(home / "tasks.db"),
        ToolGateway(home / "sandbox", audit_path=home / "audit.jsonl"),
        build_models(),
        rules=rules,
        session=ChatSession(),
        skills=SkillRegistry(home / "skills"),
        memory=Memory(str(home / "memory.db")),
        unsure_below=load_unsure_below(os.environ.get(UNSURE_ENV)),
    )
    for task_id in core.recover():
        print(f"(task {task_id} was unfinished and is now marked interrupted)")
    print("MAHIKI first slice. Empty line to quit.")
    while True:
        try:
            line = input("you> ")
        except EOFError:
            return 0
        if not line.strip():
            return 0
        try:
            reply = core.handle(line)
        except Exception:  # one bad message must not end the session; details stay out of the terminal
            print("mahiki> Something went wrong with that message. Nothing was changed.  [error, none]")
            continue
        print(f"mahiki> {reply.text}  [{reply.state}, {reply.specialist}]")
        for step in reply.plan:
            print(f"   plan {step}")
        for check in reply.checks:
            print(f"   {check}")


if __name__ == "__main__":
    sys.exit(main())

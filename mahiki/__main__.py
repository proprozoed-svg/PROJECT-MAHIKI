"""Chat with MAHIKI in the terminal: python -m mahiki"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .adapters import ClaudeAdapter
from .core import Core
from .gateway import ToolGateway
from .store import TaskStore


def main() -> int:
    home = Path(os.environ.get("MAHIKI_HOME", Path.home() / ".mahiki"))
    home.mkdir(parents=True, exist_ok=True)
    core = Core(TaskStore(home / "tasks.db"), ToolGateway(home / "sandbox", audit_path=home / "audit.jsonl"), ClaudeAdapter())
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
        reply = core.handle(line)
        print(f"mahiki> {reply.text}  [{reply.state}, {reply.specialist}]")
        for check in reply.checks:
            print(f"   {check}")


if __name__ == "__main__":
    sys.exit(main())

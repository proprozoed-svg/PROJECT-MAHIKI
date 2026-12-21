"""Run MAHIKI.

    python -m mahiki          chat in the terminal
    python -m mahiki --web    local web UI at http://127.0.0.1:8765 (localhost only)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .approvals import ApprovalQueue
from .context import ChatSession
from .core import Core
from .gateway import RISK_TIER, ToolGateway
from .memory import Memory
from .models import build_models
from .rules import load_rules
from .skills import SkillRegistry
from .store import TaskStore


def build_app(home: Path, models=None):
    """Wire every part together from one home folder. Returns (core, memory, approvals)."""
    home.mkdir(parents=True, exist_ok=True)
    approvals = ApprovalQueue(tiers=dict(RISK_TIER))
    gateway = ToolGateway(home / "sandbox", audit_path=home / "audit.jsonl", approver=approvals.approver)
    memory = Memory(str(home / "memory.db"))
    core = Core(
        TaskStore(home / "tasks.db"),
        gateway,
        models if models is not None else build_models(),
        rules=load_rules(home / "RULES.md"),  # loaded once per session, under 200 lines
        session=ChatSession(),
        skills=SkillRegistry(home / "skills"),
        memory=memory,
    )
    return core, memory, approvals


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    home = Path(os.environ.get("MAHIKI_HOME", Path.home() / ".mahiki"))
    core, memory, approvals = build_app(home)
    for task_id in core.recover():
        print(f"(task {task_id} was unfinished and is now marked interrupted)")

    if "--web" in argv:
        from .web import make_server

        server = make_server(core, memory, approvals)
        port = server.server_address[1]
        print(f"MAHIKI web UI: http://127.0.0.1:{port}  (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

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
        for step in reply.plan:
            print(f"   plan {step}")
        for check in reply.checks:
            print(f"   {check}")


if __name__ == "__main__":
    sys.exit(main())

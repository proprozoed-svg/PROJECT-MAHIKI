"""Mahiki device agent: lets the server read/edit files and run approved commands on one device.

Stdlib only. Talks to the agent bridge (bridge/) over HTTP. Every action goes through
the tier gates in ``gates.py``; nothing here bypasses them.
"""

from .gates import Decision, Tier, decide, decide_command, check_path
from .files import FileOps, OpError
from .approvals import ApprovalStore

__all__ = ["Decision", "Tier", "decide_command", "check_path", "FileOps", "OpError", "ApprovalStore"]

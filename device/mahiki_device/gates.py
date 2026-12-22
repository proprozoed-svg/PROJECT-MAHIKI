"""Tier gates for device actions.

Tier 0: read and list inside the allowed roots. Runs at once.
Tier 1: write or edit inside the allowed roots. Runs at once, but the old file is
        copied to a backup first so the change can be undone.
Tier 2: run a command. Never runs without a human approval for that exact command.
Refused: anything outside the roots, secret-looking files, privilege or network
         tools, and any op not in the table below.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path


class Tier(IntEnum):
    READ = 0
    WRITE = 1
    COMMAND = 2


OPS = {
    "list_dir": Tier.READ,
    "read_file": Tier.READ,
    "write_file": Tier.WRITE,
    "edit_file": Tier.WRITE,
    "run_command": Tier.COMMAND,
}

# Commands that are refused even with approval: privilege escalation, remote shells,
# raw disk and power tools. Matched on the executable's basename.
DENY_COMMANDS = frozenset({
    "sudo", "su", "doas", "pkexec", "runas", "ssh", "scp", "sftp", "nc", "ncat",
    "telnet", "dd", "mkfs", "shutdown", "reboot", "halt", "poweroff", "passwd",
    "chown", "chmod", "iptables", "crontab", "systemctl",
})

# Files that hold secrets. Never read, listed or written, even inside a root.
DENY_NAME_PATTERNS = [
    re.compile(r"^\.env(\..*)?$"),
    re.compile(r"^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$"),
    re.compile(r".*\.(pem|key|p12|pfx|kdbx)$"),
    re.compile(r"^(\.netrc|\.pgpass|credentials(\.json)?|keyring.*|approval\.key)$"),
]
DENY_DIR_NAMES = frozenset({".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker"})

MAX_READ_BYTES = 256 * 1024
MAX_WRITE_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024


@dataclass(frozen=True)
class Decision:
    allowed: bool
    tier: Tier | None
    reason: str = ""


def check_path(path: str, roots: list[str], state_dir: str | None = None) -> str:
    """Return the resolved real path, or raise PermissionError. Symlinks are resolved,
    so a link inside a root that points outside it is refused."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise PermissionError("path must be a non-empty string")
    real = os.path.realpath(os.path.expanduser(path))
    if state_dir and _inside(real, os.path.realpath(state_dir)):
        raise PermissionError("the agent's own state folder is off limits")
    if not any(_inside(real, os.path.realpath(r)) for r in roots):
        raise PermissionError("path is outside the allowed folders")
    parts = Path(real).parts
    if any(p in DENY_DIR_NAMES for p in parts):
        raise PermissionError("secret folder")
    name = Path(real).name
    if any(p.match(name) for p in DENY_NAME_PATTERNS):
        raise PermissionError("looks like a secret file")
    return real


def decide_command(argv: list[str]) -> Decision:
    """Command gate: refuses denied tools and empty or shell-style argv.
    Approval is a separate step (approvals.py)."""
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return Decision(False, None, "argv must be a non-empty list of strings")
    if len(argv) > 64 or sum(len(a) for a in argv) > 4096:
        return Decision(False, None, "command too long")
    exe = Path(argv[0]).name.lower()
    if exe.endswith(".exe"):
        exe = exe[:-4]
    if exe in DENY_COMMANDS:
        return Decision(False, None, f"'{exe}' is not allowed on any device")
    if "\x00" in "".join(argv):
        return Decision(False, None, "NUL byte in argument")
    return Decision(True, Tier.COMMAND, "needs approval")


def decide(op: str) -> Decision:
    if op not in OPS:
        return Decision(False, None, f"unknown op '{op}'")
    return Decision(True, OPS[op], "")


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives on Windows
        return False

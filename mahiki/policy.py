"""Owner policy for one user: policy.json in the user's folder, outside the sandbox the model can reach.

Rules, all optional:
  "version": 1                          required
  "deny_tools": ["net.fetch", ...]      these tools are always refused for this user
  "ask_tools": ["fs.write", ...]        these tools always need the owner's approval first
  "ask_tiers": [2]                      every tool of these tiers (0-3) needs the owner's approval first
  "quiet_hours": {"start": "22:00", "end": "07:00", "timezone": "Europe/London"}
      Daylight saving: a local time that does not exist (the clocks jump forward across the gap) cannot be
      reached, so a window that lies only inside the gap pauses nothing that night. This is documented
      behaviour, not a bug; a window that starts before the gap and ends after it still pauses through it.
      Background tasks for this user start no new step in the window. A window whose start is later
      than its end crosses midnight. Times are local to the named zone, so daylight saving is followed.

Fail closed. A policy.json that is present but invalid refuses every tool above read (tier 0) and pauses
this user's background tasks until the file is fixed. A missing file means no rules at all.

Every rule that fires is written to the user's journal: policy_deny, policy_ask, policy_quiet (when
quiet hours start or end, or the file is invalid) and policy_invalid (once for each new error).
A call that no rule touches is not a policy decision, so nothing is written for it.
"""
from __future__ import annotations

from .safe_read import read_regular

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .gateway import RISK_TIER

POLICY_FILE = "policy.json"
MAX_POLICY_BYTES = 16_384  # a policy is a few lines; anything bigger is refused before it is parsed
KEYS = frozenset({"version", "deny_tools", "ask_tools", "ask_tiers", "quiet_hours"})
HHMM = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")


class PolicyError(ValueError):
    """The policy file is not valid. The message is shown to the owner and written to the journal."""


@dataclass(frozen=True)
class QuietHours:
    start: int  # minutes after local midnight
    end: int
    zone_name: str
    zone: ZoneInfo

    def active(self, now: float) -> bool:
        local = datetime.fromtimestamp(now, self.zone)
        minute = local.hour * 60 + local.minute
        if self.start < self.end:
            return self.start <= minute < self.end
        return minute >= self.start or minute < self.end  # the window crosses midnight


@dataclass(frozen=True)
class Policy:
    deny_tools: frozenset[str] = frozenset()
    ask_tools: frozenset[str] = frozenset()
    ask_tiers: frozenset[int] = frozenset()
    quiet: QuietHours | None = None


def _tool_list(data: dict[str, Any], key: str) -> frozenset[str]:
    items = data.get(key, [])
    if not isinstance(items, list) or not all(isinstance(t, str) for t in items):
        raise PolicyError(f'"{key}" must be a list of tool names')
    unknown = sorted(t for t in items if t not in RISK_TIER)
    if unknown:
        raise PolicyError(f'unknown tool in "{key}": ' + ", ".join(unknown))
    return frozenset(items)


def _minutes(value: Any, field_name: str) -> int:
    match = HHMM.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise PolicyError(f"quiet_hours {field_name} must be HH:MM in 24-hour time, such as 22:00")
    return int(match.group(1)) * 60 + int(match.group(2))


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise PolicyError(f"duplicate key {key!r}; a key may appear only once")
        out[key] = value
    return out


def parse(text: str) -> Policy:
    """Validate the whole file. Any problem raises PolicyError: nothing is half applied."""
    if len(text.encode("utf-8", errors="replace")) > MAX_POLICY_BYTES:
        raise PolicyError(f"policy.json is larger than {MAX_POLICY_BYTES} bytes")
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except RecursionError:
        raise PolicyError("policy.json is nested too deeply") from None
    except PolicyError:
        raise
    except ValueError:
        raise PolicyError("policy.json is not valid JSON") from None
    if not isinstance(data, dict):
        raise PolicyError("policy.json must hold one object")
    unknown = sorted(set(data) - KEYS)
    if unknown:
        raise PolicyError("unknown rule: " + ", ".join(unknown))
    version = data.get("version")
    if isinstance(version, bool) or version != 1:
        raise PolicyError('"version" must be 1')
    tiers = data.get("ask_tiers", [])
    if not isinstance(tiers, list) or any(isinstance(t, bool) or not isinstance(t, int) or t not in (0, 1, 2, 3)
                                          for t in tiers):
        raise PolicyError('"ask_tiers" must be a list of tiers, each 0, 1, 2 or 3')
    quiet = None
    if "quiet_hours" in data:
        q = data["quiet_hours"]
        if not isinstance(q, dict) or set(q) != {"start", "end", "timezone"}:
            raise PolicyError('"quiet_hours" needs exactly start, end and timezone')
        start = _minutes(q["start"], "start")
        end = _minutes(q["end"], "end")
        if start == end:
            raise PolicyError("quiet_hours start and end must differ")
        name = q["timezone"]
        if not isinstance(name, str) or not name or name.startswith("/") or ".." in name:
            raise PolicyError("quiet_hours timezone must be an IANA name such as Europe/London")
        try:
            zone = ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError, TypeError):  # a directory or a NUL is not a zone
            raise PolicyError(f"unknown time zone {name!r}") from None
        quiet = QuietHours(start, end, name, zone)
    return Policy(_tool_list(data, "deny_tools"), _tool_list(data, "ask_tools"), frozenset(tiers), quiet)


def load(folder: str | Path) -> tuple[Policy | None, str | None]:
    """(policy, None) when valid, (None, message) when invalid. Only a true absence is an empty policy:
    a broken symlink, a directory, a named pipe or an unreadable file is invalid, never silently no rules."""
    path = Path(folder) / POLICY_FILE
    if not path.exists() and not path.is_symlink():
        return Policy(), None
    if not path.is_file():  # a directory, a broken link or a named pipe: never read it, never allow by default
        return None, "policy.json must be a regular file"
    try:
        raw = read_regular(path, MAX_POLICY_BYTES + 1)  # opened without blocking; checked as a regular file
        text = raw.decode("utf-8")
    except ValueError:
        return None, "policy.json must be a regular file of a sane size"
    except (OSError, UnicodeDecodeError):
        return None, "policy.json cannot be read"
    try:
        return parse(text), None
    except PolicyError as exc:
        return None, str(exc)


class PolicyEngine:
    """One per user. Writes its decisions through the user's own journal, so the chain covers them."""

    def __init__(self, folder: str | Path, journal, user_id: str, clock: Callable[[], float] = time.time,
                 server_safe: Callable[[], bool] | None = None) -> None:
        self.folder = Path(folder)
        self.journal = journal
        self.user_id = user_id
        self.clock = clock
        self.server_safe = server_safe  # server-wide safe mode: when on, only tier 0 runs
        self._last_error: str | None = None
        self._quiet_state = False  # a fresh engine starts resumed; only changes are journaled

    def _event(self, event: str, **fields: Any) -> None:
        self.journal.append(self.user_id, event, **fields)

    def _current(self) -> tuple[Policy | None, str | None]:
        policy, error = load(self.folder)
        if error != self._last_error:
            self._last_error = error
            if error is not None:
                self._event("policy_invalid", reason=error)
        return policy, error

    def decide(self, tool: str, tier: int, task_id: str = "") -> tuple[str, str]:
        """('allow' | 'ask' | 'deny', reason). Called by the gateway before any tier or approval check."""
        if tier > 0 and self.server_safe is not None and self.server_safe():
            self._event("policy_deny", tool=tool, reason="safe_mode")
            return "deny", "safe mode is on: only reads run until the owner turns it off"
        policy, error = self._current()
        if error is not None:
            if tier > 0:
                self._event("policy_deny", tool=tool, reason="invalid policy")
                return "deny", "policy.json is invalid, so only reads run until it is fixed"
            return "allow", ""
        # web.browse is a network read: the owner's net.fetch rules and tier-2 asks cover it as well.
        names = {tool, "net.fetch"} if tool == "web.browse" else {tool}
        policy_tier = 2 if tool == "web.browse" else tier
        if names & policy.deny_tools:
            self._event("policy_deny", tool=tool, reason="deny_tools")
            return "deny", f"policy: {tool} is not allowed for this user"
        if names & policy.ask_tools or policy_tier in policy.ask_tiers:
            rule = "ask_tools" if names & policy.ask_tools else "ask_tiers"
            self._event("policy_ask", tool=tool, reason=rule)
            return "ask", "policy asks for your approval for this"
        return "allow", ""

    def quiet_now(self) -> bool:
        """True when background steps for this user must not start. Journals each change of state."""
        policy, error = self._current()
        if error is not None:
            paused, reason = True, "invalid policy"
        elif policy.quiet is None:
            paused, reason = False, ""
        else:
            paused, reason = policy.quiet.active(self.clock()), "quiet_hours"
        if paused != self._quiet_state:
            self._quiet_state = paused
            self._event("policy_quiet", state="paused" if paused else "resumed", reason=reason)
        return paused


def starter(zone: str) -> dict[str, Any]:
    """The safe starting policy: ask before tier-2 tools, refuse the fetch tool, and pause background
    steps from 23:00 to 07:00 in the owner's own zone. The zone is checked by the caller with parse()."""
    return {
        "version": 1,
        "deny_tools": ["net.fetch"],
        "ask_tiers": [2],
        "quiet_hours": {"start": "23:00", "end": "07:00", "timezone": zone},
    }


def explain(policy: Policy) -> list[str]:
    """Each rule in plain words, for the owner."""
    lines = []
    if policy.deny_tools:
        lines.append("Refused for this user, always: " + ", ".join(sorted(policy.deny_tools)) + ".")
    if policy.ask_tools:
        lines.append("Needs your approval each time: " + ", ".join(sorted(policy.ask_tools)) + ".")
    if policy.ask_tiers:
        names = {0: "reads", 1: "writes inside the sandbox", 2: "network tools", 3: "irreversible actions"}
        lines.append("Needs your approval each time, by risk level: " +
                     "; ".join(f"tier {t} ({names[t]})" for t in sorted(policy.ask_tiers)) + ".")
    q = policy.quiet
    if q is not None:
        kind = "across midnight" if q.start > q.end else "in one day"
        lines.append(f"Background tasks pause from {q.start // 60:02d}:{q.start % 60:02d} to "
                     f"{q.end // 60:02d}:{q.end % 60:02d} {q.zone_name} ({kind}). Running steps finish.")
    if not lines:
        lines.append("No rules are set. Every tool runs under the normal tier and approval checks.")
    return lines


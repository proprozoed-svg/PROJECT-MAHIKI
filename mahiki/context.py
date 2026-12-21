"""Chat history with compaction. The stable prefix (rules and system text) never changes;
only the history block after it changes, so prompt caching keeps working.

Compaction is deterministic: older turns are folded into short one-line notes. No model call,
so it cannot fail or invent facts.
"""
from __future__ import annotations

from dataclasses import dataclass, field

NOTE_CHARS = 60


@dataclass
class ChatSession:
    """Recent turns fit in budget_chars. Older turns become notes, capped at summary_chars."""

    budget_chars: int = 2000
    keep_last: int = 4
    summary_chars: int = 600
    turns: list[tuple[str, str]] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)

    def _turn_chars(self) -> int:
        return sum(len(t) for _, t in self.turns)

    def _summary_chars(self) -> int:
        return sum(len(s) + 1 for s in self.summary)

    def size(self) -> int:
        return self._turn_chars() + self._summary_chars()

    def add(self, role: str, text: str) -> None:
        self.turns.append((role, text))
        self._compact()

    def _compact(self) -> None:
        while self._turn_chars() > self.budget_chars and len(self.turns) > self.keep_last:
            role, text = self.turns.pop(0)
            flat = " ".join(text.split())
            note = f"{role}: {flat[:NOTE_CHARS]}" + ("..." if len(flat) > NOTE_CHARS else "")
            self.summary.append(note)
        # The summary has its own cap. Drop the oldest notes first.
        while self._summary_chars() > self.summary_chars and self.summary:
            self.summary.pop(0)

    def render(self) -> str:
        if not self.turns and not self.summary:
            return ""
        lines = []
        if self.summary:
            lines.append("Earlier in this chat (compacted):")
            lines += [f"- {s}" for s in self.summary]
        lines += [f"{role}: {text}" for role, text in self.turns]
        return "\n".join(lines)

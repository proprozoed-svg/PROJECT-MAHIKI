"""Skills loaded on demand. Only name, description and triggers sit in the index.
A skill's body is read from disk only when one of its triggers appears in the goal.

File format (skills/<name>.md):
    ---
    name: python-tests
    description: how to write small unittest files
    triggers: test, unittest, pytest
    ---
    body text ...
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

MAX_SKILLS_PER_TASK = 3
MAX_SKILL_CHARS = 4000
WORD = re.compile(r"[a-z0-9]+")
SUFFIXES = ("ing", "ed", "es", "s")  # simple stemming: "unittests" and "testing" match "unittest" and "test"


def stem(word: str) -> str:
    for suffix in SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    triggers: tuple[str, ...]
    path: Path


def _front_matter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta = {}
    for line in parts[1].splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            meta[key.strip().lower()] = value.strip()
    return meta, parts[2].lstrip("\n")


class SkillRegistry:
    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.skills = self._index()

    def _index(self) -> list[Skill]:
        if not self.directory.is_dir():
            return []
        found = []
        for path in sorted(self.directory.glob("*.md")):
            meta, _ = _front_matter(path.read_text(encoding="utf-8", errors="replace")[:MAX_SKILL_CHARS])
            triggers = tuple(stem(t.strip().lower()) for t in meta.get("triggers", "").split(",") if t.strip())
            found.append(Skill(meta.get("name", path.stem), meta.get("description", ""), triggers, path))
        return found

    def select(self, goal: str) -> list[Skill]:
        words = {stem(w) for w in WORD.findall(goal.lower())}
        hits = [s for s in self.skills if words & set(s.triggers)]
        return hits[:MAX_SKILLS_PER_TASK]

    def body(self, skill: Skill) -> str:
        text = skill.path.read_text(encoding="utf-8", errors="replace")
        _, body = _front_matter(text)
        return body[:MAX_SKILL_CHARS].strip()

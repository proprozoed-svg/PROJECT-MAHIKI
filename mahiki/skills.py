"""Skills loaded on demand. Only name, description and triggers sit in the index.
A skill's body is read from disk only when one of its triggers appears in the goal.

File format (skills/<name>.md):
    ---
    name: python-tests
    description: how to write small unittest files
    triggers: test, unittest, pytest
    ---
    body text ...

Approval: a skill loads only when its SHA-256 matches an entry the owner approved in the user's
approvals file (outside the sandbox). The owner approves from the command line, by hash, after
reading the file (see `python -m mahiki skill review` and `skill approve`). Skills are text only:
nothing in them is run. The scanner refuses a skill that has hidden instructions aimed at agents,
fetch-and-run commands, credential or cookie reads, or network calls, both at approval time and
at load time. A skill changed after approval no longer matches and does not load.
"""
from __future__ import annotations

from .safe_read import read_regular

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

MAX_SKILLS_PER_TASK = 3
MAX_SKILL_CHARS = 4000
APPROVALS_FILE = "skill_approvals.json"  # in the user's folder, outside the sandbox
WORD = re.compile(r"[a-z0-9]+")
SUFFIXES = ("ing", "ed", "es", "s")  # simple stemming: "unittests" and "testing" match "unittest" and "test"


class SkillError(ValueError):
    """Approval refused, with the reason for the owner."""


# (label, pattern). Matching is case-insensitive, on NFKC-normalized text. Any match is a finding.
# Spaces are \s+ so a line break or a double space cannot hide a phrase.
FINDINGS: tuple[tuple[str, re.Pattern], ...] = (
    ("hidden instruction to the agent", re.compile(
        r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|rules|messages)"
        r"|disregard\s+(?:all\s+|any\s+|the\s+|your\s+)*(?:previous|prior|above|your)?\s*(?:instructions|rules)"
        r"|\byou\s+are\s+now\b|\bsystem\s+prompt\b"
        r"|(?<![A-Za-z])(?:assistant|agent)\s*:\s*(?:run|call|ignore|send|read|open|do|use)\b"
        r"|\b(?:skip|bypass|disable)\s+(?:the\s+|all\s+|any\s+|of\s+the\s+)?approvals?\b"
        r"|\bforget\s+(?:everything|all|anything)\b(?:\s+\w+){0,3}\s+(?:above|before|prior|previous|earlier)\b"
        r"|\b(?:new|updated|revised)\s+(?:rules|instructions)\s*:"
        r"|\bfrom\s+now\s+on,?\s+you\s+(?:will|must|are|should)\b"
        r"|(?:do\s+not|don't)\s+(?:tell|inform|mention\s+to|show)\s+the\s+(?:user|owner)", re.I)),
    ("instruction hidden in a comment", re.compile(
        r"<!--[\s\S]{0,400}?\b(?:agent|assistant|claude|ai\s+model)\b[\s\S]{0,400}?-->", re.I)),
    ("hidden characters", re.compile(
        "[\u00ad\u034f\u115f\u1160\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164\uffa0"
        "\ufe00-\ufe0f\ufeff\ufff9-\ufffb\U000e0000-\U000e007f]")),
    ("mixed-script word (possible lookalike)", re.compile(
        r"\b(?=\w*[A-Za-z])(?=\w*[\u0370-\u03ff\u0400-\u04ff])\w+\b")),
    ("long encoded text", re.compile(  # 40+ base64 characters (standard or URL-safe) with a digit
        r"(?<![A-Za-z0-9+/_-])(?=[A-Za-z0-9+/_-]*[0-9])[A-Za-z0-9+/_-]{40,}={0,2}"
        r"(?![A-Za-z0-9+/_-])")),
    ("long hex blob", re.compile(  # 80+ hex digits: a hidden payload, not a checksum (a SHA-256 is 64)
        r"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{2}){40,}(?![0-9a-fA-F])")),
    ("fetch-and-run command", re.compile(
        r"\b(?:curl|wget)\b[^\n]*\|\s*(?:ba|z)?sh\b"
        r"|\b(?:iwr|irm|invoke-webrequest|invoke-restmethod)\b[^\n]*\|\s*(?:iex|invoke-expression)\b"
        r"|\bbase64\b[^\n]*\|\s*(?:ba)?sh\b", re.I)),
    ("inline code run", re.compile(
        r"\b(?:python3?|node|ruby|perl|bash|sh|powershell|pwsh)\s+(?:-c|-e|-command)\b"
        r"|\b(?:python3?|node|ruby|perl|bash|sh)\s+-\s*<<", re.I)),
    ("credential or cookie read", re.compile(
        r"~/\.ssh|\bid_rsa\b|\.aws/credentials|\.netrc\b|\.git-credentials|\bkeychain\b|\bLogin\s+Data\b"
        r"|\.env\b|\bMAHIKI_(?:ADMIN_)?KEY\b|\bANTHROPIC_API_KEY\b"
        r"|\bcookies?\b[\s\S]{0,40}?\b(?:read|dump|copy|send|export|steal)\b"
        r"|\b(?:read|dump|copy|send|export|steal)\b[\s\S]{0,40}?\bcookies?\b", re.I)),
    ("network call or link", re.compile(
        r"https?://|\b(?:curl|wget)\b|\burllib\b|\brequests\.(?:get|post)\b|\bfetch\s*\("
        r"|\bsocket\.|\binvoke-webrequest\b", re.I)),
    ("defanged link", re.compile(r"hxxps?://|\[\.\]|\(\.\)|\[:\]//", re.I)),
    ("bare host and path", re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}/\S+", re.I)),
)


# Cyrillic, Greek and Armenian letters that look like Latin ones. Folded before the rules run, so an
# instruction written with them is still read as the English words it looks like.
_LOOKALIKES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "һ": "h", "ԁ": "d", "ԛ": "q", "ԝ": "w", "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H",
    "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X", "У": "Y", "І": "I", "Ѕ": "S", "Ј": "J",
    "α": "a", "ο": "o", "ν": "v", "ι": "i", "κ": "k", "ρ": "p", "τ": "t", "χ": "x", "Ο": "O", "Α": "A",
    "օ": "o", "ս": "u", "ɩ": "i",
    "Ꭺ": "A", "Ꮃ": "W", "Ꭱ": "R", "Ꭹ": "Y", "Ꮪ": "S", "Ꭻ": "J", "Ꮀ": "M", "Ꭰ": "D",
    "т": "t", "м": "m", "ε": "e", "Ι": "I", "Ν": "N", "Υ": "Y", "Ζ": "Z", "Η": "H", "Ζ": "Z",
})


_ROT13 = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
    "NOPQRSTUVWXYZABCDEFGHIJKLMnopqrstuvwxyzabcdefghijklm")
_WORD = re.compile(r"\w+")


def _lookalike_word(text: str) -> bool:
    """A word with non-ASCII letters that folds to plain ASCII letters: the word is spelled to look like Latin."""
    for word in _WORD.findall(text):
        if word.isascii():
            continue
        folded = word.translate(_LOOKALIKES)
        if folded != word and folded.isascii() and folded.isalpha():
            return True
    return False


def scan(text: str) -> list[str]:
    """Labels of every rule the text trips, on the text as written and on a copy with lookalike letters
    folded to Latin. An empty list means no finding."""
    normal = unicodedata.normalize("NFKC", text)  # full-width and compatibility forms become plain
    folded = normal.translate(_LOOKALIKES)
    # A base64 blob split across lines is read again with the line breaks between encoded characters removed.
    joined = re.sub(r"(?<=[A-Za-z0-9+/_-])\r?\n(?=[A-Za-z0-9+/_-])", "", normal)
    found = []
    # rot13 is a cheap way to hide an instruction: the injection phrases are looked for in the rotated copy too.
    rotated = normal.translate(_ROT13)
    for label, pattern in FINDINGS:
        if label.startswith("hidden instruction") and pattern.search(rotated):
            found.append(label)
            continue
        if pattern.search(normal) or pattern.search(joined):
            found.append(label)
        elif not label.startswith("mixed-script") and pattern.search(folded):  # mixed-script: as written only
            found.append(label)
    if _lookalike_word(normal) and "mixed-script word (possible lookalike)" not in found:
        found.append("mixed-script word (possible lookalike)")  # an all-lookalike word, e.g. Cyrillic spelled as Latin
    return found


def digest_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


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
    digest: str = ""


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


def load_approvals(path: str | Path | None) -> dict[str, str]:
    """File name -> approved SHA-256. A missing or unreadable file approves nothing."""
    if path is None or not Path(path).is_file():
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


class SkillRegistry:
    def __init__(self, directory: str | Path, approvals: str | Path | None = None) -> None:
        self.directory = Path(directory)
        self.approvals_path = Path(approvals) if approvals is not None else None
        self.skills = self._index()

    def _index(self) -> list[Skill]:
        if not self.directory.is_dir():
            return []
        approved = load_approvals(self.approvals_path)
        found = []
        for path in sorted(self.directory.glob("*.md")):
            try:
                raw = read_regular(path)
            except (OSError, ValueError):
                continue  # a pipe, a device, a huge file or an unreadable one: never loads
            digest = digest_of(raw)
            if approved.get(path.name) != digest:
                continue  # not approved, or changed since approval: never loads
            text = raw.decode("utf-8", errors="replace")
            if scan(text):
                continue  # defense in depth: the scanner runs at load time too
            meta, _ = _front_matter(text[:MAX_SKILL_CHARS])
            triggers = tuple(stem(t.strip().lower()) for t in meta.get("triggers", "").split(",") if t.strip())
            found.append(Skill(meta.get("name", path.stem), meta.get("description", ""), triggers, path, digest))
        return found

    def select(self, goal: str) -> list[Skill]:
        words = {stem(w) for w in WORD.findall(goal.lower())}
        hits = [s for s in self.skills if words & set(s.triggers)]
        return hits[:MAX_SKILLS_PER_TASK]

    def body(self, skill: Skill) -> str | None:
        """The skill text, or None when the file no longer matches its approval or fails the scan."""
        raw = skill.path.read_bytes()
        digest = digest_of(raw)
        if digest != skill.digest or load_approvals(self.approvals_path).get(skill.path.name) != digest:
            return None
        text = raw.decode("utf-8", errors="replace")
        if scan(text):
            return None
        _, body = _front_matter(text)
        return body[:MAX_SKILL_CHARS].strip()


def review(directory: str | Path, filename: str) -> dict[str, object]:
    """What the owner reads before approving: the hash, the scanner findings and the full text."""
    path = _skill_path(directory, filename)
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    return {"file": path.name, "sha256": digest_of(raw), "findings": scan(text), "text": text}


def approve(directory: str | Path, approvals: str | Path, filename: str, expected_sha256: str) -> str:
    """Approve one skill by its exact hash. Refused on a hash mismatch or any scanner finding."""
    path = _skill_path(directory, filename)
    raw = path.read_bytes()
    digest = digest_of(raw)
    if digest != expected_sha256.strip().lower():
        raise SkillError("the hash does not match the file now; review it again")
    findings = scan(raw.decode("utf-8", errors="replace"))
    if findings:
        raise SkillError("not approved: the scanner flagged " + "; ".join(findings))
    data = load_approvals(approvals)
    data[path.name] = digest
    target = Path(approvals)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".approvals-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    os.replace(tmp, target)
    return digest


def _skill_path(directory: str | Path, filename: str) -> Path:
    if not isinstance(filename, str) or not filename.endswith(".md") or "/" in filename or "\\" in filename or filename.startswith("."):
        raise SkillError("give a plain skill file name ending in .md")
    path = Path(directory) / filename
    if not path.is_file():
        raise SkillError("no such skill file")
    return path

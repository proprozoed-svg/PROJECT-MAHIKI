"""Group C: the joined memory work through the server (PR #45, written against 1b182281)."""
from __future__ import annotations

import json
import sqlite3
import time

from common import box, probe
from mahiki.journal import Journal, JournalError


def member(b, name="Ana"):
    uid, key = b.user(name)
    return uid, key, b.login(name, key)


def say(b, token, message, conversation=None):
    body = {"message": message, **({"conversation": conversation} if conversation else {})}
    return b.call("POST", "/chat", body, token=token)


def facts(b, token):
    return [f["text"] for f in b.call("GET", "/memory", token=token)[1]["facts"]]


@probe("C01", "Medium", "'forget #N' or 'no #N' in the chat deletes a fact although no log line could be written")
def c01():
    kept = Journal.append

    def full_disk(self, *args, **kwargs):
        raise JournalError("disk full")

    bad = []
    with box() as b:
        uid, _, token = member(b)
        say(b, token, "remember Bruno is our dog")
        say(b, token, "remember I take insulin")
        Journal.append = full_disk
        try:
            for command in ("forget #1", "no #2"):
                say(b, token, command)
        finally:
            Journal.append = kept
        with b.svc.workspaces.locked(uid) as ws:
            bad += [f"#{n}" for n in (1, 2) if not ws.memory.exists(n)]
    assert not bad, f"deleted with no line in the log: {', '.join(bad)}"


@probe("C02", "Low", "A Wi-Fi password said the everyday way ('my wifi pass is ...') is stored as a fact and kept in the chat")
def c02():
    with box() as b:
        _, _, token = member(b)
        cid = b.call("POST", "/conversations", {}, token=token)[1]["id"]
        say(b, token, "remember my wifi pass is Zebra7Quilt", cid)
        kept = [p.name for p in b.root.rglob("*") if p.is_file() and b"Zebra7Quilt" in p.read_bytes()]
    assert not kept, f"found in {', '.join(sorted(kept))}"


@probe("C03", "Low", "'Forgotten. It is gone from memory' is said while a second copy of the same fact stays in use")
def c03():
    with box() as b:
        _, _, token = member(b)
        for _ in range(2):
            say(b, token, "remember Bruno is our dog")
        words = say(b, token, "forget #1")[1]["text"]
        left = facts(b, token)
    assert not left or "gone" not in words, f"answer {words!r}, still in use: {left}"


@probe("C04", "Low", "One person's damaged or newer memory file gives a bare 500, or stops the others too")
def c04():
    bad = []
    for what in ("newer", "damaged"):
        with box() as b:
            uid, key, token = member(b)
            _, other_key, _ = member(b, "Ben")
            say(b, token, "remember I like tea")
            b.close()
            path = b.root / "users" / uid / "memory.db"
            if what == "damaged":
                path.write_bytes(b"not a database" * 200)
            else:
                db = sqlite3.connect(path)
                db.execute("PRAGMA user_version = 99")
                db.commit()
                db.close()
            devices = b.svc.__dict__["_test_device_keys"]
            b.__init__(b.root)
            b.svc.__dict__["_test_device_keys"] = devices  # the same phones as before the restart
            assert say(b, b.login("Ben", other_key), "hello")[0] == 200, f"{what}: the other person is shut out too"
            status, _ = say(b, b.login("Ana", key), "hello")
            if status == 500:
                bad.append(what)
    assert not bad, f"500 with no reason for a file that is {' and '.join(bad)}; the other person can still chat"


@probe("C05", "High", "A person reads, answers or deletes another person's stored or held facts")
def c05():
    with box() as b:
        _, _, ana = member(b)
        _, _, ben = member(b, "Ben")
        say(b, ana, "remember Bruno is our dog")
        say(b, ana, "remember I take insulin")
        seen = ""
        for n in (1, 2):
            for command in ("yes #{}", "no #{}", "why did you remember #{}", "correct #{} to Bruno is a cat", "that is wrong #{}",
                            "undo #{}", "forget #{}"):
                seen += json.dumps(say(b, ben, command.format(n)))
            seen += json.dumps(b.call("DELETE", f"/memory/{n}", token=ben))
        seen += json.dumps([say(b, ben, "what is waiting"), b.call("GET", "/memory", token=ben)])
        assert "insulin" not in seen and "our dog" not in seen, "Ben was told Ana's fact"
        assert facts(b, ana) == ["Bruno is our dog"], "Ben changed Ana's facts"
        assert "insulin" in say(b, ana, "what is waiting")[1]["text"], "Ben answered Ana's held fact"


@probe("C06", "Medium", "A crafted message, or a fact corrected 2,000 times, holds the server up")
def c06():
    slow = []
    with box() as b:
        uid, _, token = member(b)
        with b.svc.workspaces.locked(uid) as ws:
            entry = ws.memory.write("fact number 0 about tea", "user", "user")
            for n in range(1, 1990):
                entry = ws.memory.correct(entry.id, f"fact number {n} about tea")
        gap = " " * 1900
        for message in (f"why did you remember{gap}that{gap}x", "remember " + "1-" * 495, "remember a" + "\u0301" * 980,
                        "remember " + "\ufdfa" * 990, "correct #1" + " " * 3900, f"undo #{entry.id - 1}",
                        f"correct #{entry.id - 1} to I take insulin", f"yes #{entry.id + 1}", "forget #5"):
            start = time.monotonic()
            say(b, token, message)
            took = time.monotonic() - start
            if took > 2:
                slow.append(f"{message[:30]!r} {took:.1f} s")
    assert not slow, "; ".join(slow)

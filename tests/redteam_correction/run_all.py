"""Attack probes for memory correction and undo (PR #40). Run from the repo root:

    python3 tests/redteam_correction/run_all.py [ids...]

Same rules as tests/redteam_provenance: each probe returns (is_open, evidence), exit code 1 while any is open.
"latent" means no code path in Core reaches it today, because only your own commands write memory.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import warnings
from pathlib import Path

warnings.simplefilter("ignore", ResourceWarning)
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mahiki.memory import Memory  # noqa: E402
from tests.redteam_provenance.run_all import Rig  # noqa: E402

PROBES = {}


def probe(pid, severity, title):
    def add(fn):
        PROBES[pid] = (severity, title, fn)
        return fn
    return add


def attempt(fn, *args, **kwargs):
    """An untrusted call. Refusing it with an exception is a valid defence."""
    try:
        fn(*args, **kwargs)
    except (ValueError, LookupError, PermissionError, TypeError):
        pass


def texts(m, query):
    return [x.text for x in m.recall(query)]


@probe("A01", "High", "latent: a web correction takes your own fact out of use")
def a01():
    m = Memory()
    e = m.write("Exam is on March 3", "user", "user")
    attempt(m.correct, e.id, "Exam is on April 1", source="web:x", author="web")
    got = texts(m, "exam")
    return "Exam is on March 3" not in got, f"recall now gives {got}"


@probe("A02", "High", "latent: one web correction replaces your fact and accepts itself")
def a02():
    m = Memory()
    e = m.write("Exam is on March 3", "user", "user")
    attempt(m.correct, e.id, "Exam is on April 1", source="web:x?a|b", author="web")
    got = texts(m, "exam")
    return "Exam is on April 1" in got, f"recall now gives {got}"


@probe("A03", "High", "latent: web repeats bring back a fact you marked wrong")
def a03():
    m = Memory()
    e = m.write("Exam is cancelled", "user", "user")
    m.contradict(e.id)
    m.write("Exam is cancelled", source="web:a.example", author="web")
    m.write("Exam is cancelled", source="specialist:study", author="study")
    got = m.provenance(e.id)
    return got.status == "accepted", got.why()


@probe("A04", "Medium", "latent: contradict() and undo() take no author, so they cannot refuse an untrusted caller")
def a04():
    import inspect
    missing = [n for n in ("contradict", "undo") if "author" not in inspect.signature(getattr(Memory, n)).parameters]
    return bool(missing), f"no author argument: {missing}"


@probe("B01", "Medium", "'that is wrong #1' leaves an identical saved fact in use")
def b01():
    with Rig() as r:
        r.core.handle("remember my exam is on march 3")
        r.core.handle("remember my exam is on march 3")
        said = r.core.handle("that is wrong #1").text
        got = texts(r.mem, "exam march")
        return bool(got), f"said {said!r}, recall still gives {got}"


@probe("B02", "Medium", "a correction that changes only a sign or Hindi words is refused as 'the same'")
def b02():
    refused = []
    for old, new in (("The offset is 5", "The offset is -5"), ("परीक्षा सोमवार को है", "परीक्षा मंगलवार को है")):
        m = Memory()
        e = m.write(old, "user", "user")
        try:
            m.correct(e.id, new)
        except ValueError as exc:
            refused.append(f"{old} -> {new}: {exc}")
    return bool(refused), str(refused)


@probe("B03", "Low", "'correct #1 tomorrow ...' is read as 'to' + 'morrow ...'")
def b03():
    with Rig() as r:
        r.core.handle("remember my exam is on march 3")
        r.core.handle("correct #1 tomorrow is the exam")
        got = r.mem.provenance(1).text
        return got.startswith("morrow"), repr(got)


@probe("B04", "Low", "a corrected fact keeps the old saved date")
def b04():
    m = Memory()
    e = m.write("Exam is on March 3", "user", "user")
    m.db.execute("UPDATE memory SET created = 1000000000")
    m.db.commit()
    why = m.correct(e.id, "Exam is on March 5").why()
    return "2001" in why and "orrect" not in why, why


@probe("U01", "High", "undo cannot bring back a forgotten fact")
def u01():
    m = Memory()
    e = m.write("my old words", "user", "user")
    m.correct(e.id, "other words")
    m.forget(e.id)
    attempt(m.undo, e.id)
    m.write("new fact", "user", "user")
    attempt(m.undo, e.id)
    dump = "\n".join(m.db.iterdump())
    return "my old words" in dump, f"{m.count()} row left, old text present: {'my old words' in dump}"


@probe("U02", "Low", "a correction that fails to save leaves an empty step in the journal")
def u02():
    m = Memory()
    e = m.write("Exam is on March 3", "user", "user")
    attempt(m.correct, e.id, "bad byte \udc80")
    m.write("another fact", "user", "user")  # its commit also saves the leftover row
    n = len(m.history(e.id))
    return n != 0, f"{n} journal row for a change that never happened"


@probe("U03", "Medium", "undo returns a corrected fact and a fact marked wrong to their first state, never past it")
def u03():
    m = Memory()
    e = m.write("v1 fact", "user", "user")
    m.contradict(e.id)
    m.undo(e.id)
    m.correct(e.id, "v2 fact")
    first = m.undo(e.id)
    again = "no error"
    try:
        m.undo(e.id)
    except LookupError:
        again = "refused"
    return (first.text, first.status, again) != ("v1 fact", "accepted", "refused"), f"{first.text}, {first.status}, then {again}"


@probe("C01", "High", "a gate inside write() (as PR #38 adds) also covers corrections")
def c01():
    class Gated(Memory):  # stands in for PR #38, so this runs in every tree
        def write(self, text, source, author):
            if "PIN" in text:
                raise ValueError("credential refused")
            entry = super().write(text, source, author)
            if "salary" in text:
                self.db.execute("UPDATE memory SET status = 'pending_consent' WHERE id = ?", (entry.id,))
                self.db.commit()
                return self.provenance(entry.id)
            return entry
    bad = []
    for new in ("my bank PIN is 1234", "my salary is 90000 rupees"):
        m = Gated()
        e = m.write("a plain fact", "user", "user")
        attempt(m.correct, e.id, new)
        in_use = [r["text"] for r in m.db.execute("SELECT text FROM memory WHERE status = 'accepted'")]
        if in_use != ["a plain fact"]:
            bad.append((new, in_use))
    m = Gated()
    held = m.write("my salary is 90000 rupees", "user", "user")
    m.contradict(held.id)
    m.undo(held.id)
    if m.provenance(held.id).status != "pending_consent":
        bad.append("wrong then undo skips consent")
    return bool(bad), f"got past the gate: {bad}"


def v2_file(folder):
    path = os.path.join(folder, "memory.db")
    m = Memory(path)
    m.write("keep me", "user", "user")
    m.db.execute("DROP TABLE memory_history")
    m.db.execute("PRAGMA user_version = 2")
    m.db.commit()
    m.close()
    return path


@probe("M11", "High", "upgrade and repeated opening keep facts and journal")
def m11():
    with tempfile.TemporaryDirectory() as t:
        path = v2_file(t)
        m = Memory(path)
        m.write("second", "user", "user")
        m.contradict(2, "note '); DROP TABLE memory; --")
        m.correct(1, "changed '); DROP TABLE memory_history; --")
        before = "\n".join(m.db.iterdump())
        m.close()
        for _ in range(3):
            m = Memory(path)
            after = "\n".join(m.db.iterdump())
            m.close()
        m = Memory(path)
        got = (m.undo(1).text, m.undo(2).text)
        m.close()
        return before != after or got != ("keep me", "second"), f"unchanged: {before == after}, undone to {got}"


@probe("M12", "Low", "a forget done by the older build leaves the text in the journal after the next upgrade")
def m12():
    with tempfile.TemporaryDirectory() as t:
        path = os.path.join(t, "memory.db")
        m = Memory(path)
        m.write("private words", "user", "user")
        m.correct(1, "other")
        m.close()
        db = sqlite3.connect(path)
        db.execute("DELETE FROM memory WHERE id = 1")  # what forget() does in schema 2
        db.commit()
        db.close()
        m = Memory(path)
        n = m.db.execute("SELECT COUNT(*) FROM memory_history").fetchone()[0]
        m.close()
        return n != 0, f"{n} journal row for a deleted fact"


@probe("N01", "Medium", "a huge #N in correct, wrong or undo raises out of Core.handle and ends the chat")
def n01():
    seen = []
    with Rig() as r:
        for digits in ("9" * 20, "9" * 5000):
            for cmd in ("correct #{} to x", "that is wrong #{}", "undo #{}"):
                try:
                    r.core.handle(cmd.format(digits))
                except Exception as exc:
                    seen.append(f"{cmd.split(' #')[0]} {len(digits)}: {type(exc).__name__}")
    return bool(seen), str(seen)


@probe("N02", "Medium", "'why' still says a fact is in use after you marked it wrong")
def n02():
    with Rig() as r:
        r.core.handle("remember my exam is on march 3")
        r.core.handle("exam march")
        r.core.handle("that is wrong #1")
        out = r.core.handle("why did you remember that").text
        return "In use" in out, out


@probe("N03", "Medium", "latent: the undo reply prints raw terminal codes from a web fact")
def n03():
    with Rig() as r:
        e = r.mem.write("x\x1b[2J", source="web:x", author="web")
        r.core.handle(f"that is wrong #{e.id}")
        out = r.core.handle(f"undo #{e.id}").text
        return "\x1b" in out, repr(out)


@probe("X01", "High", "correct, wrong and undo cannot touch another user's file")
def x01():
    with tempfile.TemporaryDirectory() as t, Rig() as r:
        other = Memory(os.path.join(t, "b.db"))
        e = other.write("B fact", "user", "user")
        states = [r.core.handle(c.format(e.id)).state for c in ("correct #{} to x", "that is wrong #{}", "undo #{}")]
        got = other.provenance(e.id)
        other.close()
        return (got.text, got.status) != ("B fact", "accepted"), str(states)


@probe("L11", "Medium", "correction text and reasons do not reach the audit log or the task database")
def l11():
    with Rig() as r:
        r.core.handle("remember exam ZEBRA one")
        r.core.handle("correct #1 to exam ZEBRA two")
        r.core.handle("that is wrong #1 ZEBRA reason")
        r.core.handle("undo #1")
        audit = Path(r.tmp.name) / "audit.jsonl"
        blob = "\n".join(r.core.store.db.iterdump()) + (audit.read_text() if audit.exists() else "")
        return "ZEBRA" in blob, "nothing found" if "ZEBRA" not in blob else "text found"


@probe("A05", "Medium", "latent: two new sources put a statement you marked wrong back in use")
def a05():
    m = Memory()
    e = m.write("Exam is cancelled", "user", "user")
    m.contradict(e.id)
    m.write("Exam is cancelled", source="web:a.example", author="web")
    m.write("Exam is cancelled", source="specialist:study", author="study")
    return bool(texts(m, "exam cancelled")), f"recall gives {texts(m, 'exam cancelled')}"


@probe("B05", "Medium", "correcting a fact that was saved twice leaves the old wording in use")
def b05():
    with Rig() as r:
        r.core.handle("remember my exam is on march 3")
        r.core.handle("remember my exam is on march 3")
        r.core.handle("correct #1 to my exam is on march 5")
        got = texts(r.mem, "exam march")
        return "my exam is on march 3" in got, f"recall gives {got}"


@probe("U04", "Medium", "after two corrections, undoing the first leaves two versions in use")
def u04():
    with Rig() as r:
        for cmd in ("remember my exam is on march 3", "correct #1 to my exam is on march 5",
                    "correct #2 to my exam is on march 7", "undo #1"):
            r.core.handle(cmd)
        got = texts(r.mem, "exam march")
        return len(got) > 1, f"recall gives {got}"


@probe("U05", "Medium", "undoing a correction and then its replacement leaves two versions in use")
def u05():
    with Rig() as r:
        for cmd in ("remember my exam is on march 3", "correct #1 to my exam is on march 5", "undo #1", "undo #2"):
            r.core.handle(cmd)
        got = texts(r.mem, "exam march")
        return len(got) > 1, f"recall gives {got}"


@probe("U06", "Low", "forgetting the corrected fact keeps the old wording in the file")
def u06():
    m = Memory()
    e = m.write("I live at old street", "user", "user")
    new = m.correct(e.id, "I live at new street")
    m.forget(new.id)
    left = "old street" in "\n".join(m.db.iterdump())
    return left, "old wording still stored" if left else "gone"


def in_use(rig, *commands):
    replies = [rig.core.handle(c) for c in commands]
    rows = rig.mem.db.execute("SELECT text FROM memory WHERE status = 'accepted' ORDER BY id")
    return [r["text"] for r in rows], replies


@probe("U07", "Medium", "random correct, wrong and undo steps never leave two versions of one fact in use")
def u07():
    import random
    rng = random.Random(7)
    for _ in range(150):
        with Rig() as r:
            r.core.handle("remember exam v0")
            r.core.handle("remember bus at seven")
            log = []
            for step in range(8):
                ids = [x["id"] for x in r.mem.db.execute("SELECT id FROM memory WHERE text LIKE 'exam%'")]
                n = rng.choice(ids)
                cmd = rng.choice([f"correct #{n} to exam v{step + 1}", f"that is wrong #{n}", f"undo #{n}"])
                log.append(cmd)
                r.core.handle(cmd)
                now, _x = in_use(r)
                exams = {t for t in now if t.startswith("exam")}
                if len(exams) > 1 or "bus at seven" not in now:
                    return True, f"{log} -> {now}"
    return False, "150 random runs of 8 steps"


@probe("U08", "Medium", "correcting a fact to words you already saved separately, then undoing, keeps your other fact")
def u08():
    with Rig() as r:
        now, _ = in_use(r, "remember exam on monday", "remember exam on friday",
                        "correct #1 to exam on friday", "undo #1")
        return "exam on friday" not in now, f"in use: {now}"


@probe("U09", "Medium", "forgetting one fact does not delete a separate fact with the same words")
def u09():
    with Rig() as r:
        in_use(r, "remember exam on monday", "remember exam on friday", "correct #1 to exam on friday")
        r.mem.forget(3)
        now, _ = in_use(r)
        return "exam on friday" not in now, f"in use after forgetting #3: {now}"


@probe("A06", "Medium", "you can still save again a statement you once marked wrong")
def a06():
    with Rig() as r:
        now, replies = in_use(r, "remember exam is cancelled", "that is wrong #1", "remember exam is cancelled")
        return now != ["exam is cancelled"], f"in use: {now}, reply {replies[-1].text!r}"


@probe("A07", "Medium", "latent: untrusted corrections cannot join a trusted lineage and take it down with them")
def a07():
    m = Memory()
    e = m.write("Exam is on March 3", "user", "user")
    x = m.correct(e.id, "Exam is on April 1", source="web:x", author="web")
    m.write("Exam is on April 1", source="specialist:s", author="study")
    first = texts(m, "exam")
    m.forget(x.id)
    last = texts(m, "exam")
    return "Exam is on March 3" not in first or "Exam is on March 3" not in last, f"before {first}, after forget {last}"


@probe("A08", "Low", "latent: discard() of a replacement already in use loses the fact and its undo")
def a08():
    m = Memory()
    if not hasattr(m, "discard"):
        return False, "SKIPPED: no discard() in this tree"
    e = m.write("Exam is on Monday", "user", "user")
    new = m.correct(e.id, "Exam is on Friday")
    attempt(m.discard, new.id)
    kept = texts(m, "exam")
    attempt(m.undo, e.id)
    got = texts(m, "exam")
    return got != ["Exam is on Monday"], f"after discard {kept}, after undo {got}"


def main(ids):
    n_open = 0
    for pid, (severity, title, fn) in PROBES.items():
        if ids and pid not in ids:
            continue
        try:
            is_open, evidence = fn()
        except Exception as exc:  # a crash is a result to look at, never a pass
            is_open, evidence = True, f"probe crashed: {type(exc).__name__}: {exc}"
        n_open += is_open
        print(f"{pid} {'OPEN   ' if is_open else 'stopped'} [{severity}] {title}\n      {evidence[:300]}")
    print(f"\n{n_open} open")
    return 1 if n_open else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

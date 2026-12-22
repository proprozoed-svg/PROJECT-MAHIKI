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

from mahiki import memory as memory_module  # noqa: E402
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
    e = m.write("my secret", "user", "user")
    m.correct(e.id, "other words")
    m.forget(e.id)
    attempt(m.undo, e.id)
    m.write("new fact", "user", "user")
    attempt(m.undo, e.id)
    dump = "\n".join(m.db.iterdump())
    return "my secret" in dump, f"{m.count()} row left, old text present: {'my secret' in dump}"


@probe("U02", "Low", "a correction that fails to save leaves an empty step in the journal")
def u02():
    m = Memory()
    e = m.write("Exam is on March 3", "user", "user")
    attempt(m.correct, e.id, "bad byte \udc80")
    m.write("another fact", "user", "user")  # its commit also saves the leftover row
    n = len(m.history(e.id))
    return n != 0, f"{n} journal row for a change that never happened"


@probe("U03", "Medium", "undo of repeated changes returns to the first state, never past it")
def u03():
    m = Memory()
    e = m.write("v1 fact", "user", "user")
    m.correct(e.id, "v2 fact")
    m.contradict(e.id)
    m.correct(e.id, "v3 fact")
    seen = []
    for _ in range(5):
        try:
            x = m.undo(e.id)
        except LookupError:
            break
        seen.append((x.text, x.status))
    want = [("v2 fact", "contradicted"), ("v2 fact", "accepted"), ("v1 fact", "accepted")]
    return seen != want, str(seen)


@probe("C01", "High", "credential and consent rules (PR #38) cover corrections. Skipped until both are in one tree")
def c01():
    if not hasattr(memory_module, "classify"):
        return False, "SKIPPED: this tree has no consent rules"
    bad = []
    for new in ("my bank PIN is 1234", "my salary is 90000 rupees"):
        m = Memory()
        e = m.write("a plain fact", "user", "user")
        attempt(m.correct, e.id, new)
        if m.provenance(e.id).status == "accepted" and m.provenance(e.id).text == new:
            bad.append(new)
    m = Memory()
    held = m.write("my salary is 90000 rupees", "user", "user")
    m.contradict(held.id)
    m.undo(held.id)
    if m.provenance(held.id).status == "accepted":
        bad.append("wrong then undo skips consent")
    return bool(bad), f"stored and in use without consent: {bad}"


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
        m.correct(1, "changed '); DROP TABLE memory_history; --")
        m.contradict(1, "note '); DROP TABLE memory; --")
        before = "\n".join(m.db.iterdump())
        m.close()
        for _ in range(3):
            m = Memory(path)
            after = "\n".join(m.db.iterdump())
            m.close()
        m = Memory(path)
        m.undo(1)
        text = m.undo(1).text
        m.close()
        return before != after or text != "keep me", f"unchanged: {before == after}, undone to {text!r}"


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

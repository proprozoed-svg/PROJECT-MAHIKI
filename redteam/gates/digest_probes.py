"""Attacks on the family daily digest (PR #43). Run: python3 digest_probes.py <checkout> [ids]

Offline: a fake sender, no network. Uses the real NotifyService, BackgroundStore and ApprovalQueue.
"""
import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from common import main, probe

sys.path.insert(0, os.path.abspath(sys.argv[1]))
from mahiki.approvals import ApprovalQueue  # noqa: E402
from mahiki.background import BackgroundStore, validate_new_task  # noqa: E402
from mahiki.notify import FakeNotifier, NotifyConfig, Transient  # noqa: E402
from mahiki.notify_store import Contact, NotifyService  # noqa: E402

A, B = "a" * 32, "b" * 32
PA, PB, NEW = "+919812345678", "+919811111111", "+919822222222"
NOON = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp()


class Rig:
    def __init__(self, fake=None):
        self.root = Path(tempfile.mkdtemp())
        self.now = NOON
        clock = lambda: self.now  # noqa: E731
        self.bg = BackgroundStore(self.root / "bg.db", clock=clock)
        self.fake = fake or FakeNotifier()
        self.queues = {}
        self.n = NotifyService(self.root, self.bg, clock=clock, approvals_for=self.q,
                               config=NotifyConfig(enabled=True, adapters={"android_sms": self.fake}))
        for who, phone in ((A, PA), (B, PB)):
            self.contact(who, phone)

    def q(self, who):
        return self.queues.setdefault(who, ApprovalQueue(clock=lambda: self.now))

    def contact(self, who, phone, **kw):
        self.n.contacts.set(who, Contact(phone=phone, enabled=True, digest=True, digest_hour=0, **kw))

    def task(self, who, goal):
        t = self.bg.create(who, validate_new_task({"goal": goal, "grants": ["fs.write"], "steps": [
            {"tool": "fs.write", "args": {"path": "a.txt", "content": "x"}}]}))
        self.bg.finish(t, "done", "ok")

    def answer(self, who, yes=True):
        for r in self.q(who).pending():
            self.q(who).decide(r.id, yes)

    def texts(self, who):
        return " ".join(r.action for r in self.q(who).pending())


@probe("D01", "High", "nothing is sent without the recipient's own yes")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.task(B, "bravo")
    r.n.flush()
    r.answer(B)  # B says yes to B's own list only
    for _ in range(3):
        r.n.flush()
    to = [t for t, _x in r.fake.sent]
    return f"sent to {to}" if to != [PB] else ""


@probe("D02", "High", "a digest holds only that person's tasks")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.task(B, "bravo")
    r.n.flush()
    return "mixed" if "bravo" in r.texts(A) or "alpha" in r.texts(B) or "alpha" not in r.texts(A) else ""


@probe("D03", "High", "a no is final")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.n.flush()
    asked = 0
    for _ in range(20):
        if not r.q(A).pending():
            break
        asked += 1
        r.answer(A, False)
        r.now += 30
        r.n.flush()
    r.answer(A, True)
    r.n.flush()
    return f"asked {asked} times in 10 minutes after each no, and one later yes sent it" if asked > 1 else ""


@probe("D04", "High", "one yes sends once, with repeated and parallel passes")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.n.flush()
    r.answer(A)
    ts = [threading.Thread(target=r.n.flush) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    r.now += 3600
    r.n.flush()
    n = len(r.fake.sent)
    return f"sent {n} times" if n != 1 else ""


@probe("D05", "Medium", "one yes sends once when the provider accepts but the reply times out")
def _():
    class Late(FakeNotifier):
        def send(self, to, text, lang="en"):
            self.sent.append((to, text))
            if len(self.sent) < 4:
                raise Transient("gateway or network unreachable")
            return "id"
    r = Rig(Late())
    r.task(A, "alpha")
    r.n.flush()
    r.answer(A)
    for _ in range(8):
        r.n.flush()
        r.now += 1200
    n = len(r.fake.sent)
    return f"the person gets {n} copies for one yes" if n > 1 else ""


@probe("D06", "Medium", "an approved digest does not go to a number the person has since changed")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.n.flush()
    r.answer(A)
    r.contact(A, NEW)
    r.n.flush()
    return "sent to the old number" if any(t == PA for t, _x in r.fake.sent) else ""


SECRETS = {"password is": ("my wifi password is hunter2", "hunter2"), "db_password": ("set db_password=hunter2", "hunter2"),
           "access_token": ("use access_token abc123", "abc123"), "PIN is": ("card PIN is 4321", "4321"),
           "mpin": ("mpin 4321", "4321"), "passcode": ("door passcode 4321", "4321"),
           "zero width": ("pass\u200bword hunter2", "hunter2"), "plain": ("password: hunter2", "hunter2")}


@probe("D07", "Medium", "secrets in a task name do not reach the message")
def _():
    leaks = []
    for name, (goal, secret) in SECRETS.items():
        r = Rig()
        r.task(A, goal)
        r.n.flush()
        r.answer(A)
        r.n.flush()
        if any(secret in x for _t, x in r.fake.sent):
            leaks.append(name)
    return f"sent in the message: {leaks}" if leaks else ""


@probe("D08", "Medium", "one person's broken settings file does not stop everyone's alerts")
def _():
    r = Rig()
    r.n.enqueue(B, "k1", "task_summary", "hello")
    (r.root / "users" / A / "notify_contact.json").write_text("{broken")
    try:
        r.n.flush()
    except Exception as exc:
        return f"pass aborted with {type(exc).__name__}, B's alert sent: {bool(r.fake.sent)}"
    return "" if r.fake.sent else "B's alert was not sent"


@probe("D09", "Medium", "a key reset cancels a yes that was not used yet")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.n.flush()
    r.answer(A)
    r.q(A).revoke_all()
    r.n.flush()
    return "sent after revoke" if r.fake.sent else ""


@probe("D10", "Medium", "after 72 hours an old yes sends nothing")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.n.flush()
    r.answer(A)
    r.now += 73 * 3600
    r.n.flush()
    return "sent after expiry" if r.fake.sent else ""


@probe("D11", "Low", "message text is removed from the database after sending")
def _():
    r = Rig()
    r.task(A, "alphasecretgoal")
    r.n.flush()
    r.answer(A)
    r.n.flush()
    r.n.db.commit()
    blob = b"".join(p.read_bytes() for p in (r.root / "notify").glob("**/*") if p.is_file())
    return "text still in the notify folder" if b"alphasecretgoal" in blob else ""


@probe("D12", "Medium", "turning the digest off after a yes stops it")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.n.flush()
    r.answer(A)
    r.n.contacts.set(A, Contact(phone=PA, enabled=True, digest=False))
    r.n.flush()
    return "sent" if r.fake.sent else ""


# --- round 2: attacks on the fixes in 9c995748 ---

MORE = {"camelCase": ("set dbPassword=hunter2", "hunter2"), "numbered": ("password1 hunter2", "hunter2"),
        "joined": ("mypassword hunter2", "hunter2"), "plural": ("my pins 4321", "4321"),
        "full width": ("my \uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44 hunter2", "hunter2"),
        "variation selector": ("pass\ufe0fword hunter2", "hunter2"), "lookalike": ("p\u0430ssword hunter2", "hunter2"),
        "Hindi": ("वाईफाई पासवर्ड hunter2", "hunter2"), "Hindi PIN": ("पिन 4321", "4321"),
        "URL login": ("open http://ravi:hunter2@nas", "hunter2")}


def leaks(cases, digest):
    out = []
    for name, (goal, secret) in cases.items():
        r = Rig()
        if digest:
            r.task(A, goal)
            r.n.flush()
            r.answer(A)
        else:
            r.n.contacts.set(A, Contact(phone=PA, enabled=True))
            r.bg.on_finish = r.n.on_task_finished
            r.task(A, goal)
            view = r.bg.list(A)[0]
            r.n.on_task_finished(A, view["id"])
        r.n.flush()
        if not r.fake.sent:
            out.append(name + " (nothing sent)")
        elif any(secret in x for _t, x in r.fake.sent):
            out.append(name)
    return out


@probe("E01", "Medium", "the first secret wordings do not leak in the plain task alert")
def _():
    bad = leaks(SECRETS, False)
    return f"sent with no approval: {bad}" if bad else ""


@probe("E02", "Medium", "other spellings of a credential word do not leak in the plain task alert")
def _():
    bad = leaks(MORE, False)
    return f"sent with no approval: {bad}" if bad else ""


@probe("E03", "Medium", "other spellings of a credential word do not leak in the digest")
def _():
    bad = leaks(MORE, True)
    return f"sent: {bad}" if bad else ""


@probe("E04", "Low", "a no still counts when alerts are paused before the next pass")
def _():
    r = Rig()
    r.task(A, "alpha")
    r.n.flush()
    r.answer(A, False)
    r.n.contacts.set(A, Contact(phone=PA, enabled=False, digest=True))
    r.n.flush()
    r.contact(A, PA)
    for _ in range(3):
        r.n.flush()
    return "asked again or sent" if r.q(A).pending() or r.fake.sent else ""


@probe("E05", "Low", "ordinary task names stay readable")
def _():
    r = Rig()
    r.task(A, "Print the school form for class 11")
    r.n.flush()
    return "" if "Print the school form for class 11" in r.texts(A) else "hidden"


# --- round 3: attacks on the fixes in fb7d40ee ---

ODD = {"capital lookalikes": ("\u0420\u0410SSWORD hunter2", "hunter2"), "filler": ("pass\u3164word hunter2", "hunter2"),
       "joined secret": ("clientsecret=hunter2", "hunter2"), "joined token": ("accesstoken hunter2", "hunter2"),
       "pass word": ("pass word is hunter2", "hunter2"), "wifi pass": ("wifi pass hunter2", "hunter2"),
       "passkey": ("passkey hunter2", "hunter2")}


@probe("H01", "Low", "rarer wordings do not leak in the plain task alert")
def _():
    bad = leaks(ODD, False)
    return f"sent with no approval: {bad}" if bad else ""


if __name__ == "__main__":
    sys.exit(main(__file__))

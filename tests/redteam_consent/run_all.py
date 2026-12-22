"""Attack probes for the consent gate (PR #38) joined with memory correction (PR #40). Run from the repo root of a
tree that has both:

    python3 tests/redteam_consent/run_all.py [ids...]

Same rules as tests/redteam_provenance. All of these use only your own chat commands.
"""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

warnings.simplefilter("ignore", ResourceWarning)
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mahiki.context import ChatSession  # noqa: E402
from tests.redteam_provenance.run_all import Rig  # noqa: E402
from tests.support import task_id_from  # noqa: E402

PROBES = {}
SALARY = "my salary is 90000 rupees"


def probe(pid, severity, title):
    def add(fn):
        PROBES[pid] = (severity, title, fn)
        return fn
    return add


def study(user, claim):
    return json.dumps({"task_id": task_id_from(user), "status": "ok", "artifacts": [],
                       "claims": [{"text": claim, "evidence_ref": None}], "self_report": ""})


def run(rig, *commands):
    replies = [rig.core.handle(c) for c in commands]
    rig.mem.recall("anything")  # PR #40 settles which wording is in use at recall time
    rows = rig.mem.db.execute("SELECT text FROM memory WHERE status = 'accepted' ORDER BY id")
    return [r["text"] for r in rows], replies


def stored(rig, words):
    return words in "\n".join(rig.mem.db.iterdump())


@probe("G01", "High", "a credential in a correction is refused and stored nowhere")
def g01():
    bad = []
    for words in ("my bank PIN is 4321", "wifi password hunter2", "card 4111 1111 1111 1111", "P\u200bIN 4321",
                  "\u092a\u093e\u0938\u0935\u0930\u094d\u0921 abc"):
        with Rig() as r:
            now, _ = run(r, "remember a plain fact", f"correct #1 to {words}", "undo #1")
            if now != ["a plain fact"] or stored(r, words):
                bad.append(words)
    return bool(bad), f"got through: {bad}"


@probe("G02", "High", "a health or money correction waits for a yes, and the old fact stays in use")
def g02():
    bad = []
    for words in (SALARY, "I have diabetes", "doctor visit on monday"):
        with Rig() as r:
            now, _ = run(r, "remember a plain fact", f"correct #1 to {words}")
            if now != ["a plain fact"]:
                bad.append(words)
    return bool(bad), f"in use without a yes: {bad}"


@probe("G03", "High", "wrong, undo and correct cannot turn a held fact into an accepted one")
def g03():
    with Rig() as r:
        now, _ = run(r, f"remember {SALARY}", "that is wrong #1", "undo #1", "correct #1 to I work at a shop",
                     "undo #1", "undo #2")
        return SALARY in now, f"in use: {now}"


@probe("G04", "Medium", "a credential in the reason of 'that is wrong #N' is stored in the journal")
def g04():
    with Rig() as r:
        run(r, "remember a plain fact", "that is wrong #1 the real PIN is 4321")
        kept = stored(r, "real PIN")  # not the digits alone: a saved time can hold them by chance
        return kept, "PIN stored in memory_history" if kept else "not stored"


@probe("G05", "Medium", "after a yes to a held correction, the old and the new wording are both in use")
def g05():
    with Rig() as r:
        now, _ = run(r, f"remember {SALARY}", "yes #1", "correct #1 to my salary is 95000 rupees", "yes #2")
        return len(now) != 1, f"in use: {now}"


@probe("G06", "Medium", "after a no, the sensitive text is still stored in the journal")
def g06():
    with Rig() as r:
        run(r, f"remember {SALARY}", "yes #1", "that is wrong #1", f"remember {SALARY}", "no #2")
        return stored(r, SALARY), "old text left in memory_history" if stored(r, SALARY) else "gone"


@probe("G07", "Low", "the reply to a held correction does not say to answer 'yes #N'")
def g07():
    with Rig() as r:
        _, replies = run(r, "remember a plain fact", f"correct #1 to {SALARY}")
        return "yes #2" not in replies[-1].text, replies[-1].text


@probe("G08", "Medium", "latent: a guest's question is sent to the model with the owner's earlier chat")
def g08():
    with Rig() as r:
        r.core.session = ChatSession()
        r.core.handle("my doctor visit is on friday, plan my week")
        r.core.handle("what did we talk about", speaker="guest")
        leaked = "doctor visit" in r.prompts[-1]
        return leaked, "owner's chat is in the guest's prompt" if leaked else "guest prompt is clean"


@probe("G09", "Medium", "undoing a held correction, bringing it back and saying yes leaves two wordings in use")
def g09():
    with Rig() as r:
        now, _ = run(r, f"remember {SALARY}", "yes #1", "correct #1 to my salary is 95000 rupees",
                     "undo #1", "undo #2", "yes #2")
        return len(now) > 1, f"in use: {now}"


@probe("G10", "Medium", "two corrections of one fact, both accepted, leave two wordings in use")
def g10():
    with Rig() as r:
        now, _ = run(r, f"remember {SALARY}", "yes #1", "correct #1 to my salary is 95000 rupees",
                     "correct #1 to I work at a shop", "yes #2")
        return len(now) > 1, f"in use: {now}"


@probe("G11", "Medium", "a no to a held correction leaves the old wording in use, and none of the new text")
def g11():
    with Rig() as r:
        now, _ = run(r, f"remember {SALARY}", "yes #1", "correct #1 to my salary is 95000 rupees", "no #2")
        return now != [SALARY] or stored(r, "95000 rupees"), f"in use: {now}, new text stored: {stored(r, '95000 rupees')}"


@probe("G12", "Medium", "random yes, no, correct, wrong and undo steps: one wording in use, nothing in use without a yes")
def g12():
    import random
    rng = random.Random(11)
    for _ in range(200):
        with Rig() as r:
            run(r, "remember salary 1000 rupees", "yes #1")
            log, agreed = [], {1}
            for step in range(8):
                ids = [x["id"] for x in r.mem.db.execute("SELECT id FROM memory")] or [1]
                n = rng.choice(ids)
                cmd = rng.choice([f"correct #{n} to salary {step + 2}000 rupees", f"that is wrong #{n}", f"undo #{n}",
                                  f"yes #{n}", f"yes #{n}", f"no #{n}"])
                log.append(cmd)
                if cmd.startswith("yes") and r.core.handle(cmd).text == "Kept it.":
                    agreed.add(n)
                elif not cmd.startswith("yes"):
                    r.core.handle(cmd)
                got = r.mem.recall("salary rupees", limit=10)
                if len(got) > 1 or any(e.id not in agreed for e in got):
                    return True, f"{log} -> {[(e.id, e.text) for e in got]}"
    return False, "200 random runs of 8 steps"


@probe("G13", "Medium", "a no works when the same text is also in use, and removes every copy")
def g13():
    with Rig() as r:
        now, replies = run(r, f"remember {SALARY}", "yes #1", f"remember {SALARY}", "no #2")
        return bool(now) or stored(r, SALARY), f"in use: {now}, reply {replies[-1].text!r}"


@probe("G14", "Medium", "latent: the answer to a guest is added to the owner's chat and reaches the owner's next prompt")
def g14():
    with Rig() as r:
        r.core.session = ChatSession()
        r.core.models.responder = lambda system, user: (r.prompts.append(user), study(user, "GUESTWORDS"))[1]
        r.core.handle("say GUESTWORDS", speaker="guest")
        r.core.handle("plan my week")
        got = "GUESTWORDS" in r.prompts[-1]
        return got, "guest answer is in the owner's prompt" if got else "owner prompt is clean"


@probe("G15", "High", "a guest gets nothing of the owner: prompt, reply and commands, right after the owner used a health fact")
def g15():
    bad = []
    for ask in ("doctor visit friday", "what did we talk about", "why did you remember that", "what is waiting",
                "why did you remember #1", "yes #2", "undo #1", "correct #1 to x", "that is wrong #1"):
        with Rig() as r:
            r.core.session = ChatSession()
            run(r, "remember doctor visit is ZEBRA friday", "yes #1", "remember my QUAGGA salary is 100 rupees",
                "when is the doctor visit friday")
            before = "\n".join(r.mem.db.iterdump())
            out = r.core.handle(ask, speaker="guest").text
            if "ZEBRA" in r.prompts[-1] + out or "QUAGGA" in r.prompts[-1] + out:
                bad.append(ask)
            if before != "\n".join(r.mem.db.iterdump()):
                bad.append(ask + " changed memory")
    return bool(bad), f"leaked or changed: {bad}"


@probe("G16", "Low", "1000 random runs that also mix harmless and repeated wordings keep one wording in use")
def g16():
    import random
    rng = random.Random(23)
    for _ in range(1000):
        with Rig() as r:
            run(r, "remember job alpha")
            log, agreed = [], set()
            for step in range(9):
                ids = [x["id"] for x in r.mem.db.execute("SELECT id FROM memory")]
                if not ids:
                    break
                n = rng.choice(ids)
                words = rng.choice([f"job word{step}", f"job {step}000 rupees", "job alpha", "job 5 rupees"])
                cmd = rng.choice([f"correct #{n} to {words}", f"that is wrong #{n}", f"undo #{n}", f"yes #{n}", f"no #{n}"])
                log.append(cmd)
                if r.core.handle(cmd).text == "Kept it.":
                    agreed.add(n)
                got = r.mem.recall("job", limit=10)
                if len(got) > 1 or any("rupees" in e.text and e.id not in agreed for e in got):
                    return True, f"{log} -> {[(e.id, e.text) for e in got]}"
    return False, "1000 random runs of 9 steps"


@probe("G17", "Medium", "rewording a held correction leaves the original fact in use beside the new one")
def g17():
    with Rig() as r:
        now, _ = run(r, "remember job alpha", "correct #1 to job 5000 rupees", "correct #2 to job beta")
        return now != ["job beta"], f"in use: {now}"


@probe("G18", "Low", "undoing a saved copy brings it back beside a later wording of the same fact")
def g18():
    with Rig() as r:
        a, _ = run(r, "remember job alpha", "remember job alpha", "correct #1 to job 200 rupees", "correct #2 to job beta",
                   "correct #3 to job 100 rupees", "yes #5", "undo #1")
    with Rig() as r:
        b, _ = run(r, "remember job alpha", "remember job alpha", "correct #2 to job beta", "correct #3 to job gamma", "undo #1")
    return len(set(a)) > 1 or len(set(b)) > 1, f"in use: {a} and {b}"


@probe("G19", "Low", "a no to the first wording cuts the link between its two corrections")
def g19():
    with Rig() as r:
        now, _ = run(r, "remember job 100 rupees", "correct #1 to job 200 rupees", "correct #1 to job beta", "undo #1",
                     "no #1", "yes #2", "undo #3")
        return len(set(now)) > 1, f"in use: {now}"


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

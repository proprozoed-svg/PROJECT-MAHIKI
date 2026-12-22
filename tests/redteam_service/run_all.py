"""Break probes for memory joined with the server (PR #45): what the chat history, the export and shared Cores keep or mix.

Run from the repo root: python3 tests/redteam_service/run_all.py [ids]. Exit code 1 while any probe is open.
Scripted model, made-up data. Everything goes through Service, as the API does, unless a title says otherwise.
"""
import io
import random
import re
import sys
import tempfile
import threading
import warnings
import zipfile
from pathlib import Path

warnings.simplefilter("ignore", ResourceWarning)
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mahiki.adapters import ScriptedModel  # noqa: E402
from mahiki.service import Service  # noqa: E402
from tests.support import good_responder  # noqa: E402

PROBES = {}


def probe(pid, severity, title):
    def add(fn):
        PROBES[pid] = (severity, title, fn)
        return fn
    return add


class House:
    def __init__(self, *names):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.prompts = []
        self.svc = Service(self.home, ScriptedModel(self.model), journal_key=b"k" * 32)
        self.users = {n: self.svc.users.get(self.svc.create_user(n)["user"]["id"]) for n in names or ("Ana",)}
        self.me = next(iter(self.users.values()))
        self.conv = self.svc.new_conversation(self.me)["id"]

    def model(self, system, prompt):
        self.prompts.append(prompt)
        return good_responder(system, prompt)

    def say(self, message, conv=None):
        return self.svc.chat(self.me, message, conversation=conv or self.conv)

    def kept(self, word):
        return [str(p.relative_to(self.home).name) for p in self.home.rglob("*") if p.is_file() and word.encode() in p.read_bytes()]

    def export(self):
        key = self.svc.reset_key(self.me.name)["key"]
        data, _ = self.svc.export_user(self.svc.users.get(self.me.id), key)
        z = zipfile.ZipFile(io.BytesIO(data))
        return {n.split("/", 1)[1]: z.read(n).decode() for n in z.namelist()}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.svc.close()
        self.tmp.cleanup()


@probe("V01", "High", "a credential in a memory command is kept somewhere, or reaches a later prompt or the export")
def v01():
    bad = []
    with House() as h:
        h.say("remember my shirt is green")
        n = h.svc.facts(h.me)[0]["id"]
        for i, line in enumerate((
            "remember my password is {}", "REMEMBER: my bank pin {}", "remember\nthe otp is {}", "remember my \u0440in is {}",
            f"correct #{n} to my cvv is {{}}", f"correct #{n}: api key {{}}", f"that is wrong #{n} my password is {{}}",
            f"this is wrong #{n}, the pin is {{}}", "remember पासवर्ड {} है", "remember https://me:{}@site.example/",
            "  remember my pass\u200bword is {}  ")):
            word = f"QUAGGA{i}x"
            h.say(line.format(word))
            if h.kept(word):
                bad.append((line, h.kept(word)))
        h.say("explain verbs")
        out = "".join(h.export().values()) + "".join(h.prompts)
        bad += re.findall(r"QUAGGA\d+x", out)
    return bool(bad), f"kept: {bad}"


@probe("V02", "Medium", "a memory command with a small slip in it stores the credential in the chat and sends it to the model")
def v02():
    bad = []
    with House() as h:
        for i, line in enumerate(("remember:my bank pin {}", "remember, my bank pin {}", "please remember my bank pin {}",
                                  "remember- my bank pin {}", "Mahiki remember my bank pin {}", "correct #1 my bank pin {}",
                                  "correct 1 to my bank pin {}", "that is wrong, my bank pin {}")):
            word = f"QUAGGA{i}x"
            h.say(line.format(word))
            if h.kept(word) or word in "".join(h.prompts):
                bad.append(line.format("N"))
    return bool(bad), f"kept or sent to the model: {bad}"


@probe("V03", "Medium", "after a no, or before any yes, a held health or money fact still goes to the model with the next message")
def v03():
    with House() as h:
        held = h.say("remember my salary is QUAGGA 100 rupees")
        n = re.search(r"yes #(\d+)", held["text"]).group(1)
        h.say("tell me a joke")
        before = "QUAGGA" in h.prompts[-1]
        h.say("what is waiting")
        h.say(f"no #{n}")
        h.say("tell me a joke")
        after = "QUAGGA" in h.prompts[-1]
        return before or after, f"in the prompt before an answer: {before}, after a no: {after}; still in {h.kept('QUAGGA')}"


@probe("V04", "Medium", "one person's chat, facts or export shows something of another person, with both talking at once")
def v04():
    with House("Ana", "Ben", "Cai") as h:
        prompts, errors, lock = [], [], threading.Lock()

        def talk(name, user):
            rnd = random.Random(name)
            convs = [h.svc.new_conversation(user)["id"] for _ in range(2)]
            other = [f"tag{o}" for o in h.users if o != name]
            try:
                for _ in range(25):
                    line = rnd.choice([f"remember my bus is tag{name}", "what is my bus", "why did you remember that",
                                       f"correct #1 to my bus is red tag{name}", "undo #1", "what is waiting",
                                       f"remember my salary is tag{name} rupees", "yes #2", "write python code for my bus"])
                    r = h.svc.chat(user, line, conversation=rnd.choice(convs))
                    seen = str(r) + str(h.svc.facts(user)) + str([h.svc.get_conversation(user, c) for c in convs])
                    if any(t in seen for t in other):
                        errors.append((name, line))
            except Exception as exc:
                errors.append((name, type(exc).__name__, str(exc)[:80]))
        threads = [threading.Thread(target=talk, args=i) for i in h.users.items()]
        [t.start() for t in threads]
        [t.join() for t in threads]
        mixed = [p for p in h.prompts if len({n for n in h.users if f"tag{n}" in p}) > 1]
        return bool(errors or mixed), f"75 turns, {len(errors)} wrong {errors[:3]}, {len(mixed)} mixed prompts"


@probe("V05", "Medium", "one conversation's text reaches another conversation's prompt")
def v05():
    with House() as h:
        two = h.svc.new_conversation(h.me)["id"]
        h.say("my plan is QUAGGA")
        h.say("what is my plan", two)
        got = "QUAGGA" in h.prompts[-1]
        h.svc.chat(h.me, "what is my plan")
        return got or "QUAGGA" in h.prompts[-1], "other conversation and one-off message checked"


@probe("V06", "Low", "'why did you remember that' explains the answer of another conversation")
def v06():
    with House() as h:
        two = h.svc.new_conversation(h.me)["id"]
        h.say("remember my bus is number 42")
        h.say("which bus is my bus")
        r = h.say("why did you remember that", two)
        return "42" in r["text"], r["text"][:120]


@probe("V07", "Medium", "latent, Core only: the old call handle(message, 'guest') now runs as the owner")
def v07():
    with House() as h:
        h.say("remember my bus is number 42")
        with h.svc.workspaces.locked(h.me.id) as ws:
            try:
                r = ws.core.handle("why did you remember #1", "guest")
            except TypeError as exc:
                return False, f"refused: {exc}"
            return "42" in r.text, r.text[:120]


@probe("V08", "Low", "the correction journal grows without a limit")
def v08():
    with House() as h, h.svc.workspaces.locked(h.me.id) as ws:
        e = ws.memory.write("x" * 400, "user", "user")
        for _ in range(3000):
            ws.memory.contradict(e.id)
            ws.memory.undo(e.id)
        n = ws.memory.db.execute("SELECT COUNT(*) FROM memory_history").fetchone()[0]
        return n > 2500, f"{n} journal rows for one fact"


@probe("V09", "Medium", "forgetting a fact leaves its text in the memory database or the export of memory")
def v09():
    with House() as h:
        h.say("remember my bus is QUAGGA")
        n = h.svc.facts(h.me)[0]["id"]
        h.say(f"correct #{n} to my bus is red")
        h.say(f"forget #{h.svc.facts(h.me)[0]['id']}")
        files = h.export()
        left = [n for n in files if n.startswith("memory") and "QUAGGA" in files[n]] + [f for f in h.kept("QUAGGA") if f.startswith("memory")]
        return bool(left), f"left in: {left}"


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
        print(f"{pid} {'OPEN   ' if is_open else 'stopped'} [{severity}] {title}\n      {evidence[:700]}", flush=True)
    print(f"\n{n_open} open")
    return 1 if n_open else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

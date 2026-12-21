import sys, tempfile, time; sys.path.insert(0, sys.argv[1])
from pathlib import Path
from mahiki.service import Service
from mahiki.journal import verify
root = Path(tempfile.mkdtemp())
class M: 
    def items(self): return []
a = Service(root, models=None); b = Service(root, models=None)
a.create_user("alice"); b.create_user("bob"); a.create_user("carol")
print("two-process auth journal verify:", verify(root/"auth.jsonl"))
# deleted user's background task keeps running
root2 = Path(tempfile.mkdtemp()); s = Service(root2, models=None)
u = s.create_user("dave"); uid=u["user"]["id"]
from mahiki.users import User
user = User(uid,"dave")
s.create_task(user, {"goal":"w","grants":["fs.write"],"steps":[{"tool":"fs.write","args":{"path":"x.txt","content":"hi"}}],"dry_run":False})
s.delete_user("dave","dave")
print("folder after delete:", (root2/"users"/uid).exists(), "tasks rows:", s.background.list(uid)[0]["state"])
s.worker.run_once()
print("folder after worker step:", (root2/"users"/uid).exists(), list((root2/"users"/uid).rglob("*"))[:5] if (root2/"users"/uid).exists() else None)
# disabled user's task still runs
u2 = s.create_user("erin"); e=User(u2["user"]["id"],"erin")
s.create_task(e, {"goal":"w","grants":["fs.write"],"steps":[{"tool":"fs.write","args":{"path":"y.txt","content":"hi"}}],"dry_run":False})
s.set_user_disabled("erin", True); s.worker.run_once()
print("disabled user's task state:", s.background.get(e.id, s.background.list(e.id)[0]["id"])["state"])

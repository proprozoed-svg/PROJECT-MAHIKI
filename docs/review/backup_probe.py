"""Advisor probe for docs/review/backup_attack_plan.md. Runs in a temp folder; touches nothing else."""
import os, io, json, hashlib, zipfile, tempfile, stat, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from mahiki import backup as B
from mahiki.journal import Journal, verify
os.umask(0o022)
t = Path(tempfile.mkdtemp())
def home():
    h = t / f"h{len(list(t.iterdir()))}"; h.mkdir()
    j = Journal(h/"auth.jsonl")
    for i in range(5): j.append("x","login")
    return h
# 1 audit.jsonl without seq
h = home(); u = h/("a"*32); u.mkdir(); (u/"audit.jsonl").write_text(json.dumps({"ts":1,"tool":"x"})+"\n")
try: B.create_backup(h, t/"d1"); print("1 audit ok")
except Exception as e: print("1 audit CRASH", type(e).__name__, e)
# 2 perms
h = home(); p = B.create_backup(h, t/"d2"); print("2 mode", oct(p.stat().st_mode & 0o777))
# 3 truncation laundering
h = home(); lines = (h/"auth.jsonl").read_text().splitlines(True); (h/"auth.jsonl").write_text("".join(lines[:2]))
print("3 live verify", verify(h/"auth.jsonl"))
try: p = B.create_backup(h, t/"d3"); print("3 backup kept:", p.name, B.verify_backups(p))
except Exception as e: print("3 refused", e)
# 4 downgrade: plain zip named .zip.enc
h = home(); p = B.create_backup(h, t/"d4"); enc = p.with_name(p.name.replace(".zip", ".zip.enc").replace(".enc.enc",".enc")); os.rename(p, enc)
print("4 downgrade verify w/ passphrase", B.verify_backups(enc, "correct horse"))
# 5 dest == home
h = home()
try: p = B.create_backup(h, h); print("5 dest=home kept", p, B.verify_backups(p)); z=zipfile.ZipFile(p); print("   members", z.namelist())
except Exception as e: print("5 refused", e)
# 6 colon / dot names in archive
for name in ["data/x.db:evil", "data/./auth.jsonl", "data/CON", "data/a. "]:
    body=b"hi"; rel=name[5:]
    m = {"format":"mahiki-backup","version":1,"files":{rel:{"sha256":hashlib.sha256(body).hexdigest(),"bytes":2}}}
    buf=io.BytesIO(); zf=zipfile.ZipFile(buf,"w"); zf.writestr("manifest.json",json.dumps(m)); zf.writestr(name,body); zf.close()
    r = t/f"r{abs(hash(name))}"; r.mkdir()
    try: B._extract(buf.getvalue(), r); print("6 accepted", repr(name))
    except Exception as e: print("6", repr(name), type(e).__name__, e)
# 7 file then dir collision -> non-BackupError
buf=io.BytesIO(); zf=zipfile.ZipFile(buf,"w"); zf.writestr("manifest.json",json.dumps({"format":"mahiki-backup","files":{}})); zf.writestr("data/a",b"1"); zf.writestr("data/a/b",b"2"); zf.close()
r=t/"r7"; r.mkdir()
try: B._extract(buf.getvalue(), r)
except Exception as e: print("7", type(e).__name__, isinstance(e,B.BackupError))
# 8 many members
buf=io.BytesIO(); zf=zipfile.ZipFile(buf,"w")
zf.writestr("manifest.json",json.dumps({"format":"mahiki-backup","files":{}}))
for i in range(20000): zf.writestr(f"data/{i}",b"")
zf.close(); r=t/"r8"; r.mkdir()
try: B._extract(buf.getvalue(), r)
except Exception as e: print("8 20k empty members:", type(e).__name__, str(e)[:60], "files written:", sum(1 for _ in (r/'data').iterdir()))
# 9 retention with future-dated junk
d=t/"d9"; d.mkdir(); h=home(); real=B.create_backup(h,d)
for i in range(3): (d/f"mahiki-backup-2999010{i}-000000.zip").write_bytes(b"junk")
print("9 retention deleted", [p.name for p in B.apply_retention(d,3)])
# 10 symlinked partial in dest
d=t/"d10"; d.mkdir(); victim=t/"victim.txt"; victim.write_text("precious")
import time
stamp=time.strftime("%Y%m%d-%H%M%S", time.gmtime(1000))
os.symlink(victim, d/f".mahiki-backup-{stamp}.zip.partial")
h=home(); p=B.create_backup(h,d,clock=lambda:1000)
print("10 victim now", victim.read_bytes()[:4], "is zip?", victim.read_bytes()[:2]==b"PK")
